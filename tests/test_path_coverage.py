import copy
import hashlib
import json
import os
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

import test_ssot_control as baseline
from ssot.control import SSOTError, _capture_path_report, accept_project, prepare_work, project_status, verify_stage
from ssot.path_coverage import PathCoverageError, check_junit as _check_junit, validate_contract


IDENTITY = {"SSOT_RUN_ID": "test-run", "SSOT_MANIFEST_SHA256": "a" * 64, "SSOT_COVERAGE_PROFILE": "M2-test-fixture"}


def check_junit(value, data):
    return _check_junit(value, data, IDENTITY)


def contract():
    return {
        "schema_version": 1,
        "profile": "M2-test-fixture",
        "paths": [{
            "id": "result-reopen",
            "requirements": ["REQ-001"],
            "expected": "The independently reopened result has the required content.",
            "tests": [{"classname": "ResultPaths", "name": "test_reopen"}],
        }],
    }


def junit(*states):
    suite = ET.Element("testsuite")
    properties = ET.SubElement(suite, "properties")
    for key, value in IDENTITY.items():
        ET.SubElement(properties, "property", name=key, value=value)
    for name, state in states:
        case = ET.SubElement(suite, "testcase", classname="ResultPaths", name=name)
        if state != "passed":
            ET.SubElement(case, state)
    return ET.tostring(suite, encoding="utf-8")


class PathCoverageContractTests(unittest.TestCase):
    def test_declared_paths_accept_several_required_checks(self):
        value = contract()
        value["paths"][0]["tests"].append({"classname": "ResultPaths", "name": "test_persistence"})
        validate_contract(value, ["REQ-001"])
        result = check_junit(value, junit(("test_reopen", "passed"), ("test_persistence", "passed")))
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["passed_paths"], 1)

    def test_unrelated_tests_do_not_count_as_required_paths(self):
        result = check_junit(contract(), junit(("test_reopen", "passed"), ("other_scope", "skipped")))
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["required_paths"], 1)
        self.assertEqual(result["unmapped_tests"][0]["statuses"], ["skipped"])

    def test_missing_skipped_failed_error_and_flaky_cases_never_pass(self):
        cases = [
            (junit(), "missing"),
            (junit(("test_reopen", "skipped")), "skipped"),
            (junit(("test_reopen", "failure")), "failed"),
            (junit(("test_reopen", "error")), "error"),
            (junit(("test_reopen", "flakyFailure")), "unknown"),
        ]
        for data, state in cases:
            with self.subTest(state=state):
                result = check_junit(contract(), data)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["paths"][0]["tests"][0]["status"], state)

    def test_duplicate_test_identity_cannot_hide_a_failed_attempt(self):
        result = check_junit(contract(), junit(("test_reopen", "failure"), ("test_reopen", "passed")))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["paths"][0]["tests"][0]["status"], "duplicate")

    def test_status_and_result_attributes_cannot_claim_unrun_cases_as_passes(self):
        for attribute, value in [("status", "disabled"), ("result", "suppressed")]:
            with self.subTest(attribute=attribute):
                suite = ET.fromstring(junit(("test_reopen", "passed")))
                suite.find("testcase").set(attribute, value)
                data = ET.tostring(suite)
                self.assertEqual(check_junit(contract(), data)["status"], "failed")

    def test_malformed_and_entity_documents_are_rejected(self):
        for data in [b"", b"<wrong/>", b"<testsuite>", b'<!DOCTYPE x [<!ENTITY a "x">]><testsuite/>', '<!DOCTYPE x [<!ENTITY a "x">]><testsuite/>'.encode("utf-16")]:
            with self.subTest(data=data):
                with self.assertRaises(PathCoverageError):
                    check_junit(contract(), data)

    def test_required_paths_cannot_be_hidden_in_unknown_xml_containers(self):
        suite = ET.fromstring(junit())
        wrapper = ET.SubElement(suite, "wrapper")
        ET.SubElement(wrapper, "testcase", classname="ResultPaths", name="test_reopen")
        data = ET.tostring(suite)
        with self.assertRaisesRegex(PathCoverageError, "unexpected"):
            check_junit(contract(), data)

    def test_missing_test_binding_and_unknown_requirement_refuse(self):
        value = contract()
        value["paths"][0]["tests"] = []
        with self.assertRaisesRegex(PathCoverageError, "non-empty"):
            validate_contract(value, ["REQ-001"])
        value = contract()
        value["paths"][0]["requirements"] = ["OTHER"]
        with self.assertRaisesRegex(PathCoverageError, "stage requirements"):
            validate_contract(value, ["REQ-001"])

    def test_duplicate_paths_and_omitted_stage_requirements_refuse(self):
        value = contract()
        value["paths"].append(copy.deepcopy(value["paths"][0]))
        with self.assertRaisesRegex(PathCoverageError, "duplicate path"):
            validate_contract(value, ["REQ-001"])
        with self.assertRaisesRegex(PathCoverageError, "omits.*REQ-002"):
            validate_contract(contract(), ["REQ-001", "REQ-002"])

    def test_replayed_wrong_run_or_profile_report_refuses(self):
        for key in IDENTITY:
            with self.subTest(key=key):
                suite = ET.fromstring(junit(("test_reopen", "passed")))
                suite.find(f"./properties/property[@name='{key}']").set("value", "old-value")
                with self.assertRaisesRegex(PathCoverageError, "identity"):
                    check_junit(contract(), ET.tostring(suite))

    def test_summary_cannot_hide_additional_failures(self):
        suite = ET.fromstring(junit(("test_reopen", "passed")))
        suite.set("failures", "1")
        with self.assertRaisesRegex(PathCoverageError, "count is inconsistent"):
            check_junit(contract(), ET.tostring(suite))
        suite.set("failures", "0")
        suite.set("tests", "9" * 5000)
        with self.assertRaisesRegex(PathCoverageError, "count is inconsistent"):
            check_junit(contract(), ET.tostring(suite))

    def test_other_failed_tests_or_failed_suite_cannot_hide_behind_required_pass(self):
        self.assertEqual(check_junit(contract(), junit(("test_reopen", "passed"), ("other_scope", "failure")))["status"], "failed")
        suite = ET.fromstring(junit(("test_reopen", "passed")))
        suite.set("status", "failed")
        with self.assertRaisesRegex(PathCoverageError, "suite status"):
            check_junit(contract(), ET.tostring(suite))

    def test_excessive_xml_depth_fails_with_a_bounded_report_error(self):
        data = b"<testsuite>" * 1100 + b"</testsuite>" * 1100
        with self.assertRaisesRegex(PathCoverageError, "nesting"):
            check_junit(contract(), data)

    def test_many_sibling_suites_preserve_scope_and_aggregate_counts(self):
        document = ET.fromstring(junit(("test_reopen", "passed")))
        document.tag = "testsuites"
        for index in range(2000):
            suite = ET.SubElement(document, "testsuite", tests="1", failures="0")
            ET.SubElement(suite, "testcase", classname="OtherPaths", name=str(index))
        document.set("tests", "2001")
        result = check_junit(contract(), ET.tostring(document))
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["passed_paths"], 1)
        self.assertEqual(len(result["unmapped_tests"]), 2000)


VERIFIER = '''import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

def valid(text):
    return text == "ok: final\\n"

destination = Path(os.environ["SSOT_PATH_REPORT"])
if "--negative-control" in sys.argv:
    # A tempting passing report from the negative invocation must never be
    # reused as the independent positive result.
    negative = ET.Element("testsuite")
    properties = ET.SubElement(negative, "properties")
    for key in ("SSOT_RUN_ID", "SSOT_MANIFEST_SHA256", "SSOT_COVERAGE_PROFILE"):
        ET.SubElement(properties, "property", name=key, value=os.environ[key])
    ET.SubElement(negative, "testcase", classname="ResultPaths", name="test_reopen")
    passing = ET.tostring(negative, encoding="utf-8")
    destination.write_bytes(passing)
    destination.with_name("positive.xml").write_bytes(passing)
    raise SystemExit(0 if not valid("invalid") else 1)
if MODE == "no-report":
    raise SystemExit(0)
suite = ET.Element("testsuite")
properties = ET.SubElement(suite, "properties")
for key in ("SSOT_RUN_ID", "SSOT_MANIFEST_SHA256", "SSOT_COVERAGE_PROFILE"):
    value = os.environ[key]
    if (MODE == "stale-run" and key == "SSOT_RUN_ID") or (MODE == "wrong-profile" and key == "SSOT_COVERAGE_PROFILE"):
        value = "prior-evidence"
    ET.SubElement(properties, "property", name=key, value=value)
case = ET.SubElement(suite, "testcase", classname="ResultPaths", name="test_reopen")
if MODE == "skip":
    ET.SubElement(case, "skipped")
elif not valid(Path("artifacts/result.txt").read_text(encoding="utf-8")):
    ET.SubElement(case, "failure", message="reopened output differs from expected")
destination.write_bytes(ET.tostring(suite, encoding="utf-8"))
# Deliberately return success even when the report records a failure. The host
# must independently inspect the required path result.
raise SystemExit(0)
'''


class PathCoverageIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = baseline.StarterSSOTTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.root = self.fixture.root
        self.fixture.project["stages"][0]["path_coverage"] = contract()
        self._verifier("normal")
        self.fixture._write_project()

    def _verifier(self, mode):
        (self.root / "verify.py").write_text("MODE = " + repr(mode) + "\n" + VERIFIER, encoding="utf-8")

    def test_normal_workflow_captures_independent_report_and_accepts(self):
        work = self.fixture._produce()
        receipt = verify_stage(self.root, work["run_id"])
        self.assertEqual(receipt["status"], "verified")
        coverage = receipt["path_coverage"]
        self.assertEqual(coverage["status"], "passed")
        retained = self.root / coverage["report"]["path"]
        data = retained.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), coverage["report"]["sha256"])
        properties = {node.get("name"): node.get("value") for node in ET.fromstring(data).findall("./properties/property")}
        self.assertEqual(properties["SSOT_RUN_ID"], work["run_id"])
        self.assertEqual(properties["SSOT_MANIFEST_SHA256"], work["manifest_sha256"])
        self.assertEqual(properties["SSOT_COVERAGE_PROFILE"], "M2-test-fixture")
        accept_project(self.root, "independent-acceptor")
        self.assertTrue(project_status(self.root)["accepted"])

    def test_forged_producer_pass_does_not_override_actual_verifier_failure(self):
        (self.root / "artifacts" / "producer-report.xml").write_bytes(junit(("test_reopen", "passed")))
        work = self.fixture._produce("bad actual result\n")
        # Even adding the current run ID to a producer claim cannot supply the
        # private fresh report generated by the independent verifier.
        (self.root / "artifacts" / "producer-claim.json").write_text(json.dumps({"run_id": work["run_id"], "status": "passed"}))
        receipt = verify_stage(self.root, work["run_id"])
        self.assertEqual(receipt["verifier_exit_code"], 0)
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["path_coverage"]["paths"][0]["tests"][0]["status"], "failed")
        with self.assertRaisesRegex(SSOTError, "all stages"):
            accept_project(self.root, "independent-acceptor")

    def test_absent_positive_report_does_not_reuse_negative_control_report(self):
        self._verifier("no-report")
        work = self.fixture._produce()
        receipt = verify_stage(self.root, work["run_id"])
        self.assertEqual(receipt["status"], "failed")
        self.assertIn("error", receipt["path_coverage"])

    def test_required_skipped_test_blocks_zero_exit_verifier(self):
        self._verifier("skip")
        work = self.fixture._produce()
        receipt = verify_stage(self.root, work["run_id"])
        self.assertEqual(receipt["verifier_exit_code"], 0)
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["path_coverage"]["paths"][0]["tests"][0]["status"], "skipped")

    def test_stale_run_xml_from_fresh_verifier_is_rejected(self):
        self._verifier("stale-run")
        work = self.fixture._produce()
        receipt = verify_stage(self.root, work["run_id"])
        self.assertEqual(receipt["status"], "failed")
        self.assertIn("identity", receipt["path_coverage"]["error"])

    def test_wrong_profile_xml_from_fresh_verifier_is_rejected(self):
        self._verifier("wrong-profile")
        work = self.fixture._produce()
        receipt = verify_stage(self.root, work["run_id"])
        self.assertEqual(receipt["status"], "failed")
        self.assertIn("identity", receipt["path_coverage"]["error"])

    def test_retained_report_drift_invalidates_previous_acceptance(self):
        work = self.fixture._produce()
        receipt = verify_stage(self.root, work["run_id"])
        accept_project(self.root, "independent-acceptor")
        retained = self.root / receipt["path_coverage"]["report"]["path"]
        retained.write_bytes(junit(("test_reopen", "skipped")))
        self.assertFalse(project_status(self.root)["accepted"])

    def test_wrong_profile_changes_manifest_and_invalidates_work(self):
        work = self.fixture._produce()
        self.fixture.project["stages"][0]["path_coverage"]["profile"] = "M3-comparative-fixture"
        self.fixture._write_project()
        with self.assertRaisesRegex(SSOTError, "manifest changed"):
            verify_stage(self.root, work["run_id"])

    def test_unbound_native_path_refuses_before_work_is_issued(self):
        self.fixture.project["stages"][0]["path_coverage"]["paths"][0]["tests"] = []
        self.fixture._write_project()
        with self.assertRaisesRegex(SSOTError, "tests must be a non-empty"):
            prepare_work(self.root, "build", "worker-a", self.fixture.runtime)

    def test_report_replaced_between_path_check_and_open_refuses(self):
        work = self.fixture._produce()
        report = self.root / "positive.xml"
        replacement = self.root / "existing-report.xml"
        report.write_bytes(junit(("test_reopen", "passed")))
        replacement.write_bytes(report.read_bytes())
        original_open = os.open

        def swap_then_open(path, flags, *args, **kwargs):
            if path == report:
                os.replace(replacement, report)
            return original_open(path, flags, *args, **kwargs)

        with mock.patch("ssot.control.os.open", side_effect=swap_then_open):
            result = _capture_path_report(self.root, self.fixture.project["stages"][0], work, report)
        self.assertEqual(result["status"], "failed")
        self.assertIn("identity changed", result["error"])


if __name__ == "__main__":
    unittest.main()
