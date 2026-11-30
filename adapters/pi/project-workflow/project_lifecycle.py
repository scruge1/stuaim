"""Bind original acceptance criteria to native claims and observed workflow evidence.

This adapter uses the existing Hermes board and receipt verifier.  Its records
describe host-local structural acceptance; they do not issue SSOT authority.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path
from typing import Mapping

import project_closeout as closeout


AUTHOR_PREFIX = "pi-lifecycle:"
PROFILE = "pi-kanban-supervisor"
CLAIM_TTL = 3600
IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
HASH = re.compile(r"^[0-9a-f]{64}$")


class LifecycleError(ValueError):
    """A lifecycle operation is held without replaying its native effects."""


def _require(condition, message):
    if not condition:
        raise LifecycleError(message)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _text(value, name, maximum=256, *, trimmed=True):
    _require(isinstance(value, str) and bool(value.strip()) and len(value) <= maximum,
             name + " must be bounded nonempty text")
    _require(not trimmed or value == value.strip(), name + " must be trimmed")
    return value


def _identifier(value, name):
    _require(isinstance(value, str) and IDENTIFIER.fullmatch(value), name + " is invalid")
    return value


def _hash(value, name):
    _require(isinstance(value, str) and HASH.fullmatch(value), name + " is invalid")
    return value


def _exact(value, required, optional=frozenset()):
    _require(isinstance(value, Mapping) and required <= set(value) <= required | optional,
             "lifecycle fields differ")


def _value(value, name, default=None):
    return value.get(name, default) if isinstance(value, Mapping) else getattr(value, name, default)


def _host(host):
    _exact(host, {"session_id", "tool_call_id"}, {"source", "settlement"})
    return {name: _text(host[name], "native " + name) for name in ("session_id", "tool_call_id")}


def _definition(conn, kb, task):
    parents = kb.parent_ids(conn, _value(task, "id"))
    _require(isinstance(parents, list) and all(isinstance(item, str) for item in parents)
             and len(parents) == len(set(parents)), "native task prerequisites differ")
    return {**{key: _value(task, key) for key in ("title", "body", "completion_contract")},
            "parents": sorted(parents)}


def _task(conn, kb, identity, task_id):
    task = kb.get_task(conn, task_id)
    _require(task is not None and _value(task, "tenant") == identity["board_id"],
             "task is missing or belongs to another native board")
    return task


def _records(conn, kb, task_id):
    records = []
    for comment in sorted(kb.list_comments(conn, task_id), key=lambda item: _value(item, "id")):
        author = _value(comment, "author")
        if not isinstance(author, str) or not author.startswith(AUTHOR_PREFIX):
            continue
        try:
            value = json.loads(_value(comment, "body"))
        except (ValueError, TypeError) as exc:
            raise LifecycleError("native lifecycle record is malformed") from exc
        _require(isinstance(value, dict) and value.get("task_id") == task_id,
                 "native lifecycle record belongs to another task")
        kind = value.get("kind")
        _require(kind in {"baseline", "change", "observation", "handoff", "resume"}
                 and value.get("schema") == "pi-lifecycle-" + kind + "/v1",
                 "native lifecycle record schema differs")
        actor = _text(value.get("actor_session_id"), "recorded native session")
        _require(author == AUTHOR_PREFIX + kind + ":" + actor,
                 "native lifecycle author differs")
        records.append((int(_value(comment, "id")), value))
    return records


def _claimed_event(conn, kb, task_id, run_id):
    events = [event for event in kb.list_events(conn, task_id)
              if _value(event, "kind") == "claimed" and _value(event, "run_id") == run_id]
    _require(len(events) == 1 and isinstance(_value(events[0], "payload"), Mapping),
             "native run has no unique claim provenance")
    return dict(_value(events[0], "payload"))


def _review_record(conn, kb, task_id, baseline_sha):
    runs = [run for run in kb.list_runs(conn, task_id)
            if _value(run, "outcome") == "review_requested"]
    _require(bool(runs), "independent review requires an implementation handoff")
    run = max(runs, key=lambda item: _value(item, "id"))
    record = (_value(run, "metadata") or {}).get("lifecycle_review")
    _exact(record, {"schema", "baseline_sha256", "implementation_run_id", "actor_session_id",
                    "criterion_revisions", "evidence"}, {"implementation_sessions"})
    _require(record["schema"] == "pi-lifecycle-review/v1"
             and record["baseline_sha256"] == baseline_sha
             and record["implementation_run_id"] == _value(run, "id"),
             "native implementation handoff identity differs")
    actor = _text(record["actor_session_id"], "implementation session")
    claimed = _claimed_event(conn, kb, task_id, _value(run, "id"))
    _require(claimed.get("lock") == "pi:" + actor and claimed.get("source_status") != "review",
             "implementation handoff has no original native implementation claim")
    return record


def _origin(conn, kb, task_id, run_id):
    _require(type(run_id) is int and run_id > 0, "native continuation run is invalid")
    run = kb.get_run(conn, run_id)
    _require(run is not None and _value(run, "task_id") == task_id,
             "native continuation run belongs to another task")
    claim = _claimed_event(conn, kb, task_id, run_id)
    lock = claim.get("lock")
    _require(isinstance(lock, str) and lock.startswith("pi:") and lock[3:],
             "native continuation has no Pi claim provenance")
    return run, lock[3:], "review" if claim.get("source_status") == "review" else "implementation"


def _continuation_index(conn, kb, context):
    """Re-derive immutable handoff/resume edges from the existing native history."""
    task_id = context["task"]["id"]
    handoffs, resumes, consumed = {}, {}, {}
    events = kb.list_events(conn, task_id)
    for cid, record in context["records"]:
        if record["kind"] == "handoff":
            value, digest = record.get("handoff"), record.get("handoff_sha256")
            _exact(value, {"schema", "baseline_sha256", "native_run_id", "phase",
                           "implementation_run_id", "actor_session_id", "claim_lock", "task_alias",
                           "predecessor_handoff_sha256", "criterion_revisions", "observation_ids",
                           "evidence", "summary", "next_action", "settlement_sha256"})
            _require(value["schema"] == "pi-lifecycle-handoff/v1"
                     and _digest(value) == digest and digest not in handoffs
                     and value["baseline_sha256"] == context["baseline_sha256"],
                     "continuation handoff hash or original baseline differs")
            run, actor, phase = _origin(conn, kb, task_id, value["native_run_id"])
            _require(actor == value["actor_session_id"] == record["actor_session_id"]
                     and value["claim_lock"] == "pi:" + actor and value["phase"] == phase
                     and _value(run, "status") == "released" and _value(run, "outcome") == "handed_off"
                     and type(_value(run, "ended_at")) is int and _value(run, "ended_at") > 0
                     and (_value(run, "metadata") or {}).get("lifecycle_handoff") == value
                     and (_value(run, "metadata") or {}).get("lifecycle_handoff_sha256") == digest,
                     "original native handoff custody differs")
            prior = resumes.get(value["native_run_id"])
            _require(value["predecessor_handoff_sha256"] == (prior["handoff_sha256"] if prior else None),
                     "handoff does not preserve its acknowledged predecessor")
            _identifier(value["task_alias"], "original continuation task alias")
            ids = value["observation_ids"]
            _require(isinstance(ids, list) and all(type(item) is int and 0 < item < cid for item in ids)
                     and len(ids) == len(set(ids)), "handoff observation identities differ")
            observed = {oid: row for oid, row in context["records"] if row["kind"] == "observation"}
            inherited = set(handoffs[prior["handoff_sha256"]]["value"]["observation_ids"]) if prior else set()
            current = {oid for oid, row in observed.items() if oid < cid
                       and row["actor_session_id"] == actor
                       and (row.get("binding", {}).get("lifecycle") or {}).get("native_run_id") == value["native_run_id"]}
            _require(set(ids) == inherited | current and bool(current),
                     "handoff lost original observations or has no new settled workflow")
            matching = [event for event in events if _value(event, "kind") == "pi_lifecycle_handoff"
                        and _value(event, "run_id") == value["native_run_id"]]
            _require(len(matching) == 1 and (_value(matching[0], "payload") or {}).get("handoff_sha256") == digest,
                     "native handoff event differs")
            handoffs[digest] = {"id": cid, "value": value}
        elif record["kind"] == "resume":
            digest, run_id = record.get("handoff_sha256"), record.get("native_run_id")
            _require(digest in handoffs and digest not in consumed and run_id not in resumes,
                     "continuation acknowledgement is missing, repeated or out of order")
            handoff = handoffs[digest]["value"]
            _, actor, phase = _origin(conn, kb, task_id, run_id)
            _require(run_id > handoff["native_run_id"] and actor == record["actor_session_id"]
                     and phase == record.get("phase") == handoff["phase"]
                     and record.get("implementation_run_id") == handoff["implementation_run_id"],
                     "continuation acknowledgement changed phase or native identity")
            matching = [event for event in events if _value(event, "kind") == "pi_lifecycle_resumed"
                        and _value(event, "run_id") == run_id]
            _require(len(matching) == 1 and (_value(matching[0], "payload") or {}).get("handoff_sha256") == digest,
                     "native continuation acknowledgement event differs")
            resumes[run_id], consumed[digest] = record, run_id
    available = [digest for digest in handoffs if digest not in consumed]
    _require(len(available) <= 1, "multiple unacknowledged continuations require reconciliation")
    context.update(continuation_handoffs=handoffs, continuation_resumes=resumes,
                   continuation_available=available[0] if available else None)


def _lineage(context, run_id, actor, phase, implementation_run_id):
    """Return eligible historical observations without rewriting their identities."""
    inherited, actors = set(), {actor}
    resume = context["continuation_resumes"].get(run_id)
    seen = set()
    while resume is not None:
        digest = resume["handoff_sha256"]
        _require(digest not in seen, "continuation lineage contains a cycle")
        seen.add(digest)
        handoff = context["continuation_handoffs"][digest]["value"]
        _require(handoff["phase"] == phase and handoff["implementation_run_id"] == implementation_run_id,
                 "continuation lineage changed native phase or implementation")
        inherited.update(handoff["observation_ids"])
        actors.add(handoff["actor_session_id"])
        resume = context["continuation_resumes"].get(handoff["native_run_id"])
    return inherited, actors


def _implementation_sessions(context, handoff):
    _, actors = _lineage(context, handoff["implementation_run_id"], handoff["actor_session_id"],
                        "implementation", None)
    actors.update(row["actor_session_id"] for _, row in context["records"]
                  if row["kind"] == "observation"
                  and (row.get("binding", {}).get("lifecycle") or {}).get("phase") == "implementation"
                  and (row.get("binding", {}).get("lifecycle") or {}).get("baseline_sha256") == context["baseline_sha256"])
    _require("implementation_sessions" not in handoff or handoff["implementation_sessions"] == sorted(actors),
             "recorded implementation contributors differ")
    return actors


def _context(conn, kb, root, identity, task):
    task_id = _value(task, "id")
    _require(_value(task, "tenant") == identity["board_id"], "native board differs")
    records = _records(conn, kb, task_id)
    baselines = [(cid, row) for cid, row in records if row["kind"] == "baseline"]
    _require(len(baselines) <= 1, "ambiguous lifecycle baseline; preserve original history")
    snapshot = {key: _value(task, key) for key in (
        "id", "tenant", "status", "session_id", "assignee", "claim_lock",
        "claim_expires", "current_run_id", "worker_pid", "consecutive_failures",
        "last_failure_error", "block_kind", "block_recurrences")}
    snapshot["definition"] = _definition(conn, kb, task)
    context = {"task": snapshot, "records": records, "baseline": None,
               "baseline_sha256": None, "criterion_revisions": {}, "change_sources": {},
               "native_run_id": None, "phase": None, "implementation_run_id": None,
               "actor_session_id": None, "handoff": None, "run": None,
               "continuation_handoffs": {}, "continuation_resumes": {}, "continuation_available": None}
    if not baselines:
        return context
    baseline_id, record = baselines[0]
    baseline = record.get("baseline")
    _require(isinstance(baseline, Mapping) and _digest(baseline) == record.get("baseline_sha256"),
             "original lifecycle baseline hash differs")
    _require(baseline.get("project_id") == identity["project_id"]
             and baseline.get("board_id") == identity["board_id"]
             and baseline.get("project_root") == str(root)
             and baseline.get("task_id") == task_id,
             "original lifecycle project/task differs")
    _require(baseline.get("task_definition") == snapshot["definition"],
             "original task definition changed; goal and criteria remain frozen")
    _require(snapshot["definition"]["completion_contract"] == "local-only",
             "this lifecycle requires the existing local-only native contract")
    criteria = baseline.get("criteria")
    _require(isinstance(criteria, list) and 1 <= len(criteria) <= 20,
             "original lifecycle criteria are missing")
    revisions = {item["id"]: _digest({"baseline_sha256": record["baseline_sha256"],
                                      "criterion": item}) for item in criteria}
    _require(len(revisions) == len(criteria), "original criterion identifiers repeat")
    changes = set()
    for cid, row in records:
        if row["kind"] != "change":
            continue
        change = row.get("change")
        _require(cid > baseline_id and isinstance(change, Mapping)
                 and change.get("baseline_sha256") == record["baseline_sha256"],
                 "plan change does not bind the original baseline")
        _require(change.get("revision_id") not in changes, "plan revision identity repeats")
        changes.add(change["revision_id"])
        for criterion in change["affected_criteria"]:
            _require(criterion in revisions, "plan change names an unknown criterion")
            revisions[criterion] = _digest({"previous": revisions[criterion], "change": change})
            context["change_sources"][criterion] = {
                "path": change["evidence_path"], "sha256": change["evidence_sha256"]}
    context.update(baseline=baseline, baseline_sha256=record["baseline_sha256"],
                   criterion_revisions=revisions)
    _continuation_index(conn, kb, context)
    run_id = snapshot["current_run_id"]
    if run_id is not None or snapshot["claim_lock"] is not None:
        _require(type(run_id) is int and run_id > 0 and snapshot["status"] == "running"
                 and isinstance(snapshot["claim_lock"], str)
                 and snapshot["claim_lock"].startswith("pi:"),
                 "native lifecycle claim is missing or belongs to another owner")
        run = kb.get_run(conn, run_id)
        _require(run is not None and _value(run, "task_id") == task_id
                 and _value(run, "status") == "running"
                 and _value(run, "outcome") is None and _value(run, "ended_at") is None
                 and _value(run, "claim_lock") == snapshot["claim_lock"],
                 "active task and native run custody differ")
        for expires in (snapshot["claim_expires"], _value(run, "claim_expires")):
            _require(isinstance(expires, (int, float)) and expires > time.time(),
                     "native lifecycle claim expired; preserve the existing owner")
        claimed = _claimed_event(conn, kb, task_id, run_id)
        _require(claimed.get("lock") == snapshot["claim_lock"], "native claim provenance differs")
        phase = "review" if claimed.get("source_status") == "review" else "implementation"
        actor = _text(snapshot["claim_lock"][3:], "claim session")
        context.update(native_run_id=run_id, phase=phase, actor_session_id=actor,
                       run={key: _value(run, key) for key in (
                           "id", "task_id", "status", "claim_lock", "claim_expires", "metadata",
                           "worker_pid", "outcome", "ended_at")})
        _require(context["continuation_available"] is None,
                 "current native claim did not acknowledge the original handoff")
        if phase == "review":
            handoff = _review_record(conn, kb, task_id, record["baseline_sha256"])
            _require(actor not in _implementation_sessions(context, handoff)
                     and run_id != handoff["implementation_run_id"],
                     "independent review requires a distinct native session and run")
            context.update(handoff=handoff, implementation_run_id=handoff["implementation_run_id"])
    elif snapshot["status"] == "review":
        context["handoff"] = _review_record(conn, kb, task_id, record["baseline_sha256"])
    return context


def view(conn, kb, root, identity, task):
    """Read the existing native history; this never creates a claim or baseline."""
    context = _context(conn, kb, Path(root), identity, task)
    if context["baseline"] is None:
        return None
    digest = context["continuation_available"]
    resume = context["continuation_resumes"].get(context["native_run_id"])
    if resume:
        digest = resume["handoff_sha256"]
    continuation = None
    if digest:
        handoff = context["continuation_handoffs"][digest]["value"]
        continuation = {"schema": "pi-lifecycle-continuation/v1", "handoff_sha256": digest,
                        **{key: handoff[key] for key in ("phase", "implementation_run_id", "actor_session_id",
                                                        "task_alias", "next_action", "evidence")},
                        "from_run_id": handoff["native_run_id"],
                        "status": "resumed" if resume else "available",
                        "resumed_run_id": context["native_run_id"] if resume else None}
    return {"status": "bound", "continuation": continuation, **{key: context[key] for key in (
        "baseline", "baseline_sha256", "criterion_revisions", "native_run_id", "phase",
        "implementation_run_id", "actor_session_id")},
        "semantic_limit": "Host-local structural evidence; independent review must assess the original goal."}


class FileCustody:
    """Recheck verified files across SQL admission; no replacement verifier."""

    def __init__(self):
        self.files = {}

    @staticmethod
    def _stat(path):
        path = Path(path).absolute()
        target = path.resolve(strict=True)
        stat = target.stat()
        _require(target.is_file(), "lifecycle evidence must be a regular file")
        return str(target), (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    @classmethod
    def _read(cls, path):
        before = cls._stat(path)
        digest = hashlib.sha256()
        with Path(before[0]).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        _require(cls._stat(path) == before,
                 "lifecycle evidence changed while being read")
        return *before, digest.hexdigest()

    def add(self, path, digest=None):
        path = str(Path(path).absolute())
        value = self._read(path)
        _require(digest is None or value[2] == digest, "lifecycle evidence hash differs")
        _require(path not in self.files or self.files[path] == value,
                 "lifecycle evidence changed during verification")
        self.files[path] = value

    def check(self, *, stat_only=False):
        for path, expected in self.files.items():
            current = self._stat(path) if stat_only else self._read(path)
            _require(current == (expected[:2] if stat_only else expected),
                     "lifecycle evidence changed before native commit")


class GuardedConnection:
    """Guard the first native transaction while preserving its postcommit work."""

    def __init__(self, conn, guard, before_commit=None):
        _require(not conn.in_transaction, "lifecycle requires its own native transaction")
        self.connection, self.guard = conn, guard
        self.guarded = self.committed = self.poisoned = False
        self.before_commit, self.finalized, self.commit_result = before_commit, False, None

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def execute(self, sql, *args, **kwargs):
        command = " ".join(sql.strip().rstrip(";").upper().split())
        if self.poisoned and command == "ROLLBACK":
            if self.connection.in_transaction:
                # Native cleanup may ask again after our own rollback failed.
                # Never replace the original custody error with this cleanup.
                try:
                    return self.connection.execute(sql, *args, **kwargs)
                except Exception:
                    return None
            return None
        _require(not self.poisoned, "failed lifecycle transaction cannot be retried")
        if command == "COMMIT" and self.guarded and not self.finalized and self.before_commit is not None:
            try:
                self.commit_result = self.before_commit(self.connection)
                # Native COMMIT may be retried on SQLITE_BUSY. Its admission
                # acknowledgement and receipt must be written exactly once.
                self.finalized = True
            except BaseException as exc:
                self.poisoned = True
                rollback_error = ""
                try:
                    self.connection.rollback()
                except Exception as failure:
                    rollback_error = "; rollback failed: " + type(failure).__name__
                raise LifecycleError("lifecycle commit custody changed: " + str(exc) + rollback_error) from exc
        result = self.connection.execute(sql, *args, **kwargs)
        if command == "BEGIN IMMEDIATE" and not self.guarded:
            try:
                self.guard()
            except BaseException as exc:
                self.poisoned = True
                rollback_error = ""
                try:
                    self.connection.rollback()
                except Exception as failure:
                    rollback_error = "; rollback failed: " + type(failure).__name__
                # A SQLite busy-looking guard failure must not enter native
                # BEGIN retries and skip the host guard on a second attempt.
                raise LifecycleError("lifecycle admission changed: " + str(exc) + rollback_error) from exc
            self.guarded = True
        if command == "COMMIT" and self.guarded:
            self.committed = True
        return result


def _guard(conn, kb, root, identity, task_id, expected, custody):
    def check():
        current = _context(conn, kb, root, identity, _task(conn, kb, identity, task_id))
        _require(current == expected, "task, claim or criterion history changed during admission")
        # Content is verified before admission.  Under the SQLite lock, check
        # canonical target/inode/size/mtime/ctime without hashing large outputs.
        custody.check(stat_only=True)
    return check


def _native(conn, kb, task_id, operation, guard, call, *, before_commit=None):
    proxy = GuardedConnection(conn, guard, before_commit)
    try:
        result = call(proxy)
    except Exception as exc:
        try:
            task = kb.get_task(conn, task_id)
            state = f"current status={_value(task, 'status')}, run={_value(task, 'current_run_id')}"
        except Exception as failure:
            state = "current state unknown; native readback failed: " + type(failure).__name__
        raise LifecycleError(
            f"native {operation} held; commit observed={proxy.committed}; "
            f"{state}. "
            "Preserve the native history; do not replay uncertain effects. " + str(exc)) from exc
    accepted = result[0] if isinstance(result, tuple) else result
    _require(bool(accepted) and proxy.guarded,
             "native lifecycle transition was refused; preserve its current state and history")
    if before_commit is not None:
        _require(proxy.committed, "native lifecycle commit was not observed; reconcile before replay")
        return proxy.commit_result
    return result


def _comment(conn, kb, kbc, task_id, host, kind, payload, guard):
    record = {"schema": "pi-lifecycle-" + kind + "/v1", "kind": kind, "task_id": task_id,
              "actor_session_id": host["session_id"], "tool_call_id": host["tool_call_id"], **payload}
    _require(not conn.in_transaction, "lifecycle record requires its own native transaction")
    with kbc.write_txn(conn):
        guard()
        return kb.add_comment(conn, task_id, AUTHOR_PREFIX + kind + ":" + host["session_id"],
                              _canonical(record))


def _source(value, actor, root, identity, task, source_id):
    required = {"id", "session", "text", "source", "sha256", "project", "entry_id", "at", "images"}
    _exact(value, required)
    _require(value["id"] == source_id and value["session"] == actor["session_id"]
             and _value(task, "session_id") == actor["session_id"],
             "baseline requires this actual session's original captured task")
    _text(value["entry_id"], "native source entry")
    _require(value["source"] in {"interactive", "rpc"}, "baseline source is not verified owner input")
    source_text = _text(value["text"], "original source text", 32000, trimmed=False)
    _require(type(value["at"]) in {int, float} and math.isfinite(value["at"]),
             "native source time is invalid")
    _require(type(value["images"]) is int and value["images"] >= 0,
             "native source image count is invalid")
    _require(value["images"] == 0,
             "baseline requires a complete captured text source; attachment byte custody is unavailable")
    _require(value["project"] == {"root": str(root), "projectId": identity["project_id"],
                                   "boardId": identity["board_id"]},
             "captured source belongs to another or unbound project")
    # Native capture hashes JSON.stringify(text), preserving Unicode and escapes.
    digest = hashlib.sha256(json.dumps(source_text, ensure_ascii=False, separators=(",", ":"))
                            .encode("utf-8")).hexdigest()
    _require(_hash(value["sha256"], "source hash") == digest, "native source text hash differs")
    marker = (r"^Pi request " + re.escape(value["session"] + "/" + source_id)
              + r"/[0-9]+\nSource SHA256: " + digest + r"\n")
    _require(re.match(marker, _value(task, "body") or "") is not None,
             "original task body does not bind this native source")
    return json.loads(_canonical(value))


def _owned(context, host):
    _require(context["baseline"] is not None and context["native_run_id"] is not None
             and context["actor_session_id"] == host["session_id"],
             "operation requires this session's live original native claim")


def _change_custody(root, context, custody):
    for source in context["change_sources"].values():
        custody.add(closeout._inside(root, source["path"], "plan evidence"), source["sha256"])


def _receipt(root, identity, task, conn, kb, path, digest, binding, custody):
    receipt_path, receipt, digest = closeout._load_receipt(root, path, digest)
    task_root = closeout._receipt_task_root(root, receipt_path)
    for value in [receipt_path, receipt_path.parent / "task.json", receipt_path.parent / "plan.json"]:
        custody.add(value)
    for row in receipt.get("control_files", []) + receipt.get("outputs", []):
        custody.add(closeout._inside(task_root, row["path"], "workflow control/output"), row["sha256"])
    for attempt in receipt.get("attempts", []):
        custody.add(closeout._inside(task_root, attempt["process_trace"], "workflow trace"),
                    attempt["process_trace_sha256"])
    custody.add(closeout._inside(task_root, receipt["event_log"], "workflow event log"))
    if receipt.get("research") is not None:
        research = receipt["research"]
        custody.add(closeout._inside(task_root, research["path"], "workflow research"), research["sha256"])
    # Preserve the source closure already checked by _bound_receipt's existing
    # supervisor loader; this does not replace that loader or receipt verifier.
    directory = Path(closeout.__file__).resolve().parent
    config_path = directory / "everyday-runtime.json"
    custody.add(config_path)
    custody.add(directory / "everyday_workflow.py")
    custody.add(Path(closeout.__file__))
    config = json.loads(config_path.read_bytes())
    runtime = Path(config["runtime"])
    manifest = runtime / "runtime-manifest.json"
    custody.add(manifest, config["runtime_manifest_sha256"])
    for row in json.loads(manifest.read_bytes())["files"]:
        custody.add(closeout._inside(runtime, row["path"], "runtime source"), row["sha256"])
    task_snapshot = {"task": {"id": _value(task, "id"), "tenant": _value(task, "tenant"),
                             **{key: _value(task, key) for key in ("title", "body", "completion_contract")}},
                     "parents": kb.parent_ids(conn, _value(task, "id"))}
    verified = closeout._bound_receipt(root, identity,
        {"task_id": binding["task_id"], "card_id": _value(task, "id")},
        task_snapshot, receipt_path, receipt, digest)
    _require(verified == binding, "observed workflow binding differs from the verified receipt")
    custody.check()
    return str(receipt_path), receipt["run_id"]


def _binding(context, binding, actor, run_id, phase, implementation_run_id, criteria, *, selected_only=False):
    _require(isinstance(binding, Mapping) and binding.get("session_id") == actor,
             "workflow observation belongs to another native session")
    _exact(binding.get("lifecycle"), {"schema", "baseline_sha256", "native_run_id", "phase",
                                      "implementation_run_id", "criterion_revisions"})
    expected = {"schema": "pi-workflow-lifecycle/v1", "baseline_sha256": context["baseline_sha256"],
                "native_run_id": run_id, "phase": phase, "implementation_run_id": implementation_run_id,
                "criterion_revisions": {key: context["criterion_revisions"][key] for key in criteria}}
    actual = binding["lifecycle"]
    if selected_only:
        revisions = actual["criterion_revisions"]
        _require(isinstance(revisions, Mapping)
                 and set(criteria) <= set(revisions) <= set(context["criterion_revisions"]),
                 "consumed criteria were not covered by the actual workflow")
        actual = {**actual, "criterion_revisions": {key: revisions[key] for key in criteria}}
    _require(actual == expected,
             "workflow evidence has a stale baseline, native phase/run or criterion revision")


def _bundle(conn, kb, root, identity, task, context, values, actor, run_id, phase,
            implementation_run_id, custody, *, recorded=False, complete=True):
    _require(isinstance(values, list) and (1 if complete else 0) <= len(values) <= 20,
             "terminal criterion evidence is required" if complete else "partial criterion evidence is invalid")
    covered, result = [], []
    observations = [(cid, row) for cid, row in context["records"] if row["kind"] == "observation"]
    inherited, _ = _lineage(context, run_id, actor, phase, implementation_run_id)
    for item in values:
        fields = {"receipt_path", "receipt_sha256", "criteria"}
        if recorded:
            fields |= {"receipt_run_id", "observation_id", "tool_call_id"}
        _exact(item, fields)
        criteria = item["criteria"]
        _require(isinstance(criteria, list) and criteria and all(isinstance(key, str) for key in criteria)
                 and len(criteria) == len(set(criteria))
                 and set(criteria) <= set(context["criterion_revisions"]),
                 "terminal evidence names unknown or repeated criteria")
        covered.extend(criteria)
        path = str(closeout._inside(root, item["receipt_path"], "receipt_path"))
        matches = [(cid, row) for cid, row in observations
                   if row.get("receipt_path") == path and row.get("receipt_sha256") == item["receipt_sha256"]
                   and (cid in inherited or (row["actor_session_id"] == actor
                        and (row.get("binding", {}).get("lifecycle") or {}).get("native_run_id") == run_id))]
        _require(len(matches) == 1, "terminal evidence needs one actual host success observation")
        cid, observation = matches[0]
        binding = observation["binding"]
        original_run = binding["lifecycle"]["native_run_id"]
        _binding(context, binding, observation["actor_session_id"], original_run, phase,
                 implementation_run_id, criteria, selected_only=True)
        _require(binding.get("tool_call_id") == observation["tool_call_id"],
                 "observed native tool call differs")
        actual_path, receipt_run = _receipt(root, identity, task, conn, kb, path,
                                           item["receipt_sha256"], binding, custody)
        entry = {"receipt_path": actual_path, "receipt_sha256": item["receipt_sha256"],
                 "criteria": criteria, "receipt_run_id": receipt_run,
                 "observation_id": cid, "tool_call_id": observation["tool_call_id"]}
        _require(not recorded or entry == item, "recorded implementation evidence differs")
        result.append(entry)
    _require(len(covered) == len(set(covered))
             and (not complete or set(covered) == set(context["criterion_revisions"])),
             "terminal evidence must cover the original current criteria exactly once")
    return result


def _settlement(conn, kb, root, identity, context, actor, host, custody):
    """Check host-only settlement against this run's immutable observations.

    Selected criterion evidence is reverified by _bundle. Historical intermediate
    output bytes may have been replaced by a later observed step; its immutable
    receipt and original attribution remain history, not current acceptance.
    """
    value = host.get("settlement")
    _exact(value, {"schema", "task_id", "task_alias", "project_id", "board_id", "baseline_sha256",
                   "native_run_id", "phase", "implementation_run_id", "claim_lock", "generation", "calls"})
    _require(value["schema"] == "pi-lifecycle-settlement/v1"
             and type(value["native_run_id"]) is int
             and (value["implementation_run_id"] is None or type(value["implementation_run_id"]) is int)
             and value["task_id"] == context["task"]["id"]
             and value["project_id"] == identity["project_id"] and value["board_id"] == identity["board_id"]
             and value["claim_lock"] == context["task"]["claim_lock"] == "pi:" + actor["session_id"]
             and all(value[key] == context[key] for key in (
                 "baseline_sha256", "native_run_id", "phase", "implementation_run_id"))
             and type(value["generation"]) is int and value["generation"] > 0,
             "host settlement does not bind the actual original native owner")
    alias = _identifier(value["task_alias"], "settled task alias")
    resume = context["continuation_resumes"].get(context["native_run_id"])
    if resume:
        _require(alias == context["continuation_handoffs"][resume["handoff_sha256"]]["value"]["task_alias"],
                 "continuation replaced the original task alias")
    calls = value["calls"]
    _require(isinstance(calls, list), "settled workflow calls must be a list")
    actual, expected, ids = {}, {}, []
    for call in calls:
        _exact(call, {"tool_call_id", "binding_sha256", "receipt_path", "receipt_sha256"})
        call_id = _text(call["tool_call_id"], "settled workflow call")
        _require(call_id not in actual, "settled workflow call identity repeats")
        actual[call_id] = dict(call)
    for cid, row in context["records"]:
        if row["kind"] != "observation":
            continue
        binding = row["binding"]
        if (binding.get("lifecycle") or {}).get("native_run_id") != context["native_run_id"]:
            continue
        _require(row["actor_session_id"] == actor["session_id"] and binding.get("task_id") == alias,
                 "current native run observation has different original attribution")
        _binding(context, binding, actor["session_id"], context["native_run_id"], context["phase"],
                 context["implementation_run_id"], [], selected_only=True)
        call_id = row["tool_call_id"]
        _require(call_id not in expected and binding.get("tool_call_id") == call_id,
                 "current native run observation identity repeats")
        expected[call_id] = {"tool_call_id": call_id, "binding_sha256": _digest(binding),
                             "receipt_path": row["receipt_path"], "receipt_sha256": row["receipt_sha256"]}
        custody.add(closeout._inside(root, row["receipt_path"], "settled receipt"), row["receipt_sha256"])
        ids.append(cid)
    _require(actual == expected, "host settlement does not exactly cover actual current-run observations")
    return value, ids


def _transition_receipt(conn, kb, context, actor, outcome, event_kind, handoff_sha=None):
    """Capture the original ended run inside its transaction, never current show()."""
    task_id, run_id = context["task"]["id"], context["native_run_id"]
    run, session, phase = _origin(conn, kb, task_id, run_id)
    _require(session == actor["session_id"] and phase == context["phase"]
             and _value(run, "outcome") == outcome and _value(run, "status") != "running"
             and type(_value(run, "ended_at")) is int and _value(run, "ended_at") > 0,
             "native original run did not reach the requested phase boundary")
    events = [event for event in kb.list_events(conn, task_id)
              if _value(event, "kind") == event_kind and _value(event, "run_id") == run_id]
    _require(len(events) == 1 and type(_value(events[0], "id")) is int and _value(events[0], "id") > 0,
             "native original phase event is missing or ambiguous")
    receipt = {"schema": "pi-lifecycle-transition/v1", "task_id": task_id,
               "baseline_sha256": context["baseline_sha256"], "native_run_id": run_id,
               "phase": phase, "actor_session_id": session, "tool_call_id": actor["tool_call_id"],
               "outcome": outcome, "native_event_id": _value(events[0], "id"),
               "ended_at": _value(run, "ended_at"), "handoff_sha256": handoff_sha,
               "acceptance_granted": False}
    return {"original_transition": receipt}


def _resume_ack(conn, kb, root, identity, context, actor, digest):
    task_id = context["task"]["id"]
    task = _task(conn, kb, identity, task_id)
    run_id = _value(task, "current_run_id")
    # A refused native claim may commit its own dependency hold. It creates no
    # acknowledgement and _native will still report the refused operation.
    if run_id is None:
        return None
    run, session, phase = _origin(conn, kb, task_id, run_id)
    handoff = context["continuation_handoffs"][digest]["value"]
    _require(session == actor["session_id"] and phase == handoff["phase"]
             and run_id > handoff["native_run_id"] and _value(task, "status") == "running"
             and _value(task, "claim_lock") == _value(run, "claim_lock") == "pi:" + session
             and _value(run, "status") == "running" and _value(run, "outcome") is None
             and _value(run, "ended_at") is None and _value(task, "worker_pid") is None
             and _value(run, "worker_pid") is None
             and _definition(conn, kb, task) == context["task"]["definition"],
             "native continuation claim differs before acknowledgement")
    record = {"schema": "pi-lifecycle-resume/v1", "kind": "resume", "task_id": task_id,
              "actor_session_id": session, "tool_call_id": actor["tool_call_id"],
              "handoff_sha256": digest, "native_run_id": run_id, "phase": phase,
              "implementation_run_id": handoff["implementation_run_id"]}
    kb.add_comment(conn, task_id, AUTHOR_PREFIX + "resume:" + session, _canonical(record))
    kb._append_event(conn, task_id, "pi_lifecycle_resumed",
                     {"handoff_sha256": digest, "from_run_id": handoff["native_run_id"]}, run_id=run_id)
    return {"resumed_handoff_sha256": digest, "native_run_id": run_id}


def _handoff(conn, kb, kbc, root, identity, task, context, actor, request, settlement, observed, custody, guard):
    _require(bool(observed), "cooperative handoff requires new settled workflow evidence in this run")
    _require(context["task"]["worker_pid"] is None and context["run"]["worker_pid"] is None,
             "cooperative handoff cannot release an externally spawned worker")
    summary = _text(request.get("summary"), "handoff summary", 4000)
    next_action = _text(request.get("next_action"), "handoff next action", 2000)
    evidence = _bundle(conn, kb, root, identity, task, context, request.get("evidence", []),
                       actor["session_id"], context["native_run_id"], context["phase"],
                       context["implementation_run_id"], custody, complete=False)
    inherited, _ = _lineage(context, context["native_run_id"], actor["session_id"],
                            context["phase"], context["implementation_run_id"])
    prior = context["continuation_resumes"].get(context["native_run_id"])
    value = {"schema": "pi-lifecycle-handoff/v1", "baseline_sha256": context["baseline_sha256"],
             "native_run_id": context["native_run_id"], "phase": context["phase"],
             "implementation_run_id": context["implementation_run_id"], "actor_session_id": actor["session_id"],
             "claim_lock": context["task"]["claim_lock"], "task_alias": settlement["task_alias"],
             "predecessor_handoff_sha256": prior["handoff_sha256"] if prior else None,
             "criterion_revisions": context["criterion_revisions"],
             "observation_ids": sorted(inherited | set(observed)), "evidence": evidence,
             "summary": summary, "next_action": next_action, "settlement_sha256": _digest(settlement)}
    digest, task_id, run_id = _digest(value), context["task"]["id"], context["native_run_id"]
    target_status = "review" if context["phase"] == "review" else "ready"

    def release(proxy):
        with kbc.write_txn(proxy):
            changed = proxy.execute(
                "UPDATE tasks SET status=?, claim_lock=NULL, claim_expires=NULL "
                "WHERE id=? AND tenant=? AND status='running' AND current_run_id=? "
                "AND claim_lock=? AND claim_expires=? AND worker_pid IS NULL",
                (target_status, task_id, identity["board_id"], run_id,
                 context["task"]["claim_lock"], context["task"]["claim_expires"])).rowcount
            _require(changed == 1, "original native claim changed before cooperative handoff")
            metadata = {**(context["run"]["metadata"] or {}), "ssot_authority": "none",
                        "lifecycle_handoff": value, "lifecycle_handoff_sha256": digest}
            ended = kb._end_run(proxy, task_id, outcome="handed_off", status="released",
                                summary=summary, metadata=metadata)
            _require(ended == run_id, "native handoff ended a different original run")
            record = {"schema": "pi-lifecycle-handoff/v1", "kind": "handoff", "task_id": task_id,
                      "actor_session_id": actor["session_id"], "tool_call_id": actor["tool_call_id"],
                      "handoff": value, "handoff_sha256": digest}
            kb.add_comment(proxy, task_id, AUTHOR_PREFIX + "handoff:" + actor["session_id"], _canonical(record))
            kb._append_event(proxy, task_id, "pi_lifecycle_handoff",
                             {"handoff_sha256": digest, "phase": context["phase"],
                              "resume_status": target_status, "acceptance_granted": False}, run_id=run_id)
        return True

    return _native(conn, kb, task_id, "handoff", guard, release,
                   before_commit=lambda current: _transition_receipt(
                       current, kb, context, actor, "handed_off", "pi_lifecycle_handoff", digest))


def dispatch(conn, kb, kbc, root, identity, request, host):
    """Execute one explicit lifecycle operation under the existing native owner."""
    root = Path(root).resolve(strict=True)
    actor = _host(host)
    task_id = _identifier(request.get("task_id"), "task_id")
    task = _task(conn, kb, identity, task_id)
    context = _context(conn, kb, root, identity, task)
    custody = FileCustody()
    guard = _guard(conn, kb, root, identity, task_id, context, custody)
    action = request.get("action")
    common = {"action", "project_root", "task_id"}
    if action == "lifecycle_bind":
        _exact(request, common | {"source_id", "goal", "criteria", "reopen_trigger"})
        source_id = _identifier(request["source_id"], "source_id")
        source = _source(host.get("source"), actor, root, identity, task, source_id)
        criteria = request["criteria"]
        _require(isinstance(criteria, list) and 1 <= len(criteria) <= 20,
                 "criteria must contain one through twenty items")
        clean = []
        for item in criteria:
            _exact(item, {"id", "requirement"})
            clean.append({"id": _identifier(item["id"], "criterion id"),
                          "requirement": _text(item["requirement"], "criterion requirement", 500)})
        _require(len({row["id"] for row in clean}) == len(clean), "criterion identifiers must be unique")
        baseline = {"project_root": str(root), "project_id": identity["project_id"],
                    "board_id": identity["board_id"], "task_id": task_id,
                    "task_definition": context["task"]["definition"], "source": source,
                    "goal": _text(request["goal"], "original goal", 1000), "criteria": clean,
                    "reopen_trigger": _text(request["reopen_trigger"], "reopen trigger", 1000)}
        if context["baseline"] is not None:
            _require(baseline == context["baseline"], "original goal and criteria are frozen")
            return {"idempotent": True}
        _require(context["task"]["definition"]["completion_contract"] == "local-only",
                 "lifecycle supports the existing local-only native contract")
        _require(context["task"]["status"] == "ready"
                 and context["task"]["claim_lock"] is None
                 and context["task"]["current_run_id"] is None,
                 "specify and schedule the original task before binding its ready lifecycle")
        if _value(task, "assignee") is None:
            _require(not context["task"]["consecutive_failures"]
                     and not context["task"]["last_failure_error"]
                     and not context["task"]["block_kind"] and not context["task"]["block_recurrences"],
                     "initial assignment cannot clear prior native failure/hold state")
            expected_assignment = json.loads(_canonical(context))
            expected_assignment["task"]["assignee"] = PROFILE
            expected_assignment["task"]["consecutive_failures"] = 0
            expected_assignment["task"]["last_failure_error"] = None
            _native(conn, kb, task_id, "initial assignment", guard,
                    lambda proxy: kb.assign_task(proxy, task_id, PROFILE))
            task = _task(conn, kb, identity, task_id)
            context = _context(conn, kb, root, identity, task)
            # Assignment has already committed.  Never adopt unrelated task or
            # source changes that occurred before the following baseline write.
            expected_assignment["records"] = [tuple(row) for row in expected_assignment["records"]]
            _require(context == expected_assignment,
                     "native assignment committed but task custody changed; preserve history without binding")
            guard = _guard(conn, kb, root, identity, task_id, context, custody)
        cid = _comment(conn, kb, kbc, task_id, actor, "baseline",
                       {"baseline": baseline, "baseline_sha256": _digest(baseline)}, guard)
        return {"comment_id": cid}
    _require(context["baseline"] is not None, "bind the original native source and criteria first")
    if action == "lifecycle_change":
        _exact(request, common | {"change"})
        _require(context["task"]["status"] not in {"done", "archived"}, "closed lifecycle cannot be replanned")
        if context["native_run_id"] is not None:
            _owned(context, actor)
        else:
            _require(context["task"]["session_id"] == actor["session_id"],
                     "plan refinement requires the original session or active native owner")
        change = request["change"]
        _exact(change, {"baseline_sha256", "revision_id", "evidence_path", "evidence_sha256",
                        "affected_steps", "affected_criteria", "changed_assumption", "next_action"})
        _require(change["baseline_sha256"] == context["baseline_sha256"], "plan baseline differs")
        _identifier(change["revision_id"], "revision id")
        for name in ("affected_steps", "affected_criteria"):
            values = change[name]
            _require(isinstance(values, list) and len(values) <= 30
                     and all(isinstance(item, str) for item in values)
                     and len(values) == len(set(values)), name + " must contain unique identifiers")
            for item in values:
                _identifier(item, name)
        _require(bool(change["affected_steps"])
                 and set(change["affected_criteria"]) <= set(context["criterion_revisions"]),
                 "plan change requires affected steps and known criteria")
        _text(change["changed_assumption"], "changed assumption", 2000)
        _text(change["next_action"], "next action", 2000)
        evidence = closeout._inside(root, change["evidence_path"], "plan evidence")
        custody.add(evidence, _hash(change["evidence_sha256"], "plan evidence hash"))
        for _, old in context["records"]:
            if old["kind"] == "change" and old["change"]["revision_id"] == change["revision_id"]:
                _require(old["change"] == change, "revision identity already records another change")
                return {"idempotent": True}
        return {"comment_id": _comment(conn, kb, kbc, task_id, actor, "change", {"change": change}, guard)}
    if action == "lifecycle_observe":
        _exact(request, common | {"binding", "receipt_path", "receipt_sha256"})
        _owned(context, actor)
        binding = request["binding"]
        _require(isinstance(binding, Mapping) and binding.get("tool_call_id") == actor["tool_call_id"],
                 "observation must come from the actual original workflow tool result")
        revisions = (binding.get("lifecycle") or {}).get("criterion_revisions")
        _require(isinstance(revisions, Mapping) and set(revisions) <= set(context["criterion_revisions"]),
                 "observed criteria differ")
        _binding(context, binding, actor["session_id"], context["native_run_id"],
                 context["phase"], context["implementation_run_id"], list(revisions))
        _change_custody(root, context, custody)
        path, run = _receipt(root, identity, task, conn, kb, request["receipt_path"],
                             request["receipt_sha256"], binding, custody)
        payload = {"binding": binding, "receipt_path": path,
                   "receipt_sha256": request["receipt_sha256"], "receipt_run_id": run}
        for _, old in context["records"]:
            if (old["kind"] == "observation" and old["actor_session_id"] == actor["session_id"]
                    and old["tool_call_id"] == actor["tool_call_id"]):
                _require(all(old.get(key) == value for key, value in payload.items()),
                         "native observation identity already records another result")
                return {"idempotent": True}
        return {"comment_id": _comment(conn, kb, kbc, task_id, actor, "observation", payload, guard)}
    _require(action in {"lifecycle_move", "move"}, "unsupported lifecycle action")
    _exact(request, common | {"transition"}, {"summary", "reason", "evidence", "next_action", "resume_handoff_sha256"})
    transition = request["transition"]
    if transition in {"claim", "claim_review"}:
        expected_status = "ready" if transition == "claim" else "review"
        _require(context["task"]["status"] == expected_status
                 and context["task"]["claim_lock"] is None
                 and context["task"]["current_run_id"] is None,
                 "native claim requires its unclaimed original ready/review task")
        _require(bool(context["task"]["assignee"]), "native implementation profile is missing")
        _require(context["task"]["worker_pid"] is None, "native continuation cannot claim a spawned worker")
        digest = context["continuation_available"]
        _require(request.get("resume_handoff_sha256") == digest,
                 "claim must acknowledge the exact available original handoff")
        before_commit = None
        if digest:
            continuation = context["continuation_handoffs"][digest]["value"]
            _require(continuation["phase"] == ("review" if transition == "claim_review" else "implementation"),
                     "continuation claim would change the original native phase")
            _change_custody(root, context, custody)
            observations = {cid: row for cid, row in context["records"] if row["kind"] == "observation"}
            for cid in continuation["observation_ids"]:
                row = observations[cid]
                custody.add(closeout._inside(root, row["receipt_path"], "inherited receipt"), row["receipt_sha256"])
            # Changed criteria lose their old coverage. Unaffected selected
            # evidence is still checked before the fresh run adopts its lineage.
            retained = []
            for item in continuation["evidence"]:
                criteria = [key for key in item["criteria"]
                            if continuation["criterion_revisions"].get(key) == context["criterion_revisions"].get(key)]
                if criteria:
                    retained.append({"receipt_path": item["receipt_path"],
                                     "receipt_sha256": item["receipt_sha256"], "criteria": criteria})
            _bundle(conn, kb, root, identity, task, context, retained,
                    continuation["actor_session_id"], continuation["native_run_id"], continuation["phase"],
                    continuation["implementation_run_id"], custody, complete=False)
            def before_commit(current):
                return _resume_ack(current, kb, root, identity, context, actor, digest)
        if transition == "claim_review":
            handoff = context["handoff"]
            _require(handoff is not None and actor["session_id"] not in _implementation_sessions(context, handoff),
                     "implementation cannot claim its own independent review")
        function = kb.claim_task if transition == "claim" else kb.claim_review_task
        return _native(conn, kb, task_id, transition, guard,
                       lambda proxy: function(proxy, task_id, ttl_seconds=CLAIM_TTL,
                                              claimer="pi:" + actor["session_id"]), before_commit=before_commit)
    _owned(context, actor)
    run_id = context["native_run_id"]
    if transition == "heartbeat":
        return _native(conn, kb, task_id, transition, guard,
                       lambda proxy: kb.heartbeat_claim(proxy, task_id, ttl_seconds=CLAIM_TTL,
                                                       claimer="pi:" + actor["session_id"]))
    _require(transition in {"handoff", "request_review", "request_changes", "complete"},
             "unsupported bound lifecycle transition")
    settlement, observed = _settlement(conn, kb, root, identity, context, actor, host, custody)
    _change_custody(root, context, custody)
    if transition == "handoff":
        return _handoff(conn, kb, kbc, root, identity, task, context, actor, request,
                        settlement, observed, custody, guard)
    if transition == "request_changes":
        _require(context["phase"] == "review", "changes require an actual independent review claim")
        reason = _text(request.get("reason"), "review changes reason", 2000)
        return _native(conn, kb, task_id, transition, guard,
                       lambda proxy: kb.request_changes(proxy, task_id, reason=reason, expected_run_id=run_id),
                       before_commit=lambda current: _transition_receipt(
                           current, kb, context, actor, "changes_requested", "changes_requested"))
    summary = _text(request.get("summary"), "native lifecycle summary", 4000)
    if transition == "request_review":
        _require(context["phase"] == "implementation", "review handoff requires the implementation claim")
        evidence = _bundle(conn, kb, root, identity, task, context, request.get("evidence"),
                           actor["session_id"], run_id, "implementation", None, custody)
        record = {"schema": "pi-lifecycle-review/v1", "baseline_sha256": context["baseline_sha256"],
                  "implementation_run_id": run_id, "actor_session_id": actor["session_id"],
                  "criterion_revisions": context["criterion_revisions"], "evidence": evidence}
        record["implementation_sessions"] = sorted(_implementation_sessions(context, record))
        return _native(conn, kb, task_id, transition, guard,
                       lambda proxy: kb.request_review(proxy, task_id, summary=summary,
                           metadata={"ssot_authority": "none", "lifecycle_review": record},
                           reviewer=PROFILE, expected_run_id=run_id, force=False),
                       before_commit=lambda current: _transition_receipt(
                           current, kb, context, actor, "review_requested", "review_requested"))
    _require(context["phase"] == "review", "complete requires a distinct actual native review claim")
    handoff = context["handoff"]
    _require(handoff["criterion_revisions"] == context["criterion_revisions"],
             "implementation criterion evidence is stale after the plan change")
    implementation = _bundle(conn, kb, root, identity, task, context, handoff["evidence"],
        handoff["actor_session_id"], handoff["implementation_run_id"], "implementation", None,
        custody, recorded=True)
    review = _bundle(conn, kb, root, identity, task, context, request.get("evidence"),
        actor["session_id"], run_id, "review", handoff["implementation_run_id"], custody)
    for field in ("receipt_path", "receipt_sha256", "receipt_run_id"):
        _require(not ({row[field] for row in implementation} & {row[field] for row in review}),
                 "independent review cannot reuse an implementation receipt")
    record = {"schema": "pi-lifecycle-completion/v1", "baseline_sha256": context["baseline_sha256"],
              "implementation_run_id": handoff["implementation_run_id"], "review_run_id": run_id,
              "actor_session_id": actor["session_id"], "criterion_revisions": context["criterion_revisions"],
              "implementation_evidence": implementation, "review_evidence": review}
    return _native(conn, kb, task_id, transition, guard,
                   lambda proxy: kb.complete_task(proxy, task_id, summary=summary,
                       metadata={"ssot_authority": "none", "lifecycle_completion": record},
                       expected_run_id=run_id, fire_lifecycle_hook=False),
                   before_commit=lambda current: _transition_receipt(
                       current, kb, context, actor, "completed", "completed"))
