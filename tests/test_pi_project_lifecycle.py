"""Lifecycle admission with SQLite transactions and real supervisor receipts.

The board protocol double keeps these tests standard-library-only.  Actual Pi
and pinned Hermes transitions are qualified separately by the native fixture.
The forwarding worker below does not qualify the owner/process-tree guard.
"""
import copy
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "adapters/pi/project-workflow"
sys.path.insert(0, str(WORKFLOW))
import project_lifecycle as lifecycle  # noqa: E402
from project_identity import initialize_identity  # noqa: E402


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def write_txn(conn, *, allow_nested=False):
    if conn.in_transaction:
        if not allow_nested:
            raise RuntimeError("native transaction already open")
        yield
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


class Board:
    """Transactional protocol double; deliberately no Hermes import or service."""

    def __init__(self, conn):
        conn.executescript("""
            CREATE TABLE tasks (id TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE runs (id INTEGER PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE comments (id INTEGER PRIMARY KEY, task_id TEXT, author TEXT, body TEXT);
            CREATE TABLE events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, run_id INTEGER, payload TEXT);
            CREATE TABLE parents (task_id TEXT, parent_id TEXT);
        """)
        self.before_native = self.after_native = None
        self.calls = []

    @staticmethod
    def get_task(conn, task_id):
        row = conn.execute("SELECT value FROM tasks WHERE id=?", (task_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def update(self, conn, task_id, **changes):
        task = self.get_task(conn, task_id) or {"id": task_id}
        task.update(changes)
        conn.execute("INSERT OR REPLACE INTO tasks VALUES (?,?)", (task_id, json.dumps(task)))

    @staticmethod
    def parent_ids(conn, task_id):
        return [row[0] for row in conn.execute("SELECT parent_id FROM parents WHERE task_id=?", (task_id,))]

    @staticmethod
    def list_comments(conn, task_id):
        return [dict(id=row[0], author=row[1], body=row[2]) for row in conn.execute(
            "SELECT id,author,body FROM comments WHERE task_id=?", (task_id,))]

    @staticmethod
    def add_comment(conn, task_id, author, body):
        with write_txn(conn, allow_nested=True):
            cursor = conn.execute("INSERT INTO comments(task_id,author,body) VALUES (?,?,?)",
                                  (task_id, author, body))
            return cursor.lastrowid

    @staticmethod
    def list_events(conn, task_id):
        return [dict(kind=row[0], run_id=row[1], payload=json.loads(row[2])) for row in conn.execute(
            "SELECT kind,run_id,payload FROM events WHERE task_id=?", (task_id,))]

    @staticmethod
    def event(conn, task_id, kind, run_id, payload):
        conn.execute("INSERT INTO events(task_id,kind,run_id,payload) VALUES (?,?,?,?)",
                     (task_id, kind, run_id, json.dumps(payload)))

    @staticmethod
    def get_run(conn, run_id):
        row = conn.execute("SELECT value FROM runs WHERE id=?", (run_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def list_runs(self, conn, task_id):
        return [run for row in conn.execute("SELECT value FROM runs")
                if (run := json.loads(row[0]))["task_id"] == task_id]

    @staticmethod
    def put_run(conn, run):
        conn.execute("INSERT OR REPLACE INTO runs VALUES (?,?)", (run["id"], json.dumps(run)))

    @contextmanager
    def mutation(self, conn, name):
        self.calls.append(name)
        if self.before_native:
            callback, self.before_native = self.before_native, None
            callback()
        with write_txn(conn):
            yield
        if self.after_native:
            callback, self.after_native = self.after_native, None
            callback()

    def assign_task(self, conn, task_id, assignee):
        with self.mutation(conn, "assign"):
            self.update(conn, task_id, assignee=assignee, consecutive_failures=0, last_failure_error=None)
            self.event(conn, task_id, "assigned", None, {"assignee": assignee})
        return True

    def claim(self, conn, task_id, *, ttl_seconds, claimer, review):
        with self.mutation(conn, "claim_review" if review else "claim"):
            task = self.get_task(conn, task_id)
            assert task["status"] == ("review" if review else "ready")
            assert task["claim_lock"] is None
            run_id = conn.execute("SELECT coalesce(max(id),0)+1 FROM runs").fetchone()[0]
            expires = time.time() + ttl_seconds
            run = dict(id=run_id, task_id=task_id, status="running", claim_lock=claimer,
                       claim_expires=expires, metadata={}, outcome=None)
            self.put_run(conn, run)
            self.event(conn, task_id, "claimed", run_id,
                       {"lock": claimer, "source_status": task["status"]})
            self.update(conn, task_id, status="running", claim_lock=claimer,
                        claim_expires=expires, current_run_id=run_id)
        return True, run_id

    def claim_task(self, conn, task_id, **kwargs):
        return self.claim(conn, task_id, review=False, **kwargs)

    def claim_review_task(self, conn, task_id, **kwargs):
        return self.claim(conn, task_id, review=True, **kwargs)

    def heartbeat_claim(self, conn, task_id, *, ttl_seconds, claimer):
        with self.mutation(conn, "heartbeat"):
            task = self.get_task(conn, task_id)
            assert task["claim_lock"] == claimer
            expires = time.time() + ttl_seconds
            run = self.get_run(conn, task["current_run_id"])
            run["claim_expires"] = expires
            self.put_run(conn, run)
            self.update(conn, task_id, claim_expires=expires)
        return True

    def finish(self, conn, task_id, outcome, status, metadata, expected_run_id, payload):
        with self.mutation(conn, outcome):
            task = self.get_task(conn, task_id)
            assert task["current_run_id"] == expected_run_id
            run = self.get_run(conn, expected_run_id)
            run.update(status="closed", outcome=outcome, metadata=metadata)
            self.put_run(conn, run)
            self.update(conn, task_id, status=status, current_run_id=None,
                        claim_lock=None, claim_expires=None)
            self.event(conn, task_id, outcome, expected_run_id, payload)
        return True

    def request_review(self, conn, task_id, *, summary, metadata, reviewer, expected_run_id, force):
        assert force is False and reviewer == lifecycle.PROFILE
        implementer = self.get_task(conn, task_id)["assignee"]
        assert implementer
        return self.finish(conn, task_id, "review_requested", "review", metadata, expected_run_id,
                           {"summary": summary, "implementer": implementer})

    def request_changes(self, conn, task_id, *, reason, expected_run_id):
        return self.finish(conn, task_id, "changes_requested", "ready", {}, expected_run_id,
                           {"reason": reason})

    def complete_task(self, conn, task_id, *, summary, metadata, expected_run_id, fire_lifecycle_hook):
        assert fire_lifecycle_hook is False and set(metadata) == {"ssot_authority", "lifecycle_completion"}
        return self.finish(conn, task_id, "completed", "done", metadata, expected_run_id,
                           {"summary": summary})


class PiProjectLifecycleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pi-project-lifecycle-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "project"
        self.root.mkdir()
        environment = mock.patch.dict(os.environ, {"PI_PROJECT_STATE_BASE": str(self.base / "state")})
        environment.start()
        self.addCleanup(environment.stop)
        self.identity, _ = initialize_identity(self.root)
        self.db = self.base / "board.sqlite"
        self.conn = sqlite3.connect(self.db, isolation_level=None)
        self.addCleanup(self.conn.close)
        self.board = Board(self.conn)
        self.kbc = SimpleNamespace(write_txn=write_txn)
        self.task_id, self.actor, self.counter = "original-card", "implementer-session", 0
        text = "Preserve the original goal: check café and quoted \"bytes\".\n"
        self.source = {"id": "original-source", "session": self.actor, "text": text,
                       "source": "interactive", "sha256": hashlib.sha256(
                           json.dumps(text, ensure_ascii=False).encode()).hexdigest(),
                       "project": {"root": str(self.root), "projectId": self.identity["project_id"],
                                   "boardId": self.identity["board_id"]},
                       "entry_id": "capture-entry", "at": 123456789, "images": 0}
        self.board.update(self.conn, self.task_id, title="Original task",
            body=f"Pi request {self.actor}/{self.source['id']}/0\nSource SHA256: {self.source['sha256']}\nDisposition: work\n",
            tenant=self.identity["board_id"], status="ready", session_id=self.actor,
            assignee=None, claim_lock=None, claim_expires=None, current_run_id=None,
            worker_pid=None, completion_contract="local-only", consecutive_failures=0,
            last_failure_error=None, block_kind=None, block_recurrences=0)
        self.bind_request = {"source_id": self.source["id"], "goal": "Check the original artifact",
                             "criteria": [{"id": "a", "requirement": "Artifact satisfies the supplied predicate"}],
                             "reopen_trigger": "New evidence contradicts a recorded criterion"}
        self.runtime = self.base / "runtime"
        self.workflow = self.runtime / "adapters/pi/project-workflow"
        self.workflow.mkdir(parents=True)
        (self.runtime / "harness").mkdir()
        for name in ("everyday_workflow.py", "project_closeout.py"):
            shutil.copyfile(WORKFLOW / name, self.workflow / name)
        shutil.copyfile(ROOT / "harness/enforcement.py", self.runtime / "harness/enforcement.py")
        (self.runtime / "pi-task-worker.py").write_text(
            "import subprocess,sys\nraise SystemExit(subprocess.run(sys.argv[2:]).returncode)\n", encoding="utf-8")
        manifest = self.runtime / "runtime-manifest.json"
        manifest.write_text(json.dumps({"files": [
            {"path": path.relative_to(self.runtime).as_posix(), "sha256": sha(path)}
            for path in self.runtime.rglob("*.py")]}), encoding="utf-8")
        self.config = {"python": sys.executable, "runtime": str(self.runtime),
                       "runtime_manifest_sha256": sha(manifest),
                       "engine_sha256": sha(self.runtime / "harness/enforcement.py"),
                       "helper_sha256": sha(self.workflow / "everyday_workflow.py")}
        (self.workflow / "everyday-runtime.json").write_text(json.dumps(self.config), encoding="utf-8")
        self.helper = load("lifecycle_workflow_fixture", self.workflow / "everyday_workflow.py")
        self.closeout = load("lifecycle_closeout_fixture", self.workflow / "project_closeout.py")
        patch = mock.patch.object(lifecycle, "closeout", self.closeout)
        patch.start()
        self.addCleanup(patch.stop)

    def task(self):
        return self.board.get_task(self.conn, self.task_id)

    def dispatch(self, action, *, actor=None, call=None, source=None, **fields):
        self.counter += 1
        host = {"session_id": actor or self.actor, "tool_call_id": call or f"call-{self.counter}"}
        if source is not None:
            host["source"] = source
        request = {"action": action, "project_root": str(self.root), "task_id": self.task_id, **fields}
        return lifecycle.dispatch(self.conn, self.board, self.kbc, self.root, self.identity, request, host)

    def bind(self, *, criteria=None):
        request = copy.deepcopy(self.bind_request)
        if criteria:
            request["criteria"] = [{"id": key, "requirement": "Check original criterion " + key} for key in criteria]
        return self.dispatch("lifecycle_bind", source=self.source, **request)

    def state(self):
        return lifecycle.view(self.conn, self.board, self.root, self.identity, self.task())

    def move(self, transition, *, actor=None, **fields):
        return self.dispatch("lifecycle_move", actor=actor, transition=transition, **fields)

    def run_work(self, criteria=("a",), *, actor=None):
        actor = actor or self.actor
        self.counter += 1
        name, call = f"artifact-{self.counter}.txt", f"work-{self.counter}"
        request = {"objective": "Write and check the exact fixture artifact", "cwd": str(self.root),
                   "action": [sys.executable, "-c", f"from pathlib import Path; Path({name!r}).write_text('accepted fixture')"],
                   "verify": [sys.executable, "-c", f"from pathlib import Path; p=Path({name!r}); raise SystemExit(0 if p.is_file() and p.read_text()=='accepted fixture' else 1)"],
                   "outputs": [name], "action_timeout_seconds": 10, "check_timeout_seconds": 10,
                   "acceptance_criteria": list(criteria)}
        state = self.state()
        definition = lifecycle._definition(self.conn, self.board, self.task())
        binding = {"schema": "pi-workflow-binding/v1", "session_id": actor, "tool_call_id": call,
                   "tool_name": "workflow_step", "project_root": str(self.root),
                   "project_id": self.identity["project_id"], "board_id": self.identity["board_id"],
                   "task_id": self.task_id, "card_id": self.task_id, "task_definition": definition,
                   "task_definition_sha256": self.helper.canonical_sha256(definition),
                   "request_sha256": self.helper.canonical_sha256(request),
                   "lifecycle": {"schema": "pi-workflow-lifecycle/v1",
                                 **{key: state[key] for key in ("baseline_sha256", "native_run_id", "phase", "implementation_run_id")},
                                 "criterion_revisions": {key: state["criterion_revisions"][key] for key in criteria}}}
        outcome = self.helper.execute(request, self.runtime, self.config["runtime_manifest_sha256"],
                                      self.config["engine_sha256"], binding=binding)
        self.assertEqual(outcome["status"], "supplied_predicate_passed")
        return {"binding": binding, "receipt_path": outcome["receipt"],
                "receipt_sha256": sha(outcome["receipt"]), "criteria": list(criteria),
                "output": self.root / name}

    def observe(self, work, *, actor=None, call=None):
        return self.dispatch("lifecycle_observe", actor=actor or work["binding"]["session_id"],
                             call=call or work["binding"]["tool_call_id"],
                             **{key: work[key] for key in ("binding", "receipt_path", "receipt_sha256")})

    @staticmethod
    def evidence(work, criteria=None):
        return {"receipt_path": work["receipt_path"], "receipt_sha256": work["receipt_sha256"],
                "criteria": list(criteria) if criteria is not None else work["criteria"]}

    def handoff(self, work):
        return self.move("request_review", summary="Supplied predicates passed for the original criteria",
                         evidence=[self.evidence(work)])

    def change(self, criteria=("a",)):
        path = self.root / "new-evidence.txt"
        path.write_text("The original assumption has changed.", encoding="utf-8")
        return self.dispatch("lifecycle_change", change={
            "baseline_sha256": self.state()["baseline_sha256"], "revision_id": "revision-one",
            "evidence_path": str(path), "evidence_sha256": sha(path), "affected_steps": ["step-one"],
            "affected_criteria": list(criteria), "changed_assumption": "Recorded bytes need a new check",
            "next_action": "Recheck only the affected criterion"})

    def test_original_source_assignment_and_idempotent_baseline(self):
        self.assertIsNone(self.state())
        self.bind()
        state = self.state()
        self.assertEqual(state["baseline"]["source"], self.source)
        self.assertEqual(state["baseline"]["task_definition"]["body"], self.task()["body"])
        self.assertEqual(self.task()["assignee"], lifecycle.PROFILE)
        self.assertIsNone(state["native_run_id"])
        self.assertEqual(self.bind(), {"idempotent": True})
        self.assertEqual(self.board.calls, ["assign"])
        self.assertEqual(len(self.board.list_comments(self.conn, self.task_id)), 1)

    def test_unverified_or_misattributed_capture_refuses_before_any_write(self):
        controls = [{"source": "extension"}, {"session": "other-session"}, {"id": "other-source"},
                    {"project": None}, {"entry_id": ""}, {"text": "substituted"}, {"images": True},
                    {"images": -1}, {"images": []}, {"images": 1}, {"at": True}, {"at": float("inf")},
                    {"sha256": hashlib.sha256(self.source["text"].encode()).hexdigest()}]
        for changes in controls:
            source = {**self.source, **changes}
            with self.subTest(changes=changes), self.assertRaises(lifecycle.LifecycleError):
                self.dispatch("lifecycle_bind", source=source, **self.bind_request)
        self.assertEqual(self.board.calls, [])
        self.assertEqual(self.board.list_comments(self.conn, self.task_id), [])
        self.assertIsNone(self.task()["assignee"])

    def test_binding_requires_ready_local_task_without_failure_hold(self):
        original = self.task()
        for changes in ({"status": "triage"}, {"status": "todo"}, {"status": "done"},
                        {"completion_contract": "repository-only"}, {"consecutive_failures": 1},
                        {"block_kind": "owner"}, {"last_failure_error": "retained failure"}):
            self.board.update(self.conn, self.task_id, **{key: value for key, value in original.items() if key != "id"})
            self.board.update(self.conn, self.task_id, **changes)
            with self.subTest(changes=changes), self.assertRaises(lifecycle.LifecycleError):
                self.bind()
        self.assertEqual(self.board.calls, [])

    def test_frozen_definition_and_criteria_refuse_drift(self):
        self.bind()
        with self.assertRaisesRegex(lifecycle.LifecycleError, "frozen"):
            self.dispatch("lifecycle_bind", source=self.source, **{**self.bind_request, "goal": "New goal"})
        original = self.task()
        for key in ("title", "body", "completion_contract"):
            self.board.update(self.conn, self.task_id, **{key: "changed"})
            with self.subTest(key=key), self.assertRaisesRegex(lifecycle.LifecycleError, "definition changed"):
                self.move("claim")
            self.board.update(self.conn, self.task_id, **{key: original[key]})
        self.conn.execute("INSERT INTO parents VALUES (?,?)", (self.task_id, "new-parent"))
        with self.assertRaisesRegex(lifecycle.LifecycleError, "definition changed"):
            self.state()
        self.assertEqual(self.board.calls, ["assign"])

    def test_real_receipts_require_observation_and_independent_native_review(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        with self.assertRaisesRegex(lifecycle.LifecycleError, "host success observation"):
            self.handoff(work)
        self.observe(work)
        self.assertEqual(self.observe(work), {"idempotent": True})
        self.handoff(work)
        with self.assertRaisesRegex(lifecycle.LifecycleError, "own independent review"):
            self.move("claim_review")
        reviewer = "independent-review-session"
        self.move("claim_review", actor=reviewer)
        review = self.run_work(actor=reviewer)
        self.observe(review)
        self.move("complete", actor=reviewer, summary="Independently checked the original criterion",
                  evidence=[self.evidence(review)])
        runs = self.board.list_runs(self.conn, self.task_id)
        self.assertEqual([run["outcome"] for run in runs], ["review_requested", "completed"])
        self.assertEqual(self.task()["status"], "done")
        completion = runs[-1]["metadata"]["lifecycle_completion"]
        self.assertEqual(completion["implementation_run_id"], runs[0]["id"])
        self.assertNotEqual(completion["review_run_id"], completion["implementation_run_id"])
        self.assertEqual(completion["actor_session_id"], reviewer)
        self.assertEqual(runs[-1]["metadata"]["ssot_authority"], "none")
        self.assertEqual(len(list((self.root / ".enforcement/runs").iterdir())), 2)

    def test_observation_requires_actual_call_session_and_current_claim(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        for actor, call in ((self.actor, "substituted-call"), ("foreign-session", None)):
            with self.subTest(actor=actor, call=call), self.assertRaises(lifecycle.LifecycleError):
                self.observe(work, actor=actor, call=call)
        self.board.update(self.conn, self.task_id, claim_expires=time.time() - 1)
        with self.assertRaisesRegex(lifecycle.LifecycleError, "expired"):
            self.observe(work)
        self.assertEqual(len(self.board.list_comments(self.conn, self.task_id)), 1)

    def test_observed_output_tamper_holds_terminal_without_replay(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        self.observe(work)
        work["output"].write_text("tampered after observation", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "output (size|hash) differs"):
            self.handoff(work)
        self.assertEqual(self.task()["status"], "running")
        self.assertEqual(len(self.board.list_comments(self.conn, self.task_id)), 2)
        self.assertEqual(len(list((self.root / ".enforcement/runs").iterdir())), 1)

    def test_selective_change_retains_unaffected_part_of_original_receipt(self):
        self.bind(criteria=["a", "b"])
        self.move("claim")
        original = self.run_work(["a", "b"])
        self.observe(original)
        previous = self.state()
        original_bytes = Path(original["receipt_path"]).read_bytes()
        self.change(["a"])
        current = self.state()
        self.assertEqual(current["baseline_sha256"], previous["baseline_sha256"])
        self.assertEqual(current["criterion_revisions"]["b"], previous["criterion_revisions"]["b"])
        self.assertNotEqual(current["criterion_revisions"]["a"], previous["criterion_revisions"]["a"])
        with self.assertRaisesRegex(lifecycle.LifecycleError, "stale"):
            self.handoff(original)
        replacement = self.run_work(["a"])
        self.observe(replacement)
        self.move("request_review", summary="Rechecked affected a; retained independent original b evidence",
                  evidence=[self.evidence(replacement), self.evidence(original, ["b"])])
        self.assertEqual(self.task()["status"], "review")
        self.assertEqual(Path(original["receipt_path"]).read_bytes(), original_bytes)
        handoff = self.board.list_runs(self.conn, self.task_id)[0]["metadata"]["lifecycle_review"]
        self.assertEqual([item["criteria"] for item in handoff["evidence"]], [["a"], ["b"]])

    def test_terminal_coverage_is_exact_once_and_review_cannot_consume_implementation(self):
        self.bind(criteria=["a", "b"])
        self.move("claim")
        work = self.run_work(["a", "b"])
        self.observe(work)
        for evidence in ([self.evidence(work, ["a"])],
                         [self.evidence(work), self.evidence(work, ["a"])],
                         [self.evidence(work, ["unknown"])]):
            with self.subTest(evidence=evidence), self.assertRaises(lifecycle.LifecycleError):
                self.move("request_review", summary="Coverage must hold", evidence=evidence)
        self.handoff(work)
        self.move("claim_review", actor="reviewer")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "host success observation"):
            self.move("complete", actor="reviewer", summary="Cannot reuse implementer evidence",
                      evidence=[self.evidence(work)])
        self.assertEqual(self.state()["phase"], "review")

    def test_foreign_owner_and_wrong_phase_refuse_without_native_mutation(self):
        self.bind()
        self.move("claim")
        previous = list(self.board.calls)
        for transition, actor in (("heartbeat", "foreign"), ("request_changes", self.actor),
                                  ("complete", self.actor), ("archive", self.actor)):
            with self.subTest(transition=transition), self.assertRaises(lifecycle.LifecycleError):
                self.move(transition, actor=actor, reason="Preserve original reason", summary="No implicit review")
        self.assertEqual(self.board.calls, previous)
        self.assertEqual(self.task()["status"], "running")

    def test_native_guard_rechecks_external_claim_and_failure_state(self):
        self.bind()
        external = sqlite3.connect(self.db, isolation_level=None)
        self.addCleanup(external.close)
        self.board.before_native = lambda: self.board.update(external, self.task_id, block_kind="owner")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "admission changed"):
            self.move("claim")
        self.assertEqual(self.task()["block_kind"], "owner")
        self.assertEqual(self.task()["status"], "ready")
        self.assertEqual(self.board.list_runs(self.conn, self.task_id), [])

    def test_evidence_file_drift_between_verification_and_native_begin_holds(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        self.observe(work)
        self.board.before_native = lambda: work["output"].write_text("changed before admission", encoding="utf-8")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "evidence changed before native commit"):
            self.handoff(work)
        self.assertEqual(self.task()["status"], "running")
        self.assertFalse(self.conn.in_transaction)

    def test_assignment_commit_does_not_adopt_later_definition_change(self):
        self.board.after_native = lambda: self.board.update(self.conn, self.task_id, title="Changed after assignment")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "assignment committed but task custody changed"):
            self.bind()
        self.assertEqual(self.task()["assignee"], lifecycle.PROFILE)
        self.assertEqual(self.task()["title"], "Changed after assignment")
        self.assertEqual(self.board.list_comments(self.conn, self.task_id), [])

    def test_forged_receipt_paths_refuse_before_loading_external_control(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        path = Path(work["receipt_path"])
        original = json.loads(path.read_bytes())
        outside = self.base / "outside-control.txt"
        outside.write_text("must not preload", encoding="utf-8")
        for field in ("control_files", "event_log", "process_trace"):
            document = copy.deepcopy(original)
            if field == "control_files":
                document[field][0] = {"path": str(outside), "sha256": sha(outside)}
            elif field == "event_log":
                document[field] = str(outside)
            else:
                document["attempts"][0][field] = str(outside)
            path.write_text(json.dumps(document), encoding="utf-8")
            work["receipt_sha256"] = sha(path)
            read = lifecycle.FileCustody._read
            accessed = []

            def guarded_read(value):
                accessed.append(Path(value).resolve())
                return read(value)

            with self.subTest(field=field), mock.patch.object(lifecycle.FileCustody, "_read", side_effect=guarded_read):
                with self.assertRaisesRegex(ValueError, "outside the project root"):
                    self.observe(work)
            self.assertNotIn(outside, accessed)
        self.assertEqual(len(self.board.list_comments(self.conn, self.task_id)), 1)

    def test_custody_uses_streamed_hash_outside_lock_and_only_stat_inside(self):
        path = self.root / "large-evidence.bin"
        path.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
        custody = lifecycle.FileCustody()
        custody.add(path, sha(path))
        with mock.patch.object(lifecycle.FileCustody, "_read", side_effect=AssertionError("hash under lock")):
            custody.check(stat_only=True)
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(lifecycle.LifecycleError, "changed before native commit"):
                custody.check(stat_only=True)


class GuardedNativeTransactionTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.conn.close)
        self.conn.execute("CREATE TABLE effects (value TEXT)")

    def test_busy_looking_guard_failure_rolls_back_and_cannot_enter_native_retry(self):
        def guard():
            raise sqlite3.OperationalError("database is locked")

        proxy = lifecycle.GuardedConnection(self.conn, guard)
        with self.assertRaisesRegex(lifecycle.LifecycleError, "admission changed") as failure:
            proxy.execute("BEGIN IMMEDIATE")
        self.assertIsInstance(failure.exception.__cause__, sqlite3.OperationalError)
        self.assertFalse(self.conn.in_transaction)
        with self.assertRaisesRegex(lifecycle.LifecycleError, "cannot be retried"):
            proxy.execute("BEGIN IMMEDIATE")
        self.assertFalse(proxy.guarded)

    def test_real_begin_busy_failure_remains_retryable_and_does_not_skip_guard(self):
        class BusyOnce:
            in_transaction = False

            def __init__(self, real):
                self.real, self.first = real, True

            def execute(self, sql):
                if self.first:
                    self.first = False
                    raise sqlite3.OperationalError("database is locked")
                return self.real.execute(sql)

        guard = mock.Mock()
        proxy = lifecycle.GuardedConnection(BusyOnce(self.conn), guard)
        with self.assertRaises(sqlite3.OperationalError):
            proxy.execute("BEGIN IMMEDIATE")
        guard.assert_not_called()
        proxy.execute("BEGIN IMMEDIATE")
        guard.assert_called_once_with()
        proxy.execute("COMMIT")
        self.assertTrue(proxy.committed)

    def test_existing_transaction_is_refused_without_rolling_it_back(self):
        self.conn.execute("BEGIN IMMEDIATE")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "own native transaction"):
            lifecycle.GuardedConnection(self.conn, lambda: None)
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()

    def test_postcommit_error_retains_effect_and_original_error_even_if_readback_fails(self):
        failure = RuntimeError("postcommit native check failed")

        def operation(conn):
            with write_txn(conn):
                conn.execute("INSERT INTO effects VALUES ('committed once')")
            raise failure

        board = SimpleNamespace(get_task=mock.Mock(side_effect=RuntimeError("readback unavailable")))
        with self.assertRaisesRegex(lifecycle.LifecycleError, "commit observed=True") as result:
            lifecycle._native(self.conn, board, "original", "finish", lambda: None, operation)
        self.assertIs(result.exception.__cause__, failure)
        self.assertIn("readback failed", str(result.exception))
        self.assertIn("postcommit native check failed", str(result.exception))
        self.assertEqual(self.conn.execute("SELECT value FROM effects").fetchall(), [("committed once",)])
        self.assertFalse(self.conn.in_transaction)


if __name__ == "__main__":
    unittest.main()
