import importlib.util
import json
from pathlib import Path
import unittest

from ssot.path_coverage import validate_contract


SOURCE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    'project_matrix_paths', SOURCE / 'scripts' / 'project_matrix_paths.py'
)
matrix = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(matrix)


def inventory(layer='component', binding='source-inspected-not-run'):
    return {
        'schema_version': 1,
        'requirement_ids': ['REQ-SAVE'],
        'action_ids': ['ACT-SAVE'],
        'profiles': [{
            'id': 'save-profile', 'requirements': ['REQ-SAVE'],
            'milestone': 'fixture', 'layer': layer, 'environment': 'fixture-only',
            'claim': 'Selected save assertion only.', 'setup': ['temporary directory'],
        }],
        'paths': [{
            'id': 'save-retry', 'requirements': ['REQ-SAVE'],
            'actions': ['ACT-SAVE'], 'profiles': ['save-profile'],
            'expected': 'Retry preserves the saved fixture value.',
            'binding_status': binding, 'proposal_state': 'review-fixture',
            'tests': [{'classname': 'fixture_save.SaveTests', 'name': 'test_retry'}],
        }],
    }


class MatrixProjectionTests(unittest.TestCase):
    def test_valid_component_projection_is_accepted_by_existing_stage_contract(self):
        fixture = inventory()
        projected = matrix.project(fixture, 'save-profile')
        validate_contract(projected, ['REQ-SAVE'])
        self.assertEqual(set(projected), {'schema_version', 'profile', 'paths'})
        self.assertEqual(projected['profile'], 'save-profile')
        self.assertEqual(projected['paths'], [{
            'id': 'save-retry', 'requirements': ['REQ-SAVE'],
            'expected': 'Retry preserves the saved fixture value.',
            'tests': [{'classname': 'fixture_save.SaveTests', 'name': 'test_retry'}],
        }])

    def test_unresolved_native_path_cannot_be_filled_with_a_copied_selector(self):
        fixture = inventory(layer='native', binding='unresolved-native-executor')
        fixture['paths'][0]['gap'] = 'No native executor has been bound.'
        with self.assertRaisesRegex(matrix.MatrixError, 'executor binding is unresolved'):
            matrix.project(fixture, 'save-profile')

    def test_source_inspected_component_binding_cannot_qualify_native_profile(self):
        fixture = inventory(layer='native')
        with self.assertRaisesRegex(matrix.MatrixError, 'incompatible executor bindings'):
            matrix.project(fixture, 'save-profile')

    def test_omitted_profile_requirement_cannot_disappear_from_projected_scope(self):
        fixture = inventory()
        fixture['requirement_ids'].append('REQ-REOPEN')
        fixture['profiles'][0]['requirements'].append('REQ-REOPEN')
        with self.assertRaisesRegex(matrix.MatrixError, 'requirement union differs'):
            matrix.project(fixture, 'save-profile')

    def test_duplicate_json_fields_cannot_silently_replace_inventory_authority(self):
        raw = json.dumps(inventory()).replace(
            '"schema_version": 1', '"schema_version": 1, "schema_version": 1', 1
        )
        marked = matrix.BEGIN + '\n```json\n' + raw + '\n```\n' + matrix.END
        with self.assertRaisesRegex(matrix.MatrixError, 'duplicate JSON field: schema_version'):
            matrix.read_inventory(marked)


if __name__ == '__main__':
    unittest.main()
