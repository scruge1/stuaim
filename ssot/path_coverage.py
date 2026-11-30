"""Check independently generated JUnit results against an existing stage contract.

The manifest remains the requirement authority. This module only checks the
declared paths; it cannot determine whether the reviewed inventory is complete.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any, Dict, Iterable, List, Tuple


MAX_REPORT_BYTES = 32 * 1024 * 1024


class PathCoverageError(ValueError):
    """A declared path contract or its observed result is invalid."""


class _ReportBuilder(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.depth = 0

    def start(self, tag, attrs):
        self.depth += 1
        if self.depth > 128:
            raise PathCoverageError("JUnit XML nesting exceeds 128 elements")
        return super().start(tag, attrs)

    def end(self, tag):
        result = super().end(tag)
        self.depth -= 1
        return result

    def doctype(self, name, pubid, system):
        # Parser callback also catches declarations in UTF-16 and other XML
        # encodings; a raw ASCII byte search alone is insufficient.
        raise PathCoverageError("JUnit report cannot contain a DTD")


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PathCoverageError(f"{label} must be a non-empty string")
    return value


def validate_contract(contract: Any, requirements: Iterable[str]) -> None:
    """Validate an opt-in contract inside the existing stage manifest."""
    if not isinstance(contract, dict) or set(contract) != {
        "schema_version", "profile", "paths"
    }:
        raise PathCoverageError("path_coverage fields do not match schema version 1")
    if type(contract["schema_version"]) is not int or contract["schema_version"] != 1:
        raise PathCoverageError("path_coverage.schema_version must be 1")
    _text(contract["profile"], "path_coverage.profile")
    paths = contract["paths"]
    if not isinstance(paths, list) or not paths:
        raise PathCoverageError("path_coverage.paths must be a non-empty list")
    allowed = set(requirements)
    covered = set()
    identifiers = set()
    for path in paths:
        if not isinstance(path, dict) or set(path) != {
            "id", "requirements", "expected", "tests"
        }:
            raise PathCoverageError("path coverage row fields are invalid")
        identifier = _text(path["id"], "path id")
        if identifier in identifiers:
            raise PathCoverageError(f"duplicate path id: {identifier}")
        identifiers.add(identifier)
        _text(path["expected"], f"{identifier}.expected")
        references = path["requirements"]
        if (
            not isinstance(references, list)
            or not references
            or not all(isinstance(value, str) and value in allowed for value in references)
            or len(references) != len(set(references))
        ):
            raise PathCoverageError(f"{identifier}.requirements must name unique stage requirements")
        covered.update(references)
        tests = path["tests"]
        if not isinstance(tests, list) or not tests:
            raise PathCoverageError(f"{identifier}.tests must be a non-empty list")
        keys = set()
        for test in tests:
            if not isinstance(test, dict) or set(test) != {"classname", "name"}:
                raise PathCoverageError(f"{identifier} testcase fields are invalid")
            key = (
                _text(test["classname"], f"{identifier}.classname"),
                _text(test["name"], f"{identifier}.name"),
            )
            if key in keys:
                raise PathCoverageError(f"{identifier} has a duplicate testcase")
            keys.add(key)
    if covered != allowed:
        raise PathCoverageError(
            "path coverage omits stage requirements: " + ", ".join(sorted(allowed - covered))
        )


def _tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _case_status(case: ET.Element) -> str:
    tags = {_tag(child) for child in case}
    if "error" in tags:
        return "error"
    if "failure" in tags:
        return "failed"
    if "skipped" in tags:
        return "skipped"
    # Unknown result elements include vendor retry/flaky failures. They are not
    # silently accepted as a pass. Diagnostics and properties are harmless.
    if tags - {"properties", "system-out", "system-err"}:
        return "unknown"
    if case.get("status", "passed") not in {"passed", "run"}:
        return "not_passed"
    if case.get("result", "completed") != "completed":
        return "not_passed"
    return "passed"


def check_junit(
    contract: Dict[str, Any], data: bytes, identity: Dict[str, str]
) -> Dict[str, Any]:
    """Require each declared testcase to have exactly one observed passing result.

    Extra testcases are reported separately: a broad runner may exercise other
    scopes. The verifier's exit status still gates the whole command. A declared
    path can require several cases, and all of those cases must pass.
    """
    if not data or len(data) > MAX_REPORT_BYTES:
        raise PathCoverageError("JUnit report is empty or exceeds 32 MiB")
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise PathCoverageError("JUnit report cannot contain DTD or entity declarations")
    try:
        document = ET.fromstring(data, parser=ET.XMLParser(target=_ReportBuilder()))
    except (ET.ParseError, ValueError) as exc:
        raise PathCoverageError(f"JUnit report is not valid XML: {exc}") from exc
    if _tag(document) not in {"testsuite", "testsuites"}:
        raise PathCoverageError("JUnit root must be testsuite or testsuites")
    expected_keys = {"SSOT_RUN_ID", "SSOT_MANIFEST_SHA256", "SSOT_COVERAGE_PROFILE"}
    if set(identity) != expected_keys or identity["SSOT_COVERAGE_PROFILE"] != contract["profile"]:
        raise PathCoverageError("expected JUnit identity is invalid")
    root_properties = {}
    for properties in document:
        if _tag(properties) != "properties":
            continue
        for item in properties:
            name = item.get("name")
            if _tag(item) == "property" and name in expected_keys:
                if name in root_properties:
                    raise PathCoverageError(f"duplicate JUnit identity property: {name}")
                root_properties[name] = item.get("value")
    if root_properties != identity:
        raise PathCoverageError("JUnit report identity does not match current run, manifest and profile")
    for item in document.iter():
        if _tag(item) == "property" and item.get("name") in expected_keys:
            if item.get("value") != identity[item.get("name")]:
                raise PathCoverageError("JUnit report contains conflicting identity properties")
    observed: Dict[Tuple[str, str], List[str]] = {}

    def visit(suite: ET.Element) -> Dict[str, int]:
        if suite.get("status", "passed") not in {"passed", "run"}:
            raise PathCoverageError("JUnit suite status is not passing")
        counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
        for child in suite:
            name = _tag(child)
            if name in {"testsuite", "testsuites"}:
                child_counts = visit(child)
                for key in counts:
                    counts[key] += child_counts[key]
            elif name == "testcase":
                key = (child.get("classname", ""), child.get("name", ""))
                state = _case_status(child)
                observed.setdefault(key, []).append(state)
                counts["tests"] += 1
                if state in {"failed", "error", "skipped"}:
                    counts[{"failed": "failures", "error": "errors", "skipped": "skipped"}[state]] += 1
            elif name not in {"properties", "system-out", "system-err"}:
                raise PathCoverageError(f"unexpected JUnit suite element: {name}")
        for name, actual in counts.items():
            declared = suite.get(name)
            if declared is not None and (
                not declared.isascii()
                or not declared.isdecimal()
                or (declared.lstrip("0") or "0") != str(actual)
            ):
                raise PathCoverageError(f"JUnit {name} count is inconsistent with testcase results")
        return counts

    visit(document)
    required = set()
    results = []
    for path in contract["paths"]:
        cases = []
        for test in path["tests"]:
            key = (test["classname"], test["name"])
            required.add(key)
            states = observed.get(key, [])
            state = "missing" if not states else "duplicate" if len(states) != 1 else states[0]
            cases.append({**test, "status": state})
        results.append({
            "id": path["id"],
            "requirements": list(path["requirements"]),
            "expected": path["expected"],
            "status": "passed" if all(case["status"] == "passed" for case in cases) else "failed",
            "tests": cases,
        })
    extras = [
        {"classname": key[0], "name": key[1], "statuses": states}
        for key, states in sorted(observed.items()) if key not in required
    ]
    return {
        "profile": contract["profile"],
        "status": "passed" if all(path["status"] == "passed" for path in results)
        and all(state in {"passed", "skipped"} for values in observed.values() for state in values)
        else "failed",
        "required_paths": len(results),
        "passed_paths": sum(path["status"] == "passed" for path in results),
        "paths": results,
        "unmapped_tests": extras,
    }
