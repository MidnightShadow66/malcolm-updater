"""Detect stale container settings without recording environment values."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'scripts'))
import runtime_validation as rv

REF = 'ghcr.io/idaholab/malcolm/api:26.10.0'


def container(values):
    return {
        'Name': '/malcolm-api-1',
        'Image': 'sha256:one',
        'Config': {
            'Image': REF,
            'Labels': {'com.docker.compose.service': 'api'},
            'Env': values,
            'Healthcheck': {'Test': ['CMD', 'test']},
        },
        'State': {'Running': True, 'Health': {'Status': 'healthy'}},
    }


class RuntimeEnvironmentTests(unittest.TestCase):
    def test_exact_value_and_empty_value_preserved(self):
        self.assertEqual(
            rv.environment_differences({'TOKEN': 'custom=token', 'EMPTY': ''}, ['TOKEN=custom=token', 'EMPTY=']), []
        )

    def test_image_only_defaults_are_not_configuration_drift(self):
        self.assertEqual(
            rv.environment_differences({'SETTING': 'custom'}, ['SETTING=custom', 'IMAGE_DEFAULT=untouched']), []
        )

    def test_explicit_compose_unset_requires_runtime_absence(self):
        self.assertEqual(rv.environment_differences({'REMOVED': None}, ['IMAGE_DEFAULT=untouched']), [])
        self.assertEqual(rv.environment_differences({'REMOVED': None}, ['REMOVED=']), ['REMOVED'])

    def test_duplicate_runtime_entries_are_ambiguous_even_if_equal(self):
        self.assertEqual(rv.environment_differences({'TOKEN': 'same'}, ['TOKEN=same', 'TOKEN=same']), ['TOKEN'])

    def test_duplicate_image_only_default_rejected(self):
        self.assertEqual(rv.environment_differences({}, ['PATH=/one', 'PATH=/two']), ['PATH'])

    def test_malformed_runtime_entry_never_leaks_its_content(self):
        result = rv.environment_differences({}, ['private-sentinel-without-equals'])
        self.assertEqual(result, ['INVALID ENVIRONMENT ASSIGNMENT'])
        self.assertNotIn('private-sentinel', json.dumps(result))

    def test_null_or_integer_resolved_values_have_explicit_meaning(self):
        config = {'services': {'api': {'environment': {'PORT': 5000, 'REMOVED': None, 'EMPTY': ''}}}}
        self.assertEqual(
            rv.environment_expectations(config, {'api': (REF, 1)}),
            {'api': {'PORT': '5000', 'REMOVED': None, 'EMPTY': ''}},
        )

    def test_ambiguous_boolean_or_compound_types_block(self):
        for value in (True, False, 1.5, ['value'], {'key': 'value'}):
            config = {'services': {'api': {'environment': {'SETTING': value}}}}
            with self.assertRaisesRegex(ValueError, 'Ambiguous'):
                rv.environment_expectations(config, {'api': (REF, 1)})

    def test_healthy_container_with_stale_secret_is_not_verified(self):
        rows = rv.assess(
            {'api': (REF, 1)},
            [container(['TOKEN=old-private-value'])],
            {REF: 'sha256:one'},
            {'api': {'TOKEN': 'new-private-value'}},
        )
        self.assertFalse(rows[0]['ok'])
        self.assertEqual(rows[0]['status'], 'ENVIRONMENT MISMATCH')
        self.assertEqual(rows[0]['environment_variables'], ['TOKEN'])
        self.assertNotIn('private-value', json.dumps(rows))

    def test_static_environment_mismatch_fails_without_restart_or_timeout_wait(self):
        config = {'services': {'api': {'image': REF, 'environment': {'TOKEN': 'new-private-value'}}}}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(rv, 'compose', return_value=json.dumps(config)), patch.object(
                rv, 'command', return_value='sha256:one'
            ), patch.object(rv, 'inspect_state', return_value=[container(['TOKEN=old-private-value'])]), patch.object(
                rv, 'start'
            ) as start, patch.object(
                rv.time, 'sleep'
            ) as sleep:
                with self.assertRaisesRegex(RuntimeError, 'environment differs'):
                    rv.verify(root, 'malcolm', '26.10.0', root, report_name='runtime-verification.json')
            start.assert_not_called()
            sleep.assert_not_called()
            report = (root / 'runtime-verification.json').read_text()
            self.assertNotIn('private-value', report)
            self.assertEqual(json.loads(report)['phase'], 'RUNTIME ENVIRONMENT MISMATCH')
