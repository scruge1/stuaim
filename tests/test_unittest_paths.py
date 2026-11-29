import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

from ssot.path_coverage import check_junit
from ssot import unittest_paths as adapter


SOURCE = Path(__file__).resolve().parents[1]
FIXTURE = '''import pathlib
import unittest

class Cases(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(6 * 7, 42)
    def test_failure(self):
        self.fail("fixture assertion failed")
    def test_skip(self):
        self.skipTest("fixture dependency unavailable")
    @unittest.expectedFailure
    def test_expected_failure(self):
        self.fail("known broken path")
    @unittest.expectedFailure
    def test_unexpected_success(self):
        self.assertTrue(True)
    def test_subtest_failure(self):
        for value in (0, 1):
            with self.subTest(value=value):
                self.assertEqual(value, 0)
    def test_subtest_skip(self):
        with self.subTest(value=0):
            self.skipTest("required subcase unavailable")
    def test_marker(self):
        pathlib.Path("test-executed").write_text("executed")

class ClassSetupError(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise RuntimeError("class setup failed")
    def test_unreached(self):
        self.fail("must not run")
'''


class UnittestPathAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = self.base / 'source'
        (self.root / 'tests').mkdir(parents=True)
        (self.root / 'tests' / 'fixture_cases.py').write_text(FIXTURE, encoding='utf-8')
        self.profile = 'component-fixture-only'
        self.run = '01234567-89ab-cdef-0123-456789abcdef'

    def prepare(self, names, classname='fixture_cases.Cases'):
        self.contract = {'schema_version': 1, 'profile': self.profile, 'paths': [
            {'id': name, 'requirements': ['component-fixture'], 'expected': 'The selected fixture assertion passes.',
             'tests': [{'classname': classname, 'name': name}]} for name in names
        ]}
        manifest = {'stages': [{'id': 'component', 'requirements': ['component-fixture'], 'path_coverage': self.contract}]}
        raw = (json.dumps(manifest, indent=2) + '\n').encode()
        (self.root / 'ssot-project.json').write_bytes(raw)
        self.identity = {'SSOT_RUN_ID': self.run, 'SSOT_MANIFEST_SHA256': hashlib.sha256(raw).hexdigest(),
                         'SSOT_COVERAGE_PROFILE': self.profile}
        self.report = self.base / ('report-' + names[0] + '.xml')
        self.environment = {**os.environ, **self.identity, 'SSOT_PATH_REPORT': str(self.report),
                            'PYTHONPATH': str(SOURCE), 'PYTHONDONTWRITEBYTECODE': '1'}

    def invoke(self, *args, environment=None):
        return subprocess.run([sys.executable, '-B', '-m', 'ssot.unittest_paths', '--stage', 'component',
                               '--test-dir', 'tests', *args], cwd=self.root, env=environment or self.environment,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8', timeout=20)

    def test_selected_test_identity_and_host_binding_pass_existing_gate(self):
        self.prepare(['test_pass'])
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = self.report.read_bytes()
        checked = check_junit(self.contract, data, self.identity)
        self.assertEqual(checked['status'], 'passed')
        case = ET.fromstring(data).find('testcase')
        self.assertEqual((case.get('classname'), case.get('name')), ('fixture_cases.Cases', 'test_pass'))
        self.assertFalse((self.root / 'test-executed').exists())

    def test_failures_skips_xfail_and_subtest_outcomes_do_not_pass(self):
        expected = {'test_failure': 'failed', 'test_skip': 'skipped', 'test_expected_failure': 'skipped',
                    'test_unexpected_success': 'failed', 'test_subtest_failure': 'failed', 'test_subtest_skip': 'skipped'}
        for name, status in expected.items():
            with self.subTest(name=name):
                self.prepare([name])
                result = self.invoke()
                self.assertEqual(result.returncode, 1, result.stderr)
                checked = check_junit(self.contract, self.report.read_bytes(), self.identity)
                self.assertEqual(checked['status'], 'failed')
                self.assertEqual(checked['paths'][0]['tests'][0]['status'], status)

    def test_class_setup_error_leaves_required_case_missing_and_reports_error(self):
        self.prepare(['test_unreached'], 'fixture_cases.ClassSetupError')
        result = self.invoke()
        self.assertEqual(result.returncode, 1, result.stderr)
        checked = check_junit(self.contract, self.report.read_bytes(), self.identity)
        self.assertEqual(checked['paths'][0]['tests'][0]['status'], 'missing')
        self.assertTrue(any('error' in extra['statuses'] for extra in checked['unmapped_tests']))

    def test_missing_selector_refuses_before_any_selected_case_runs(self):
        self.prepare(['test_marker', 'test_absent'])
        result = self.invoke()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.report.exists())
        self.assertFalse((self.root / 'test-executed').exists())

    def test_negative_control_runs_real_failing_and_skipped_cases_without_report(self):
        self.prepare(['test_marker'])
        result = self.invoke('--negative-control')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.report.exists())
        self.assertFalse((self.root / 'test-executed').exists())
        with mock.patch.object(adapter, 'run_suite', wraps=adapter.run_suite) as run:
            self.assertTrue(adapter.negative_control(self.identity))
        self.assertEqual(run.call_count, 1)
        keys = [('ssot.unittest_paths._NegativeProbe', name) for name in
                ('test_known_pass', 'test_known_failure', 'test_known_skip')]
        executed, data = adapter.run_suite(adapter.load_selected(keys), self.identity, stream=io.StringIO())
        self.assertEqual(executed.testsRun, 3)
        self.assertEqual(len(executed.failures), 1)
        self.assertEqual(len(executed.skipped), 1)
        self.assertIsNotNone(ET.fromstring(data).find('./testcase/failure'))
        self.assertIsNotNone(ET.fromstring(data).find('./testcase/skipped'))

    def test_same_test_shared_by_two_paths_executes_once_and_covers_both(self):
        self.prepare(['test_pass'])
        second = dict(self.contract['paths'][0], id='same-test-second-requirement')
        self.contract['paths'].append(second)
        manifest = {'stages': [{'id': 'component', 'requirements': ['component-fixture'], 'path_coverage': self.contract}]}
        raw = json.dumps(manifest).encode()
        (self.root / 'ssot-project.json').write_bytes(raw)
        self.identity['SSOT_MANIFEST_SHA256'] = hashlib.sha256(raw).hexdigest()
        self.environment.update(self.identity)
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = self.report.read_bytes()
        self.assertEqual(len(ET.fromstring(data).findall('testcase')), 1)
        self.assertEqual(check_junit(self.contract, data, self.identity)['passed_paths'], 2)

    def test_stale_manifest_and_wrong_profile_refuse_without_test_effects(self):
        self.prepare(['test_marker'])
        for key, value in [('SSOT_MANIFEST_SHA256', 'f' * 64), ('SSOT_COVERAGE_PROFILE', 'native-unqualified')]:
            with self.subTest(key=key):
                result = self.invoke(environment={**self.environment, key: value})
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(self.report.exists())
                self.assertFalse((self.root / 'test-executed').exists())

    def test_existing_report_is_never_overwritten_or_replayed(self):
        self.prepare(['test_marker'])
        self.report.write_bytes(b'prior immutable result')
        result = self.invoke()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.report.read_bytes(), b'prior immutable result')
        self.assertFalse((self.root / 'test-executed').exists())


if __name__ == '__main__':
    unittest.main()
