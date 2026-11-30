"""Project a selected path contract from the canonical Markdown coverage matrix.

This performs inventory validation and projection only. It never runs tests,
accepts evidence, fills gaps from related component paths, or claims a release.
The existing independent SSOT verifier owns test execution and report custody.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

BEGIN = '<!-- STUAIM-PATH-INVENTORY-V1 BEGIN -->'
END = '<!-- STUAIM-PATH-INVENTORY-V1 END -->'


class MatrixError(ValueError):
    pass


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise MatrixError(f'duplicate JSON field: {key}')
        value[key] = item
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise MatrixError(f'{label} must be a nonempty string without outer whitespace')
    return value


def _ids(value: Any, label: str, *, allow_empty: bool = False) -> list[str]:
    if not isinstance(value, list) or (not value and not allow_empty):
        raise MatrixError(f'{label} must be a nonempty list')
    result = [_text(v, label) for v in value]
    if len(result) != len(set(result)):
        raise MatrixError(f'{label} contains duplicate identifiers')
    return result


def read_inventory(text: str) -> dict[str, Any]:
    if text.count(BEGIN) != 1 or text.count(END) != 1:
        raise MatrixError('exactly one canonical path-inventory marker pair is required')
    start = text.index(BEGIN) + len(BEGIN)
    end = text.index(END)
    if end < start:
        raise MatrixError('path inventory markers are reversed')
    match = re.fullmatch(r'\s*```json\s*\n(.*?)\n```\s*', text[start:end], re.DOTALL)
    if not match:
        raise MatrixError('the marked inventory must contain one JSON code block')
    try:
        value = json.loads(match.group(1), object_pairs_hook=_unique_object)
    except json.JSONDecodeError as exc:
        raise MatrixError(f'invalid inventory JSON: {exc.msg}') from exc
    validate_inventory(value)
    return value


def validate_inventory(value: Any) -> None:
    if not isinstance(value, dict) or type(value.get('schema_version')) is not int or value['schema_version'] != 1:
        raise MatrixError('inventory schema_version must be integer 1')
    requirement_ids = set(_ids(value.get('requirement_ids'), 'requirement_ids'))
    action_ids = set(_ids(value.get('action_ids'), 'action_ids'))
    profiles = value.get('profiles')
    paths = value.get('paths')
    if not isinstance(profiles, list) or not profiles or not isinstance(paths, list) or not paths:
        raise MatrixError('nonempty profiles and paths are required')
    profile_map: dict[str, dict[str, Any]] = {}
    for profile in profiles:
        if not isinstance(profile, dict):
            raise MatrixError('each profile must be an object')
        profile_id = _text(profile.get('id'), 'profile.id')
        if profile_id in profile_map:
            raise MatrixError(f'duplicate profile: {profile_id}')
        requirements = set(_ids(profile.get('requirements'), f'{profile_id}.requirements'))
        if not requirements <= requirement_ids:
            raise MatrixError(f'{profile_id} references unknown requirements')
        for field in ('milestone', 'layer', 'environment', 'claim'):
            _text(profile.get(field), f'{profile_id}.{field}')
        _ids(profile.get('setup'), f'{profile_id}.setup')
        profile_map[profile_id] = profile
    seen: set[str] = set()
    observed = {key: set() for key in profile_map}
    for path in paths:
        if not isinstance(path, dict):
            raise MatrixError('each path must be an object')
        path_id = _text(path.get('id'), 'path.id')
        if path_id in seen:
            raise MatrixError(f'duplicate path: {path_id}')
        seen.add(path_id)
        requirements = set(_ids(path.get('requirements'), f'{path_id}.requirements'))
        actions = set(_ids(path.get('actions'), f'{path_id}.actions'))
        applicable = _ids(path.get('profiles'), f'{path_id}.profiles')
        if not requirements <= requirement_ids or not actions <= action_ids:
            raise MatrixError(f'{path_id} references unknown requirements/actions')
        if not set(applicable) <= profile_map.keys():
            raise MatrixError(f'{path_id} references unknown profiles')
        for field in ('expected', 'binding_status', 'proposal_state'):
            _text(path.get(field), f'{path_id}.{field}')
        tests = path.get('tests')
        if not isinstance(tests, list):
            raise MatrixError(f'{path_id}.tests must be a list; empty means unresolved')
        selectors: set[tuple[str, str]] = set()
        for test in tests:
            if not isinstance(test, dict) or set(test) != {'classname', 'name'}:
                raise MatrixError(f'{path_id} test selector must contain only classname/name')
            selector = (_text(test['classname'], f'{path_id}.classname'), _text(test['name'], f'{path_id}.name'))
            if selector in selectors:
                raise MatrixError(f'{path_id} has duplicate test selector {selector!r}')
            selectors.add(selector)
        if not tests:
            _text(path.get('gap'), f'{path_id}.gap')
            if path['binding_status'] in {'source-inspected-not-run', 'executor-bound-not-run'}:
                raise MatrixError(f'{path_id} claims a bound executor without test selectors')
        elif path['binding_status'].startswith('unresolved'):
            raise MatrixError(f'{path_id} has test selectors but its executor binding is unresolved')
        for profile_id in applicable:
            observed[profile_id].update(requirements)
    for profile_id, profile in profile_map.items():
        if observed[profile_id] != set(profile['requirements']):
            raise MatrixError(f'{profile_id} path requirement union differs from its declared scope')
    for path in paths:
        related = _ids(path.get('related_component_paths', []), f"{path['id']}.related_component_paths", allow_empty=True)
        if not set(related) <= seen or path['id'] in related:
            raise MatrixError(f"{path['id']} has an invalid related path")


def project(inventory: dict[str, Any], profile_id: str) -> dict[str, Any]:
    validate_inventory(inventory)
    profile = next((p for p in inventory['profiles'] if p['id'] == profile_id), None)
    if profile is None:
        raise MatrixError(f'unknown selected profile: {profile_id}')
    selected = [p for p in inventory['paths'] if profile_id in p['profiles']]
    gaps = [p['id'] for p in selected if not p['tests']]
    if gaps:
        raise MatrixError('selected profile has unresolved required paths: ' + ', '.join(gaps))
    allowed_bindings = {'executor-bound-not-run'}
    if profile['layer'] == 'component':
        allowed_bindings.add('source-inspected-not-run')
    unresolved = [p['id'] for p in selected if p['binding_status'] not in allowed_bindings]
    if unresolved:
        raise MatrixError('selected profile has unresolved or incompatible executor bindings: ' + ', '.join(unresolved))
    return {'schema_version': 1, 'profile': profile_id, 'paths': [
        {key: p[key] for key in ('id', 'requirements', 'expected', 'tests')}
        for p in selected
    ]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('matrix', type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--profile', help='Emit the exact path_coverage object for this selected scope')
    mode.add_argument('--check', action='store_true', help='Check inventory structure and list gaps; not release acceptance')
    args = parser.parse_args()
    try:
        inventory = read_inventory(args.matrix.read_text(encoding='utf-8'))
        if args.check:
            result = {'inventory_structure': 'valid', 'acceptance': 'not_evaluated', 'requirements': len(inventory['requirement_ids']), 'actions': len(inventory['action_ids']), 'profiles': [
                {'id': p['id'], 'required_paths': len([row for row in inventory['paths'] if p['id'] in row['profiles']]), 'unbound_paths': [row['id'] for row in inventory['paths'] if p['id'] in row['profiles'] and not row['tests']]}
                for p in inventory['profiles']
            ]}
        else:
            result = project(inventory, args.profile)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (MatrixError, OSError, UnicodeError) as exc:
        print(f'coverage matrix: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
