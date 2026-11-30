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
            CREATE TABLE tasks (id TEXT PRIMARY KEY, value TEXT NOT NULL, tenant TEXT, status TEXT,
                current_run_id INTEGER, claim_lock TEXT, claim_expires REAL, worker_pid INTEGER);
            CREATE TABLE task_runs (id INTEGER PRIMARY KEY, value TEXT NOT NULL, task_id TEXT,
                status TEXT, outcome TEXT, ended_at INTEGER, claim_lock TEXT, claim_expires REAL,
                worker_pid INTEGER, metadata TEXT);
            CREATE TABLE comments (id INTEGER PRIMARY KEY, task_id TEXT, author TEXT, body TEXT);
            CREATE TABLE events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, run_id INTEGER, payload TEXT);
            CREATE TABLE parents (task_id TEXT, parent_id TEXT);
        """)
        self.before_native = self.after_native = None
        self.calls = []

    @staticmethod
    def get_task(conn, task_id):
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return {**json.loads(row["value"]), **{key: row[key] for key in row.keys() if key != "value"}} if row else None

    def update(self, conn, task_id, **changes):
        task = self.get_task(conn, task_id) or {"id": task_id}
        task.update(changes)
        columns = ("id", "tenant", "status", "current_run_id", "claim_lock", "claim_expires", "worker_pid")
        conn.execute("INSERT OR REPLACE INTO tasks(value," + ",".join(columns) + ") VALUES (?,?,?,?,?,?,?,?)",
                     (json.dumps(task), *(task.get(key) for key in columns)))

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
        return [dict(id=row[0], kind=row[1], run_id=row[2], payload=json.loads(row[3])) for row in conn.execute(
            "SELECT id,kind,run_id,payload FROM events WHERE task_id=?", (task_id,))]

    @staticmethod
    def event(conn, task_id, kind, run_id, payload):
        conn.execute("INSERT INTO events(task_id,kind,run_id,payload) VALUES (?,?,?,?)",
                     (task_id, kind, run_id, json.dumps(payload)))

    @staticmethod
    def get_run(conn, run_id):
        row = conn.execute("SELECT * FROM task_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            return None
        return {**json.loads(row["value"]), **{key: row[key] for key in row.keys() if key not in {"value", "metadata"}},
                "metadata": json.loads(row["metadata"]) if row["metadata"] else {}}

    def list_runs(self, conn, task_id):
        return [self.get_run(conn, row[0]) for row in conn.execute("SELECT id FROM task_runs WHERE task_id=?", (task_id,))]

    @staticmethod
    def put_run(conn, run):
        columns = ("id", "task_id", "status", "outcome", "ended_at", "claim_lock", "claim_expires", "worker_pid")
        conn.execute("INSERT OR REPLACE INTO task_runs(value,metadata," + ",".join(columns) + ") VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (json.dumps(run), json.dumps(run.get("metadata", {})), *(run.get(key) for key in columns)))

    @staticmethod
    def _append_event(conn, task_id, kind, payload, *, run_id=None):
        Board.event(conn, task_id, kind, run_id, payload)

    @staticmethod
    def _end_run(conn, task_id, *, outcome, summary=None, error=None, metadata=None, status=None):
        task = Board.get_task(conn, task_id)
        run_id = task["current_run_id"]
        if run_id is None:
            return None
        conn.execute("UPDATE task_runs SET status=?,outcome=?,ended_at=?,claim_lock=NULL,claim_expires=NULL,worker_pid=NULL,metadata=? "
                     "WHERE id=? AND ended_at IS NULL",
                     (status or outcome, outcome, int(time.time()), json.dumps(metadata), run_id))
        conn.execute("UPDATE tasks SET current_run_id=NULL WHERE id=?", (task_id,))
        return run_id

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
            run_id = conn.execute("SELECT coalesce(max(id),0)+1 FROM task_runs").fetchone()[0]
            expires = time.time() + ttl_seconds
            run = dict(id=run_id, task_id=task_id, status="running", claim_lock=claimer,
                       claim_expires=expires, metadata={}, outcome=None, ended_at=None, worker_pid=None)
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
            run.update(status="closed", outcome=outcome, metadata=metadata, ended_at=int(time.time()),
                       claim_lock=None, claim_expires=None)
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
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.board = Board(self.conn)
        self.kbc = SimpleNamespace(write_txn=write_txn)
        self.task_id, self.actor, self.counter = "original-card", "implementer-session", 0
        self.task_alias = self.task_id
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

    def dispatch(self, action, *, actor=None, call=None, source=None, settlement=None, **fields):
        self.counter += 1
        host = {"session_id": actor or self.actor, "tool_call_id": call or f"call-{self.counter}"}
        if source is not None:
            host["source"] = source
        if settlement is not None:
            host["settlement"] = settlement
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
        if transition in {"handoff", "request_review", "request_changes", "complete"} and "settlement" not in fields:
            fields["settlement"] = self.settlement()
        return self.dispatch("lifecycle_move", actor=actor, transition=transition, **fields)

    def settlement(self):
        state = self.state()
        calls = []
        for row in self.board.list_comments(self.conn, self.task_id):
            record = json.loads(row["body"])
            if record.get("kind") != "observation":
                continue
            binding = record["binding"]
            if binding["lifecycle"]["native_run_id"] == state["native_run_id"]:
                calls.append({"tool_call_id": record["tool_call_id"], "binding_sha256": lifecycle._digest(binding),
                              "receipt_path": record["receipt_path"], "receipt_sha256": record["receipt_sha256"]})
        return {"schema": "pi-lifecycle-settlement/v1", "task_id": self.task_id, "task_alias": self.task_alias,
                "project_id": self.identity["project_id"], "board_id": self.identity["board_id"],
                **{key: state[key] for key in ("baseline_sha256", "native_run_id", "phase", "implementation_run_id")},
                "claim_lock": self.task()["claim_lock"], "generation": 1, "calls": calls}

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
                   "task_id": self.task_alias, "card_id": self.task_id, "task_definition": definition,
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

    def cooperate(self, *work, actor=None):
        return self.move("handoff", actor=actor, summary="Preserved settled work on the original card",
                         next_action="Continue the remaining original criteria",
                         evidence=[self.evidence(item) for item in work])

    def resume(self, actor, *, review=False, digest=None):
        digest = digest or self.state()["continuation"]["handoff_sha256"]
        return self.move("claim_review" if review else "claim", actor=actor, resume_handoff_sha256=digest)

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
        external.row_factory = sqlite3.Row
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

    def test_multiple_same_card_runs_reuse_original_receipts_and_exclude_all_implementers(self):
        self.bind(criteria=["a", "b"])
        baseline = copy.deepcopy(self.state()["baseline"])
        self.move("claim")
        self.board.update(self.conn, self.task_id, consecutive_failures=2, block_recurrences=1,
                          last_failure_error="retained earlier failure", block_kind="needs_input")
        run = self.board.get_run(self.conn, 1)
        self.board.put_run(self.conn, {**run, "metadata": {"prior_native_detail": "preserve this value"}})
        first = self.run_work(["a"])
        self.observe(first)
        raw_first = Path(first["receipt_path"]).read_bytes()
        transition = self.cooperate(first)["original_transition"]
        self.assertEqual((transition["native_run_id"], transition["outcome"]), (1, "handed_off"))
        self.assertFalse(transition["acceptance_granted"])
        self.assertEqual(self.task()["status"], "ready")
        self.assertEqual(self.board.get_run(self.conn, 1)["metadata"]["prior_native_detail"], "preserve this value")
        self.resume("second-implementer")
        second = self.run_work(["b"], actor="second-implementer")
        self.observe(second)
        self.cooperate(second, actor="second-implementer")
        self.resume("third-implementer")
        self.assertEqual(self.task()["consecutive_failures"], 2)
        self.assertEqual(self.task()["block_recurrences"], 1)
        self.assertEqual(self.task()["block_kind"], "needs_input")
        self.assertEqual(self.task()["last_failure_error"], "retained earlier failure")
        # A terminal handoff can use acknowledged prior work without relabelling
        # its sessions/runs. Another cooperative yield would need new work.
        self.move("request_review", actor="third-implementer", summary="Both original criteria have verified evidence",
                  evidence=[self.evidence(first), self.evidence(second)])
        for actor in (self.actor, "second-implementer", "third-implementer"):
            with self.subTest(actor=actor), self.assertRaisesRegex(lifecycle.LifecycleError, "own independent review"):
                self.move("claim_review", actor=actor)
        self.move("claim_review", actor="independent-reviewer")
        review = self.run_work(["a", "b"], actor="independent-reviewer")
        self.observe(review)
        completed = self.move("complete", actor="independent-reviewer", summary="Independent original-criteria checks passed",
                              evidence=[self.evidence(review)])
        self.assertEqual(completed["original_transition"]["native_run_id"], 4)
        self.assertEqual([run["outcome"] for run in self.board.list_runs(self.conn, self.task_id)],
                         ["handed_off", "handed_off", "review_requested", "completed"])
        self.assertEqual(self.state()["baseline"], baseline)
        self.assertEqual(self.task()["session_id"], self.actor)
        self.assertEqual(Path(first["receipt_path"]).read_bytes(), raw_first)
        completion = self.board.get_run(self.conn, 4)["metadata"]["lifecycle_completion"]
        self.assertEqual(completion["implementation_evidence"][0]["tool_call_id"], first["binding"]["tool_call_id"])

    def test_zero_work_cannot_yield_but_verified_intermediate_work_can(self):
        self.bind()
        self.move("claim")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "new settled workflow evidence"):
            self.cooperate()
        work = self.run_work([])
        self.observe(work)
        self.cooperate()
        self.assertEqual(self.state()["continuation"]["evidence"], [])
        self.resume("next-session")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "new settled workflow evidence"):
            self.cooperate(actor="next-session")
        self.assertEqual(self.task()["current_run_id"], 2)
        self.assertEqual(len([row for row in self.board.list_comments(self.conn, self.task_id)
                              if json.loads(row["body"])["kind"] == "handoff"]), 1)

    def test_settlement_missing_forged_incomplete_duplicate_or_foreign_is_held(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        self.observe(work)
        valid = self.settlement()
        controls = [None, {**valid, "calls": []}, {**valid, "calls": valid["calls"] * 2},
                    {**valid, "native_run_id": 9}, {**valid, "native_run_id": True}, {**valid, "task_id": "sibling-card"},
                    {**valid, "task_alias": "substituted-alias"}, {**valid, "generation": True},
                    {**valid, "project_id": "another-project"}, {**valid, "claim_lock": "pi:foreign"},
                    {**valid, "calls": [{**valid["calls"][0], "binding_sha256": "0" * 64}]},
                    {**valid, "pending": []}]
        for value in controls:
            with self.subTest(value=value), self.assertRaises(lifecycle.LifecycleError):
                self.move("handoff", summary="Must remain held", next_action="Preserve original task",
                          evidence=[self.evidence(work)], settlement=value)
        self.assertEqual(self.task()["status"], "running")
        self.assertIsNone(self.board.get_run(self.conn, 1)["outcome"])

    def test_resume_requires_exact_handoff_and_rechecks_selected_evidence_and_definition(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        self.observe(work)
        self.cooperate(work)
        digest = self.state()["continuation"]["handoff_sha256"]
        for supplied in (None, "0" * 64):
            with self.subTest(supplied=supplied), self.assertRaisesRegex(lifecycle.LifecycleError, "acknowledge"):
                self.move("claim", actor="next", resume_handoff_sha256=supplied)
        original = work["output"].read_bytes()
        work["output"].write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "output (size|hash) differs"):
            self.resume("next", digest=digest)
        work["output"].write_bytes(original)
        title = self.task()["title"]
        self.board.update(self.conn, self.task_id, title="sibling definition")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "definition changed"):
            self.resume("next", digest=digest)
        self.board.update(self.conn, self.task_id, title=title)
        self.assertEqual(len(self.board.list_runs(self.conn, self.task_id)), 1)
        self.resume("next", digest=digest)
        self.assertEqual(self.state()["continuation"]["status"], "resumed")
        self.assertEqual(self.state()["continuation"]["resumed_run_id"], 2)

    def test_selective_criterion_change_survives_handoff_without_relabelling_prior_binding(self):
        self.bind(criteria=["a", "b"])
        self.move("claim")
        original = self.run_work(["a", "b"])
        self.observe(original)
        self.cooperate(original)
        digest = self.state()["continuation"]["handoff_sha256"]
        self.change(["a"])
        self.resume("next-implementer", digest=digest)
        with self.assertRaisesRegex(lifecycle.LifecycleError, "stale"):
            self.move("request_review", actor="next-implementer", summary="Old a is insufficient",
                      evidence=[self.evidence(original)])
        replacement = self.run_work(["a"], actor="next-implementer")
        self.observe(replacement)
        self.move("request_review", actor="next-implementer", summary="Changed a rechecked; original b preserved",
                  evidence=[self.evidence(replacement), self.evidence(original, ["b"])])
        self.assertEqual(self.task()["status"], "review")
        old_record = next(json.loads(row["body"]) for row in self.board.list_comments(self.conn, self.task_id)
                          if json.loads(row["body"]).get("receipt_path") == original["receipt_path"])
        self.assertEqual(old_record["binding"], original["binding"])
        self.assertEqual(old_record["binding"]["session_id"], self.actor)
        self.assertEqual(old_record["binding"]["lifecycle"]["native_run_id"], 1)

    def test_review_continuation_keeps_original_implementation_and_partial_review_receipts(self):
        self.bind(criteria=["a", "b"])
        self.move("claim")
        implementation = self.run_work(["a", "b"])
        self.observe(implementation)
        self.handoff(implementation)
        self.move("claim_review", actor="reviewer-one")
        first = self.run_work(["a"], actor="reviewer-one")
        self.observe(first)
        self.cooperate(first, actor="reviewer-one")
        state = self.state()
        self.assertEqual(self.task()["status"], "review")
        self.assertEqual(state["continuation"]["phase"], "review")
        self.assertEqual(state["continuation"]["implementation_run_id"], 1)
        with self.assertRaises(lifecycle.LifecycleError):
            self.resume("wrong-phase")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "own independent review"):
            self.resume(self.actor, review=True)
        self.resume("reviewer-two", review=True)
        second = self.run_work(["b"], actor="reviewer-two")
        self.observe(second)
        self.move("complete", actor="reviewer-two", summary="Independent review continued on original implementation",
                  evidence=[self.evidence(first), self.evidence(second)])
        result = self.board.get_run(self.conn, 3)["metadata"]["lifecycle_completion"]
        self.assertEqual(result["implementation_run_id"], 1)
        self.assertEqual([item["tool_call_id"] for item in result["review_evidence"]],
                         [first["binding"]["tool_call_id"], second["binding"]["tool_call_id"]])

    def test_handoff_preserves_original_alias_and_refuses_a_raw_unacknowledged_claim(self):
        self.task_alias = "original-user-task"
        self.bind()
        self.move("claim")
        work = self.run_work()
        self.observe(work)
        self.cooperate(work)
        self.assertEqual(self.state()["continuation"]["task_alias"], "original-user-task")
        self.board.claim_task(self.conn, self.task_id, ttl_seconds=3600, claimer="pi:unacknowledged")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "did not acknowledge"):
            self.state()
        self.assertEqual(work["binding"]["task_id"], "original-user-task")
        self.assertEqual(work["binding"]["card_id"], self.task_id)

    def test_old_transition_receipt_survives_an_immediately_claimed_successor(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        self.observe(work)
        native = lifecycle._native

        def claim_after_commit(conn, kb, task_id, operation, guard, call, **kwargs):
            result = native(conn, kb, task_id, operation, guard, call, **kwargs)
            if operation == "handoff":
                self.resume("already-claimed-successor", digest=result["original_transition"]["handoff_sha256"])
            return result

        with mock.patch.object(lifecycle, "_native", side_effect=claim_after_commit):
            result = self.cooperate(work)
        self.assertEqual(self.task()["current_run_id"], 2)
        self.assertEqual(self.state()["actor_session_id"], "already-claimed-successor")
        self.assertEqual(result["original_transition"]["native_run_id"], 1)
        self.assertEqual(result["original_transition"]["actor_session_id"], self.actor)
        self.assertEqual(result["original_transition"]["outcome"], "handed_off")

    def test_handoff_refuses_spawned_workers_and_ended_active_run(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        self.observe(work)
        self.board.update(self.conn, self.task_id, worker_pid=123)
        with self.assertRaisesRegex(lifecycle.LifecycleError, "spawned worker"):
            self.cooperate(work)
        self.board.update(self.conn, self.task_id, worker_pid=None)
        run = self.board.get_run(self.conn, 1)
        self.board.put_run(self.conn, {**run, "worker_pid": 456})
        with self.assertRaisesRegex(lifecycle.LifecycleError, "spawned worker"):
            self.cooperate(work)
        self.board.put_run(self.conn, {**run, "ended_at": 1})
        with self.assertRaisesRegex(lifecycle.LifecycleError, "custody differ"):
            self.cooperate(work)
        self.assertEqual(self.task()["current_run_id"], 1)

    def test_handoff_admission_race_preserves_external_hold_and_original_run(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        self.observe(work)
        external = sqlite3.connect(self.db, isolation_level=None)
        external.row_factory = sqlite3.Row
        self.addCleanup(external.close)

        @contextmanager
        def hold_before_begin(conn):
            self.board.update(external, self.task_id, block_kind="owner", block_recurrences=4)
            with write_txn(conn):
                yield

        with mock.patch.object(self.kbc, "write_txn", hold_before_begin):
            with self.assertRaisesRegex(lifecycle.LifecycleError, "admission changed"):
                self.cooperate(work)
        self.assertEqual(self.task()["block_kind"], "owner")
        self.assertEqual(self.task()["block_recurrences"], 4)
        self.assertEqual(self.task()["current_run_id"], 1)
        self.assertIsNone(self.board.get_run(self.conn, 1)["outcome"])

    def test_resume_acknowledgement_rolls_back_claim_on_definition_drift_inside_transaction(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        self.observe(work)
        self.cooperate(work)
        original = self.task()["body"]
        update = self.board.update

        def drift(conn, task_id, **changes):
            if changes.get("status") == "running":
                changes["body"] = "Changed inside the claim transaction"
            return update(conn, task_id, **changes)

        with mock.patch.object(self.board, "update", side_effect=drift):
            with self.assertRaisesRegex(lifecycle.LifecycleError, "claim differs before acknowledgement"):
                self.resume("next-session")
        self.assertEqual(self.task()["body"], original)
        self.assertEqual(self.task()["status"], "ready")
        self.assertEqual(len(self.board.list_runs(self.conn, self.task_id)), 1)
        self.assertEqual(self.state()["continuation"]["status"], "available")

    def test_handoff_postcommit_failure_is_preserved_without_replay(self):
        self.bind()
        self.move("claim")
        work = self.run_work()
        self.observe(work)

        @contextmanager
        def fail_after_commit(conn):
            with write_txn(conn):
                yield
            raise RuntimeError("postcommit fixture failure")

        with mock.patch.object(self.kbc, "write_txn", fail_after_commit):
            with self.assertRaisesRegex(lifecycle.LifecycleError, "commit observed=True"):
                self.cooperate(work)
        self.assertEqual(self.task()["status"], "ready")
        self.assertEqual(self.board.get_run(self.conn, 1)["outcome"], "handed_off")
        self.assertEqual(self.state()["continuation"]["status"], "available")
        with self.assertRaises(lifecycle.LifecycleError):
            self.cooperate(work)
        self.assertEqual(len([event for event in self.board.list_events(self.conn, self.task_id)
                              if event["kind"] == "pi_lifecycle_handoff"]), 1)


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

    def test_before_commit_acknowledgement_occurs_once_across_native_commit_retry(self):
        class BusyCommitOnce:
            def __init__(self, real):
                self.real, self.first = real, True

            def __getattr__(self, name):
                return getattr(self.real, name)

            def execute(self, sql, *args):
                if sql == "COMMIT" and self.first:
                    self.first = False
                    raise sqlite3.OperationalError("database is locked")
                return self.real.execute(sql, *args)

        calls = []

        def acknowledge(conn):
            calls.append("ack")
            conn.execute("INSERT INTO effects VALUES ('one acknowledgement')")
            return {"original": 1}

        proxy = lifecycle.GuardedConnection(BusyCommitOnce(self.conn), lambda: None, acknowledge)
        proxy.execute("BEGIN IMMEDIATE")
        with self.assertRaises(sqlite3.OperationalError):
            proxy.execute("COMMIT")
        self.assertFalse(proxy.committed)
        proxy.execute("COMMIT")
        self.assertTrue(proxy.committed)
        self.assertEqual(calls, ["ack"])
        self.assertEqual(proxy.commit_result, {"original": 1})
        self.assertEqual(self.conn.execute("SELECT value FROM effects").fetchall(), [("one acknowledgement",)])

    def test_failed_acknowledgement_and_cleanup_do_not_hide_original_custody_error(self):
        class FailingRollback:
            def __init__(self, real):
                self.real = real

            def __getattr__(self, name):
                return getattr(self.real, name)

            def rollback(self):
                raise RuntimeError("initial rollback failed")

            def execute(self, sql, *args):
                if sql == "ROLLBACK":
                    raise RuntimeError("native rollback also failed")
                return self.real.execute(sql, *args)

        failure = ValueError("original handoff identity changed")

        def refuse(conn):
            raise failure

        proxy = lifecycle.GuardedConnection(FailingRollback(self.conn), lambda: None, refuse)
        proxy.execute("BEGIN IMMEDIATE")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "original handoff identity changed; rollback failed") as result:
            proxy.execute("COMMIT")
        self.assertIs(result.exception.__cause__, failure)
        # Native cleanup is allowed; it cannot replace the original exception
        # or permit another claim/body write on the poisoned transaction.
        proxy.execute("ROLLBACK")
        with self.assertRaisesRegex(lifecycle.LifecycleError, "cannot be retried"):
            proxy.execute("BEGIN IMMEDIATE")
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
