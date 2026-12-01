"""Real supervisor/closeout path; explicit forwarding guard, no model or board service.

The forwarding fixture does not qualify the Linux owner/process-tree guard.
"""
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "adapters/pi/project-workflow"
sys.path.insert(0, str(WORKFLOW))
from project_identity import initialize_identity  # noqa: E402


def load(name, source):
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PiWorkflowBindingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pi-bound-workflow-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "project"
        self.root.mkdir()
        environment = mock.patch.dict(os.environ, {"PI_PROJECT_STATE_BASE": str(self.base / "state")})
        environment.start()
        self.addCleanup(environment.stop)
        self.identity, _ = initialize_identity(self.root)
        self.runtime = self.base / "runtime"
        self.workflow = self.runtime / "adapters/pi/project-workflow"
        self.workflow.mkdir(parents=True)
        (self.runtime / "harness").mkdir()
        for name in ("everyday_workflow.py", "project_closeout.py"):
            shutil.copyfile(WORKFLOW / name, self.workflow / name)
        shutil.copyfile(ROOT / "harness/enforcement.py", self.runtime / "harness/enforcement.py")
        (self.runtime / "pi-task-worker.py").write_text(
            "import subprocess,sys\nraise SystemExit(subprocess.run(sys.argv[2:]).returncode)\n",
            encoding="utf-8")
        files = [{"path": path.relative_to(self.runtime).as_posix(), "sha256": sha(path)}
                 for path in self.runtime.rglob("*.py")]
        manifest = self.runtime / "runtime-manifest.json"
        manifest.write_text(json.dumps({"files": files}), encoding="utf-8")
        self.config = {"python": sys.executable, "runtime": str(self.runtime),
                       "runtime_manifest_sha256": sha(manifest),
                       "engine_sha256": sha(self.runtime / "harness/enforcement.py"),
                       "helper_sha256": sha(self.workflow / "everyday_workflow.py")}
        (self.workflow / "everyday-runtime.json").write_text(json.dumps(self.config), encoding="utf-8")
        self.helper = load("bound_workflow_fixture", self.workflow / "everyday_workflow.py")
        self.closeout = load("bound_closeout_fixture", self.workflow / "project_closeout.py")
        self.request = {
            "objective": "Write and independently check the original task artifact",
            "cwd": str(self.root),
            "action": [sys.executable, "-c", "from pathlib import Path; Path('artifact.txt').write_text('accepted fixture')"],
            "verify": [sys.executable, "-c", "from pathlib import Path; p=Path('artifact.txt'); raise SystemExit(0 if p.is_file() and p.read_text()=='accepted fixture' else 1)"],
            "outputs": ["artifact.txt"], "action_timeout_seconds": 10, "check_timeout_seconds": 10,
        }
        definition = {"title": "Original task", "body": "Keep criterion one: exact artifact bytes.",
                      "completion_contract": "local-only", "parents": ["prerequisite-1"]}
        self.binding = {
            "schema": "pi-workflow-binding/v1", "session_id": "session-1",
            "tool_call_id": "call-1", "tool_name": "workflow_step",
            "project_root": str(self.root), "project_id": self.identity["project_id"],
            "board_id": self.identity["board_id"], "task_id": "original-task", "card_id": "original-card",
            "task_definition": definition, "task_definition_sha256": self.helper.canonical_sha256(definition),
            "request_sha256": self.helper.canonical_sha256(self.request),
        }
        self.snapshot = {"task": {"id": "original-card", "tenant": self.identity["board_id"],
                                  **{key: definition[key] for key in ("title", "body", "completion_contract")}},
                         "parents": ["prerequisite-1"]}

    def run_work(self, *, bound=True):
        self.binding["request_sha256"] = self.helper.canonical_sha256(self.request)
        return self.helper.execute(self.request, self.runtime, self.config["runtime_manifest_sha256"],
                                   self.config["engine_sha256"], binding=self.binding if bound else None)

    def finish(self, outcome, **changes):
        receipt = Path(outcome["receipt"])
        request = {"task_id": "original-task", "card_id": "original-card",
                   "receipt_path": str(receipt), "receipt_sha256": sha(receipt),
                   "summary": "The supplied predicate verified the exact fixture artifact.",
                   "lessons": ["A verified operation remains bound to its original task definition."], **changes}
        return self.closeout.compile_closeout(self.root, request, task_snapshot=self.snapshot)

    def test_real_action_predicate_receipt_and_closeout_preserve_original_identity(self):
        outcome = self.run_work()
        self.assertEqual(outcome["status"], "supplied_predicate_passed")
        self.assertEqual(outcome["binding"], self.binding)
        self.assertEqual(outcome["binding_sha256"], self.helper.canonical_sha256(self.binding))
        receipt = json.loads(Path(outcome["receipt"]).read_bytes())
        self.assertEqual(len(receipt["attempts"]), 1)
        self.assertEqual(receipt["attempts"][0]["negative_control_exit_code"], 0)
        self.assertEqual(receipt["attempts"][0]["verifier_exit_code"], 0)
        result = self.finish(outcome)
        closeout = json.loads(Path(result["closeout_path"]).read_bytes())
        self.assertEqual(closeout["binding"], self.binding)
        self.assertEqual(closeout["receipt"]["run_id"], outcome["run_id"])
        self.assertEqual(result["authority"], "guidance_only")
        # Re-reading the same verified operation is idempotent and launches no work.
        self.assertEqual(self.finish(outcome)["closeout_sha256"], result["closeout_sha256"])
        self.assertEqual(len(list((self.root / ".enforcement/runs").iterdir())), 1)

    def lifecycle(self, **changes):
        return {"schema": "pi-workflow-lifecycle/v1", "baseline_sha256": "a" * 64,
                "native_run_id": 1, "phase": "implementation", "implementation_run_id": None,
                "criterion_revisions": {"exact-artifact": "b" * 64}, **changes}

    def test_pinned_loaders_ignore_timestamp_valid_stale_bytecode(self):
        caches = {}
        for source in (self.runtime / "harness/enforcement.py", self.workflow / "everyday_workflow.py"):
            original, stat = source.read_bytes(), source.stat()
            stale = b"raise RuntimeError('STALE_BYTECODE_EXECUTED')\n"
            self.assertLess(len(stale), len(original))
            try:
                source.write_bytes(stale + b" " * (len(original) - len(stale)))
                os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                cache = Path(py_compile.compile(str(source), doraise=True,
                                                invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP))
                caches[cache] = cache.read_bytes()
            finally:
                source.write_bytes(original)
                os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        # Source hashes still match, but an ordinary timestamp-based loader would
        # execute the retained cache. Both operation and closeout must use bytes.
        outcome = self.run_work()
        self.assertEqual(outcome["status"], "supplied_predicate_passed")
        self.assertTrue(self.finish(outcome)["ok"])
        self.assertTrue(all(cache.read_bytes() == raw for cache, raw in caches.items()))

    def test_lifecycle_run_and_criteria_are_pinned_in_real_supervisor_evidence(self):
        self.binding["lifecycle"] = self.lifecycle()
        self.request["acceptance_criteria"] = ["exact-artifact"]
        outcome = self.run_work()
        self.assertEqual(outcome["binding"]["lifecycle"], self.lifecycle())
        specification = Path(outcome["task_spec"])
        original = specification.read_bytes()
        contract = json.loads(original)
        contract["project_binding"]["lifecycle"]["native_run_id"] = 2
        specification.write_text(json.dumps(contract), encoding="utf-8")
        with self.assertRaisesRegex(Exception, "contract hash"):
            self.finish(outcome)
        specification.write_bytes(original)
        self.assertTrue(self.finish(outcome)["ok"])
        self.assertEqual(len(list((self.root / ".enforcement/runs").iterdir())), 1)

    def test_model_criterion_substitution_refuses_before_execution(self):
        self.binding["lifecycle"] = self.lifecycle()
        for criteria in ([], ["different-criterion"], ["exact-artifact", "exact-artifact"]):
            self.request["acceptance_criteria"] = criteria
            with self.subTest(criteria=criteria), self.assertRaisesRegex(ValueError, "criteria"):
                self.run_work()
        self.binding.pop("lifecycle")
        self.request["acceptance_criteria"] = ["exact-artifact"]
        with self.assertRaisesRegex(ValueError, "lifecycle binding"):
            self.run_work()
        with self.assertRaisesRegex(ValueError, "lifecycle binding"):
            self.run_work(bound=False)
        self.assertFalse((self.root / ".pi-workflow").exists())

    def test_malformed_review_or_run_identity_refuses_before_execution(self):
        self.request["acceptance_criteria"] = ["exact-artifact"]
        for changes in ({"native_run_id": True}, {"native_run_id": 0},
                        {"phase": "review"}, {"phase": "review", "implementation_run_id": 1},
                        {"implementation_run_id": 2}, {"phase": "approved"},
                        {"baseline_sha256": "forged"}, {"criterion_revisions": {"exact-artifact": "forged"}}):
            self.binding["lifecycle"] = self.lifecycle(**changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.run_work()
        self.assertFalse((self.root / ".pi-workflow").exists())

    def test_sibling_task_or_card_cannot_consume_original_receipt(self):
        outcome = self.run_work()
        for change in ({"task_id": "sibling-task"}, {"card_id": "sibling-card"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "another task/card"):
                self.finish(outcome, **change)
        self.assertFalse((self.root / ".icm/workspace/wiki/task-closeouts").exists())

    def test_changed_definition_or_prerequisites_refuse_without_replaying_work(self):
        outcome = self.run_work()
        original = copy.deepcopy(self.snapshot)
        for field in ("title", "body", "completion_contract", "parents"):
            self.snapshot = copy.deepcopy(original)
            if field == "parents":
                self.snapshot["parents"] = ["different-prerequisite"]
            else:
                self.snapshot["task"][field] = "Changed after execution"
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "definition changed"):
                self.finish(outcome)
        self.assertEqual((self.root / "artifact.txt").read_text(), "accepted fixture")
        self.assertEqual(len(list((self.root / ".enforcement/runs").iterdir())), 1)

    def test_live_supervisor_evidence_is_rederived_before_closeout(self):
        outcome = self.run_work()
        receipt_path = Path(outcome["receipt"])
        receipt = json.loads(receipt_path.read_bytes())
        paths = [receipt_path.parent / "task.json", receipt_path.parent / "plan.json",
                 self.root / receipt["attempts"][0]["process_trace"], self.root / receipt["event_log"],
                 self.root / "artifact.txt"]
        for path in paths:
            raw = path.read_bytes()
            path.write_bytes(raw + b" ")
            try:
                with self.subTest(path=path.name), self.assertRaises(Exception):
                    self.finish(outcome)
                self.assertFalse((self.root / ".icm/workspace/wiki/task-closeouts").exists())
            finally:
                path.write_bytes(raw)
        self.assertTrue(self.finish(outcome)["ok"])

    def test_forged_receipt_flags_cannot_replace_supervisor_evidence(self):
        outcome = self.run_work()
        path = Path(outcome["receipt"])
        receipt = json.loads(path.read_bytes())
        receipt["contract_sha256"] = "0" * 64
        path.write_text(json.dumps(receipt), encoding="utf-8")
        with self.assertRaisesRegex(Exception, "contract hash"):
            self.finish(outcome)

    def test_sources_cannot_change_between_receipt_verification_and_closeout_consumption(self):
        outcome = self.run_work()
        receipt_path = Path(outcome["receipt"])
        for path in (receipt_path, receipt_path.parent / "task.json", receipt_path.parent / "plan.json"):
            original = path.read_bytes()
            helper, engine = self.closeout._checked_workflow()
            verify = engine.verify_receipt

            def change_after_verification(*args, **kwargs):
                result = verify(*args, **kwargs)
                path.write_bytes(original + b" ")
                return result

            engine.verify_receipt = change_after_verification
            try:
                with self.subTest(path=path.name), mock.patch.object(self.closeout, "_checked_workflow", return_value=(helper, engine)):
                    with self.assertRaisesRegex(ValueError, "changed during closeout"):
                        self.finish(outcome)
                self.assertFalse((self.root / ".icm/workspace/wiki/task-closeouts").exists())
            finally:
                path.write_bytes(original)

    def test_unbound_historical_receipt_remains_readable_but_cannot_gain_card_identity(self):
        outcome = self.run_work(bound=False)
        self.assertEqual(outcome["status"], "supplied_predicate_passed")
        self.assertNotIn("binding", outcome)
        with self.assertRaisesRegex(ValueError, "binding must be an object"):
            self.finish(outcome)
        self.assertTrue(Path(outcome["receipt"]).is_file())

    def test_request_drift_and_cross_project_target_refuse_before_effects(self):
        wrong = copy.deepcopy(self.binding)
        wrong["request_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "request hash differs"):
            self.helper.prepare(self.request, self.runtime, binding=wrong)
        other = self.base / "other-project"
        other.mkdir()
        wrong = copy.deepcopy(self.binding)
        wrong["project_root"] = str(other)
        with self.assertRaisesRegex(ValueError, "outside the bound project"):
            self.helper.prepare(self.request, self.runtime, binding=wrong)
        self.assertFalse((self.root / ".pi-workflow").exists())
        self.assertFalse((self.root / "artifact.txt").exists())

    def test_unconditional_verifier_cannot_accept_a_bound_operation(self):
        self.request["verify"] = [sys.executable, "-c", "raise SystemExit(0)"]
        outcome = self.run_work()
        self.assertEqual(outcome["status"], "failed")
        self.assertEqual(outcome["binding"], self.binding)
        self.assertNotIn("receipt", outcome)

    def test_unsupported_bound_request_fields_refuse_before_creating_records(self):
        self.request["10"] = {"2": 0.0000001}
        self.binding["request_sha256"] = self.helper.canonical_sha256(self.request)
        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            self.helper.prepare(self.request, self.runtime, binding=self.binding)
        self.assertFalse((self.root / ".pi-workflow").exists())

    def test_runtime_helper_drift_refuses_closeout(self):
        outcome = self.run_work()
        helper = self.workflow / "everyday_workflow.py"
        helper.write_bytes(helper.read_bytes() + b"\n# Changed after execution\n")
        with self.assertRaisesRegex(ValueError, "helper source differs"):
            self.finish(outcome)

    def prepared_plan_spelling(self, *, duplicate=False):
        root, specification = self.helper.prepare(self.request, self.runtime, binding=self.binding)
        contract = json.loads(specification.read_bytes())
        files = contract["worker"]["files"]
        plan = next(name for name in files if name.endswith("plan.json"))
        alias = "./" + plan
        if duplicate:
            files.append(alias)
        else:
            files[files.index(plan)] = alias
        specification.write_text(json.dumps(contract), encoding="utf-8")
        _, engine = self.helper.runtime_engine(self.runtime, self.config["runtime_manifest_sha256"],
                                              self.config["engine_sha256"])
        receipt = engine.run_task(root, specification)
        self.assertEqual(receipt["status"], "accepted")
        return {"receipt": str(specification.parent / "receipt.json")}

    def test_closeout_retains_verified_control_path_spelling(self):
        # The normal generated plan uses native separators on Windows. This
        # additional spelling exercises the same resolved-file comparison on
        # every platform without changing the receipt/core representation.
        outcome = self.prepared_plan_spelling()
        receipt_path = Path(outcome["receipt"])
        original = receipt_path.read_bytes()
        self.assertTrue(self.finish(outcome)["ok"])
        self.assertEqual(receipt_path.read_bytes(), original)

    def test_duplicate_control_aliases_refuse_closeout(self):
        outcome = self.prepared_plan_spelling(duplicate=True)
        with self.assertRaisesRegex(ValueError, "ambiguous workflow controls"):
            self.finish(outcome)

    def test_native_host_boundary_preserves_binding_and_refuses_before_spawn(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node is required for the complete host extension fixture")
        version = subprocess.check_output([node, "--version"], text=True).strip().lstrip("v")
        if tuple(map(int, version.split(".")[:2])) < (22, 13):
            self.skipTest("Node22.13+ is required for TypeScript stripping")
        result = subprocess.run([node, "--experimental-vm-modules",
                                 str(ROOT / "tests/test_pi_workflow_host_binding.mjs"), str(self.root)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)["passed"])


if __name__ == "__main__":
    unittest.main()
