"""Run an existing stage's selected unittest cases and emit host-bound JUnit.

Uses Python's existing unittest loader, runner and assertions. The stage's
path_coverage object selects checks; this adapter is not a requirement registry.
Only the positive invocation writes SSOT_PATH_REPORT. No product or release
acceptance follows from this component report alone.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import time
import unittest
import xml.etree.ElementTree as ET
from typing import Any, Dict, Iterable, List, Tuple

from ssot.path_coverage import MAX_REPORT_BYTES, PathCoverageError, check_junit, validate_contract


class AdapterError(ValueError):
    """The selected run cannot produce a trustworthy report."""


def _xml_text(value: str) -> str:
    return ''.join(char if char in '\t\n\r' or '\x20' <= char <= '\ud7ff'
                   or '\ue000' <= char <= '\ufffd' or '\U00010000' <= char <= '\U0010ffff'
                   else '\ufffd' for char in value)


class JUnitResult(unittest.TextTestResult):
    """Record unittest outcomes once per selected parent case, including subtests."""

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.records: Dict[str, Dict[str, Any]] = {}

    def _record(self, test: unittest.TestCase) -> Dict[str, Any]:
        parent = getattr(test, 'test_case', test)
        identifier = parent.id()
        if identifier not in self.records:
            classname, separator, name = identifier.rpartition('.')
            self.records[identifier] = {
                'classname': classname if separator else 'unittest.fixtures',
                'name': name if separator else identifier,
                'started': None, 'seconds': 0.0, 'passed': False, 'events': [],
            }
        return self.records[identifier]

    def _event(self, test: unittest.TestCase, kind: str, detail: str) -> None:
        self._record(test)['events'].append((kind, _xml_text(detail)))

    def startTest(self, test: unittest.TestCase) -> None:
        self._record(test)['started'] = time.monotonic()
        super().startTest(test)

    def stopTest(self, test: unittest.TestCase) -> None:
        record = self._record(test)
        if record['started'] is not None:
            record['seconds'] = time.monotonic() - record['started']
        super().stopTest(test)

    def addSuccess(self, test: unittest.TestCase) -> None:
        self._record(test)['passed'] = True
        super().addSuccess(test)

    def addFailure(self, test: unittest.TestCase, err: Any) -> None:
        self._event(test, 'failure', self._exc_info_to_string(err, test))
        super().addFailure(test, err)

    def addError(self, test: unittest.TestCase, err: Any) -> None:
        self._event(test, 'error', self._exc_info_to_string(err, test))
        super().addError(test, err)

    def addSkip(self, test: unittest.TestCase, reason: str) -> None:
        self._event(test, 'skipped', reason)
        super().addSkip(test, reason)

    def addExpectedFailure(self, test: unittest.TestCase, err: Any) -> None:
        self._event(test, 'skipped', 'Expected failure is not a passing required path.\n' + self._exc_info_to_string(err, test))
        super().addExpectedFailure(test, err)

    def addUnexpectedSuccess(self, test: unittest.TestCase) -> None:
        self._event(test, 'failure', 'Unexpected success in an expected-failure test.')
        super().addUnexpectedSuccess(test)

    def addSubTest(self, test: unittest.TestCase, subtest: unittest.TestCase, err: Any) -> None:
        if err is not None:
            kind = 'failure' if issubclass(err[0], test.failureException) else 'error'
            self._event(test, kind, self._exc_info_to_string(err, subtest))
        super().addSubTest(test, subtest, err)

    def junit(self, identity: Dict[str, str]) -> bytes:
        suite = ET.Element('testsuite', name='ssot-selected-unittest')
        properties = ET.SubElement(suite, 'properties')
        for name, value in sorted(identity.items()):
            ET.SubElement(properties, 'property', name=name, value=value)
        counts = dict(tests=0, failures=0, errors=0, skipped=0)
        for record in self.records.values():
            events = list(record['events'])
            if not events and not record['passed']:
                events = [('error', 'Test began without a recorded terminal outcome.')]
            case = ET.SubElement(suite, 'testcase', classname=_xml_text(record['classname']),
                                 name=_xml_text(record['name']), time=f"{record['seconds']:.6f}")
            for kind, detail in events:
                ET.SubElement(case, kind).text = detail
            kinds = {kind for kind, _ in events}
            counts['tests'] += 1
            if 'error' in kinds:
                counts['errors'] += 1
            elif 'failure' in kinds:
                counts['failures'] += 1
            elif 'skipped' in kinds:
                counts['skipped'] += 1
        for name, value in counts.items():
            suite.set(name, str(value))
        return ET.tostring(suite, encoding='utf-8', xml_declaration=True)


def _keys(contract: Dict[str, Any]) -> List[Tuple[str, str]]:
    return sorted({(case['classname'], case['name']) for path in contract['paths'] for case in path['tests']})


def _flatten(suite: unittest.TestSuite) -> Iterable[unittest.TestCase]:
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _flatten(item)
        else:
            yield item


def load_selected(keys: Iterable[Tuple[str, str]]) -> unittest.TestSuite:
    """Refuse missing names and selectors that expand into another test scope."""
    selected = []
    for classname, name in keys:
        identifier = classname + '.' + name
        if not all(part.isidentifier() for part in identifier.split('.')):
            raise AdapterError(f'unittest selector must be a dotted Python test identifier: {identifier}')
        loader = unittest.TestLoader()
        cases = list(_flatten(loader.loadTestsFromName(identifier)))
        if loader.errors or len(cases) != 1 or cases[0].id() != identifier:
            raise AdapterError(f'selector does not identify exactly one existing unittest case: {identifier}')
        selected.extend(cases)
    if not selected:
        raise AdapterError('selected unittest suite is empty')
    return unittest.TestSuite(selected)


def run_suite(suite: unittest.TestSuite, identity: Dict[str, str], stream: Any = None) -> Tuple[JUnitResult, bytes]:
    result = unittest.TextTestRunner(stream=stream or sys.stderr, verbosity=2, resultclass=JUnitResult).run(suite)
    data = result.junit(identity)
    if len(data) > MAX_REPORT_BYTES:
        raise AdapterError('selected unittest report exceeds the existing 32 MiB limit')
    return result, data


class _NegativeProbe(unittest.TestCase):
    def test_known_pass(self):
        self.assertEqual(2 + 2, 4)

    def test_known_failure(self):
        self.fail('Deliberate same-loader/report-path negative control.')

    def test_known_skip(self):
        self.skipTest('Deliberate required-path skip negative control.')


def negative_control(identity: Dict[str, str]) -> bool:
    classname = 'ssot.unittest_paths._NegativeProbe'
    keys = [(classname, name) for name in ('test_known_pass', 'test_known_failure', 'test_known_skip')]
    result, data = run_suite(load_selected(keys), identity, stream=io.StringIO())
    contract = {'schema_version': 1, 'profile': identity['SSOT_COVERAGE_PROFILE'], 'paths': [
        {'id': name, 'requirements': ['adapter-negative-control'], 'expected': 'Known unittest outcome.',
         'tests': [{'classname': classname, 'name': name}]} for _, name in keys
    ]}
    checked = check_junit(contract, data, identity)
    states = {row['id']: row['tests'][0]['status'] for row in checked['paths']}
    return (result.testsRun == 3 and len(result.failures) == 1 and len(result.skipped) == 1
            and checked['status'] == 'failed'
            and states == {'test_known_pass': 'passed', 'test_known_failure': 'failed', 'test_known_skip': 'skipped'})


def _context(root: Path, stage_id: str, environment: Dict[str, str]) -> Tuple[Dict[str, Any], Dict[str, str], Path]:
    names = ('SSOT_RUN_ID', 'SSOT_MANIFEST_SHA256', 'SSOT_COVERAGE_PROFILE')
    identity = {name: environment.get(name, '') for name in names}
    if (not re.fullmatch(r'[0-9a-fA-F-]+', identity['SSOT_RUN_ID'])
            or not re.fullmatch(r'[0-9a-f]{64}', identity['SSOT_MANIFEST_SHA256'])
            or not identity['SSOT_COVERAGE_PROFILE'].strip()):
        raise AdapterError('host-supplied run, manifest and profile identity is required')
    destination = Path(environment.get('SSOT_PATH_REPORT', ''))
    if not destination.is_absolute():
        raise AdapterError('host-supplied SSOT_PATH_REPORT must be an absolute file path')
    raw = (root / 'ssot-project.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != identity['SSOT_MANIFEST_SHA256']:
        raise AdapterError('stage manifest differs from the current host work order')
    project = json.loads(raw)
    if not isinstance(project, dict) or not isinstance(project.get('stages'), list) or not all(isinstance(stage, dict) for stage in project['stages']):
        raise AdapterError('stage manifest must contain a list of stage objects')
    stages = [stage for stage in project['stages'] if stage.get('id') == stage_id]
    if len(stages) != 1:
        raise AdapterError('selected stage is missing or ambiguous')
    stage = stages[0]
    contract = stage['path_coverage']
    validate_contract(contract, stage['requirements'])
    if contract['profile'] != identity['SSOT_COVERAGE_PROFILE']:
        raise AdapterError('selected component profile differs from the current host work order')
    return contract, identity, destination


def main(argv: Any = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', required=True)
    parser.add_argument('--test-dir', default='tests')
    parser.add_argument('--negative-control', action='store_true')
    args = parser.parse_args(argv)
    root = Path.cwd().resolve()
    try:
        contract, identity, destination = _context(root, args.stage, os.environ)
        if args.negative_control:
            if not negative_control(identity):
                raise AdapterError('same-loader/report-path negative control failed')
            return 0
        if os.path.lexists(destination):
            raise AdapterError('refusing an existing report destination before running tests')
        directory = root / args.test_dir
        resolved = directory.resolve(strict=True)
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise AdapterError('test directory must remain within the staged source root') from exc
        if not resolved.is_dir() or directory.is_symlink():
            raise AdapterError('test directory must be a regular source directory')
        sys.path.insert(0, str(resolved))
        suite = load_selected(_keys(contract))
        result, data = run_suite(suite, identity)
        checked = check_junit(contract, data, identity)
        if hashlib.sha256((root / 'ssot-project.json').read_bytes()).hexdigest() != identity['SSOT_MANIFEST_SHA256']:
            raise AdapterError('stage manifest changed during unittest execution')
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(destination, flags, 0o600), 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        return 0 if result.wasSuccessful() and checked['status'] == 'passed' else 1
    except (AdapterError, PathCoverageError, OSError, KeyError, TypeError, ValueError) as exc:
        print(f'unittest path verifier: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
