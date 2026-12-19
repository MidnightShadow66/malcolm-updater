"""Independent examples for official-rule planning and native-reference equivalence."""

import copy
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / 'scripts'))
import config_migration as migration
import migration_native

FIXTURES = BASE / 'tests' / 'fixtures' / 'upstream'
SOURCE_VERSIONS = ('26.06.1', '26.07.0', '26.08.0', '26.09.0', '26.10.0')


def transform(mapping):
    return {'copied_environment_variables': {'a': {'a': {'VALUE': {'VALUE': mapping}}}}}


class MigrationModelTests(unittest.TestCase):
    def test_empty_string_is_a_value_not_no_match(self):
        plan = migration.plan_model(
            {'config/a.env': {'VALUE': 'legacy'}}, {'config/a.env': {'VALUE': ''}}, transform({'legacy': ''})
        )
        self.assertEqual(plan['expected']['config/a.env']['VALUE'], '')

    def test_integer_zero_is_stringified_like_native(self):
        plan = migration.plan_model(
            {'config/a.env': {'VALUE': 'legacy'}}, {'config/a.env': {'VALUE': '0'}}, transform({'legacy': 0})
        )
        self.assertEqual(plan['expected']['config/a.env']['VALUE'], '0')

    def test_boolean_conversion_matches_native_case(self):
        plan = migration.plan_model(
            {'config/a.env': {'VALUE': 'True'}}, {'config/a.env': {'VALUE': 'False'}}, transform({'True': False})
        )
        self.assertEqual(plan['expected']['config/a.env']['VALUE'], 'False')

    def test_unmatched_custom_value_is_preserved(self):
        plan = migration.plan_model(
            {'config/a.env': {'VALUE': 'custom'}}, {'config/a.env': {'VALUE': ''}}, transform({'legacy': ''})
        )
        self.assertEqual(plan['expected']['config/a.env']['VALUE'], 'custom')

    def test_later_source_can_overwrite_same_new_destination_key(self):
        original = {'config/a.env': {}, 'config/first.env': {'VALUE': 'first'}, 'config/last.env': {'VALUE': 'last'}}
        actions = {'copied_environment_variables': {'a': {'first': {'VALUE': 'VALUE'}, 'last': {'VALUE': 'VALUE'}}}}
        plan = migration.plan_model(original, {}, actions)
        # Native destVars is read once per destination, not after every write.
        self.assertEqual(plan['expected']['config/a.env']['VALUE'], 'last')

    def test_existing_destination_wins_for_direct_copy(self):
        original = {'config/a.env': {'VALUE': 'destination'}, 'config/b.env': {'VALUE': 'source'}}
        actions = {'copied_environment_variables': {'a': {'b': {'VALUE': 'VALUE'}}}}
        plan = migration.plan_model(original, {}, actions)
        self.assertEqual(plan['expected']['config/a.env']['VALUE'], 'destination')

    def test_source_values_are_snapshot_within_one_source_section(self):
        original = {'config/a.env': {'A': 'one', 'B': 'two'}}
        actions = {
            'copied_environment_variables': {
                'a': {
                    'a': {
                        'A': {'B': {'two': 'new-a'}},
                        'B': {'A': {'one': 'new-b'}},
                    }
                }
            }
        }
        plan = migration.plan_model(original, {}, actions)
        self.assertEqual(plan['expected']['config/a.env'], {'A': 'new-a', 'B': 'new-b'})

    def test_empty_existing_source_is_not_replaced_by_example(self):
        original = {'config/a.env': {}, 'config/b.env': {}}
        templates = {'config/b.env': {'VALUE': 'default'}}
        actions = {'copied_environment_variables': {'a': {'b': {'VALUE': 'VALUE'}}}}
        plan = migration.plan_model(original, templates, actions)
        # First pass does not copy, then template filling makes a second pass necessary.
        self.assertNotIn('VALUE', plan['snapshots'][0]['config/a.env'])
        self.assertEqual(plan['expected']['config/a.env']['VALUE'], 'default')

    def test_missing_source_example_fallback(self):
        original = {'config/a.env': {}}
        templates = {'config/b.env': {'VALUE': 'default'}}
        actions = {'copied_environment_variables': {'a': {'b': {'VALUE': 'VALUE'}}}}
        plan = migration.plan_model(original, templates, actions)
        self.assertEqual(plan['snapshots'][0]['config/a.env']['VALUE'], 'default')

    def test_removed_file_can_be_recreated_from_target_template(self):
        original = {'config/a.env': {'OLD': 'old', 'K8S_SECRET': 'true'}}
        templates = {'config/a.env': {'NEW': 'new', 'K8S_SECRET': 'true'}}
        actions = {'removed_environment_variables': {'a': ['OLD']}}
        plan = migration.plan_model(original, templates, actions)
        self.assertEqual(plan['expected']['config/a.env'], {'NEW': 'new', 'K8S_SECRET': 'true'})

    def test_k8s_only_file_not_deleted_without_removed_assignment(self):
        original = {'config/a.env': {'K8S_SECRET': 'true'}}
        actions = {'removed_environment_variables': {'a': ['NOT_PRESENT']}}
        plan = migration.plan_model(original, {}, actions)
        self.assertEqual(plan['expected']['config/a.env'], {'K8S_SECRET': 'true'})

    def test_rename_does_not_overwrite_existing_destination(self):
        original = {'config/src.env': {'VALUE': 'source'}, 'config/dst.env': {'VALUE': 'destination'}}
        plan = migration.plan_model(original, {}, {'renamed_environment_variable_files': {'dst': 'src'}})
        self.assertEqual(plan['expected'], original)

    def test_inputs_unchanged(self):
        original = {'config/a.env': {'VALUE': 'legacy'}}
        templates = {'config/a.env': {'VALUE': ''}}
        actions = transform({'legacy': ''})
        before = copy.deepcopy((original, templates, actions))
        migration.plan_model(original, templates, actions)
        self.assertEqual((original, templates, actions), before)

    def test_plan_snapshots_are_independent(self):
        plan = migration.plan_model(
            {'config/a.env': {'VALUE': 'first'}}, {}, transform({'first': 'middle', 'middle': 'last'})
        )
        self.assertEqual(plan['snapshots'][0]['config/a.env']['VALUE'], 'middle')
        self.assertEqual(plan['expected']['config/a.env']['VALUE'], 'last')
        self.assertEqual(plan['snapshots'][-1], plan['snapshots'][-2])

    def test_cycle_is_rejected(self):
        with self.assertRaises((ValueError, RuntimeError)):
            migration.plan_model({'config/a.env': {'VALUE': 'one'}}, {}, transform({'one': 'two', 'two': 'one'}))

    def test_unbounded_chain_is_rejected(self):
        with self.assertRaises((ValueError, RuntimeError)):
            migration.plan_model(
                {'config/a.env': {'VALUE': '0'}}, {}, transform({str(i): str(i + 1) for i in range(20)})
            )

    def test_final_state_is_idempotent(self):
        original = {'config/a.env': {'VALUE': 'first'}}
        actions = transform({'first': 'middle', 'middle': 'last'})
        expected = migration.plan_model(original, {}, actions)['expected']
        repeated = migration.plan_model(expected, {}, actions)
        self.assertEqual(repeated['expected'], expected)
        self.assertTrue(all(snapshot == expected for snapshot in repeated['snapshots']))


class MigrationParserTests(unittest.TestCase):
    def test_empty_assignment_does_not_consume_next_line(self):
        values = migration.parse_env('PIN=\nK8S_SECRET=true\n', 'synthetic.env')
        self.assertEqual(values['PIN'], '')
        self.assertEqual(values['K8S_SECRET'], 'true')

    def test_duplicate_keys_are_rejected(self):
        for text in ('KEEP=1\nKEEP=2\n', 'export KEEP=1\nKEEP=2\n'):
            with self.subTest(text=text), self.assertRaises((ValueError, RuntimeError)):
                migration.parse_env(text, 'synthetic.env')

    def test_unassigned_multiline_and_interpolation_rejected(self):
        for text in ('KEEP\n', 'KEEP="line\nsecond"\n', 'KEEP=${UNCONTROLLED}\n'):
            with self.subTest(text=text), self.assertRaises((ValueError, RuntimeError)):
                migration.parse_env(text, 'synthetic.env')

    def test_duplicate_rule_keys_rejected(self):
        with self.assertRaises((ValueError, RuntimeError)):
            migration.parse_rules('removed_environment_variables: {}\nremoved_environment_variables: {}\n')

    def test_unknown_sections_and_wrong_shapes_rejected(self):
        for value in (
            {'new_unsupported_action': {}},
            {'removed_environment_variables': {'a': 'VALUE'}},
            {'copied_environment_variables': {'a': {'a': {'VALUE': ['VALUE']}}}},
            {'renamed_environment_variable_files': {'a': []}},
            {'relocated_files': {'../outside': 'data'}},
        ):
            with self.subTest(rule=list(value)), self.assertRaises((ValueError, RuntimeError)):
                migration.parse_rules(json.dumps(value))


class UpstreamMatrixTests(unittest.TestCase):
    """Native config migration only: no Docker/installation/traffic assertions."""

    def test_target_2610_against_five_source_versions_and_both_profiles(self):
        target = FIXTURES / 'v26.10.0'
        templates = {
            f'config/{p.name.removesuffix(".example")}': migration.parse_env(p.read_text(), p.name)
            for p in (target / 'config').glob('*.env.example')
        }
        self.assertGreaterEqual(len(templates), 30, 'Missing offline upstream fixtures')
        actions = migration.parse_rules((target / 'config/env-var-actions.yml').read_text())
        for version in SOURCE_VERSIONS:
            source = FIXTURES / ('v' + version)
            for profile in ('malcolm', 'hedgehog'):
                with self.subTest(source=version, target='26.10.0', profile=profile):
                    original_bytes = {
                        f'config/{p.name.removesuffix(".example")}': p.read_bytes()
                        for p in (source / 'config').glob('*.env.example')
                    }
                    self.assertGreaterEqual(len(original_bytes), 30)
                    process = migration.parse_env(original_bytes['config/process.env'].decode(), 'process.env')
                    process['MALCOLM_PROFILE'] = profile
                    original_bytes['config/process.env'] = ''.join(
                        f'{key}={value}\n' for key, value in process.items()
                    ).encode()
                    original = {name: migration.parse_env(data.decode(), name) for name, data in original_bytes.items()}
                    model = migration.plan_model(original, templates, actions)
                    native = migration_native.simulate_native(target, original_bytes, passes=model['passes'])
                    self.assertEqual(native['snapshots'], model['snapshots'])
                    self.assertEqual(model['expected'], native['snapshots'][-1])
                    self.assertEqual(model['expected']['config/process.env']['MALCOLM_PROFILE'], profile)
                    self.assertNotEqual(
                        model['expected']['config/arkime-secret.env'].get('ARKIME_WISE_CONFIG_PIN_CODE'), 'WISE2019'
                    )

    def test_every_official_value_mapping_branch_matches_native(self):
        """Exercise uncommon source values absent from default-version fixtures."""
        target = FIXTURES / 'v26.10.0'
        actions = migration.parse_rules((target / 'config/env-var-actions.yml').read_text())
        count = 0
        with tempfile.TemporaryDirectory() as temporary:
            isolated = Path(temporary)
            shutil.copytree(target / 'scripts', isolated / 'scripts')
            for dest, sources in actions['copied_environment_variables'].items():
                for src, keys in sources.items():
                    for dest_key, rule in keys.items():
                        if not isinstance(rule, dict):
                            continue
                        source_key, mapping = next(iter(rule.items()))
                        for source_value, mapped_value in mapping.items():
                            count += 1
                            with self.subTest(case=count, source=src, destination=dest, key=dest_key):
                                src_file = f'config/{src.replace("_", "-")}.env'
                                dest_file = f'config/{dest.replace("_", "-")}.env'
                                original = {src_file: {source_key: str(source_value)}}
                                raw = {src_file: (source_key + '=' + json.dumps(str(source_value)) + '\n').encode()}
                                one_rule = {
                                    'copied_environment_variables': {
                                        dest: {src: {dest_key: {source_key: {source_value: mapped_value}}}}
                                    }
                                }
                                config = isolated / 'config'
                                if config.exists():
                                    shutil.rmtree(config)
                                config.mkdir()
                                (config / 'env-var-actions.yml').write_text(json.dumps(one_rule))
                                (isolated / (dest_file + '.example')).write_text('# synthetic destination\n')
                                model = migration.plan_model(original, {dest_file: {}}, one_rule)
                                native = migration_native.simulate_native(isolated, raw, passes=model['passes'])
                                self.assertEqual(native['snapshots'], model['snapshots'])
                                self.assertEqual(model['expected'][dest_file][dest_key], str(mapped_value))
        self.assertGreaterEqual(count, 20, 'Expected official value-mapping branch coverage')

    def test_every_official_direct_copy_preserves_custom_value(self):
        target = FIXTURES / 'v26.10.0'
        actions = migration.parse_rules((target / 'config/env-var-actions.yml').read_text())
        count = 0
        with tempfile.TemporaryDirectory() as temporary:
            isolated = Path(temporary)
            shutil.copytree(target / 'scripts', isolated / 'scripts')
            for dest, sources in actions['copied_environment_variables'].items():
                for src, keys in sources.items():
                    for dest_key, source_key in keys.items():
                        if not isinstance(source_key, str):
                            continue
                        count += 1
                        with self.subTest(case=count, source=src, destination=dest, key=dest_key):
                            src_file = f'config/{src.replace("_", "-")}.env'
                            dest_file = f'config/{dest.replace("_", "-")}.env'
                            custom = 'synthetic-custom-assignment-' + str(count)
                            original = {src_file: {source_key: custom}}
                            raw = {src_file: (source_key + '=' + custom + '\n').encode()}
                            one_rule = {'copied_environment_variables': {dest: {src: {dest_key: source_key}}}}
                            config = isolated / 'config'
                            if config.exists():
                                shutil.rmtree(config)
                            config.mkdir()
                            (config / 'env-var-actions.yml').write_text(json.dumps(one_rule))
                            (isolated / (dest_file + '.example')).write_text('# synthetic destination\n')
                            model = migration.plan_model(original, {dest_file: {}}, one_rule)
                            native = migration_native.simulate_native(isolated, raw, passes=model['passes'])
                            self.assertEqual(native['snapshots'], model['snapshots'])
                            self.assertEqual(model['expected'][dest_file][dest_key], custom)
        self.assertGreaterEqual(count, 40, 'Expected official direct-copy coverage')

    def test_every_official_removed_variable_is_retired(self):
        target = FIXTURES / 'v26.10.0'
        actions = migration.parse_rules((target / 'config/env-var-actions.yml').read_text())
        original = {}
        templates = {}
        count = 0
        for name, keys in actions['removed_environment_variables'].items():
            path = f'config/{name.replace("_", "-")}.env'
            original[path] = {key: 'synthetic-retired-value' for key in keys}
            original[path]['TEST_RETAINED'] = 'site-setting'
            templates[path] = {'TEST_RETAINED': 'default'}
            count += len(keys)
        raw = {
            name: ''.join(f'{key}={value}\n' for key, value in values.items()).encode()
            for name, values in original.items()
        }
        rule = {'removed_environment_variables': actions['removed_environment_variables']}
        with tempfile.TemporaryDirectory() as temporary:
            isolated = Path(temporary)
            shutil.copytree(target / 'scripts', isolated / 'scripts')
            (isolated / 'config').mkdir()
            (isolated / 'config/env-var-actions.yml').write_text(json.dumps(rule))
            for name in templates:
                (isolated / (name + '.example')).write_text('TEST_RETAINED=default\n')
            model = migration.plan_model(original, templates, rule)
            native = migration_native.simulate_native(isolated, raw, passes=model['passes'])
            self.assertEqual(native['snapshots'], model['snapshots'])
            self.assertTrue(all(values == {'TEST_RETAINED': 'site-setting'} for values in model['expected'].values()))
        self.assertGreaterEqual(count, 80, 'Expected official removal-rule coverage')

    def test_every_official_file_rename_preserves_custom_value(self):
        target = FIXTURES / 'v26.10.0'
        actions = migration.parse_rules((target / 'config/env-var-actions.yml').read_text())
        original = {}
        templates = {}
        for dest, source in actions['renamed_environment_variable_files'].items():
            source = source[0] if isinstance(source, list) else source
            original[f'config/{source.replace("_", "-")}.env'] = {'TEST_VALUE': 'site-setting'}
            templates[f'config/{dest.replace("_", "-")}.env'] = {'TEST_VALUE': 'default'}
        raw = {name: b'TEST_VALUE=site-setting\n' for name in original}
        rule = {'renamed_environment_variable_files': actions['renamed_environment_variable_files']}
        with tempfile.TemporaryDirectory() as temporary:
            isolated = Path(temporary)
            shutil.copytree(target / 'scripts', isolated / 'scripts')
            (isolated / 'config').mkdir()
            (isolated / 'config/env-var-actions.yml').write_text(json.dumps(rule))
            for name in templates:
                (isolated / (name + '.example')).write_text('TEST_VALUE=default\n')
            model = migration.plan_model(original, templates, rule)
            native = migration_native.simulate_native(isolated, raw, passes=model['passes'])
            self.assertEqual(native['snapshots'], model['snapshots'])
            self.assertEqual(set(model['expected']), set(templates))
            self.assertTrue(all(values == {'TEST_VALUE': 'site-setting'} for values in model['expected'].values()))
        self.assertEqual(len(templates), 3)


if __name__ == '__main__':
    unittest.main()
