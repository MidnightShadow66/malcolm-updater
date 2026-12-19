"""Configuration migration regression cases; all values are synthetic fixtures.

These tests exercise security-sensitive changes, schema completeness and plan binding.
They never contact Docker, read a real installation, or print environment values.
"""

from contextlib import redirect_stdout
import io
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / 'scripts'))
import application as app

FIXTURES = BASE / 'tests' / 'fixtures' / 'upstream'
SECRET = 'synthetic-sensitive-value-for-redaction-test'


def archive_env(path, content):
    with tarfile.open(path, 'w:gz') as archive:
        for name, value in content.items():
            data = value.encode() if isinstance(value, str) else value
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o600
            archive.addfile(member, io.BytesIO(data))


def write_env(root, content):
    for name, value in content.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
        path.chmod(0o600)


def mapped(name, key, values):
    return {'copied_environment_variables': {name: {name: {key: {key: values}}}}}


class ConfigurationFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.live = self.base / 'live'
        self.target = self.base / 'target'
        self.plan = self.base / 'audit'
        self.backup = self.base / 'backup.tar.gz'
        self.report = self.base / 'verification.txt'
        self.log = io.StringIO()
        for root in (self.live, self.target):
            (root / 'config').mkdir(parents=True)
            (root / 'scripts').mkdir()
            for name in ('control.py', 'malcolm_common.py', 'malcolm_utils.py', 'malcolm_constants.py'):
                path = FIXTURES / 'v26.10.0' / 'scripts' / name
                if path.exists():
                    shutil.copy2(path, root / 'scripts' / name)

    def prepare(self, original, templates, actions=None):
        archive_env(self.backup, original)
        write_env(self.live, original)
        write_env(self.target, {name + '.example': text for name, text in templates.items()})
        (self.target / 'config/env-var-actions.yml').write_text(json.dumps(actions or {}, indent=2))
        with redirect_stdout(self.log):
            app.prepare_official_migration(self.backup, self.target, self.plan, root=self.live)
        return json.loads((self.plan / 'migration-expectations.json').read_text())

    def install_expected_fixture(self, plan):
        """Represent the native result without running any installation commands."""
        for path in (self.live / 'config').glob('*.env'):
            path.unlink()
        for path in (self.target / 'config').iterdir():
            if path.is_file():
                shutil.copy2(path, self.live / 'config' / path.name)
        values = {
            name: ''.join(f'{key}={value}\n' for key, value in variables.items())
            for name, variables in plan['expected'].items()
        }
        write_env(self.live, values)

    def audit(self):
        with redirect_stdout(self.log):
            app.verify_official_migration(self.live, self.plan, self.report)

    def rejected_audit(self):
        with self.assertRaises((app.Abort, ValueError)):
            self.audit()


class SecurityMigrationTests(ConfigurationFixture):
    def test_insecure_legacy_pin_maps_to_empty_and_stays_empty(self):
        plan = self.prepare(
            {'config/arkime-secret.env': 'ARKIME_WISE_CONFIG_PIN_CODE=WISE2019\nK8S_SECRET=true\n'},
            {'config/arkime-secret.env': 'ARKIME_WISE_CONFIG_PIN_CODE=\nK8S_SECRET=true\n'},
            mapped('arkime_secret', 'ARKIME_WISE_CONFIG_PIN_CODE', {'WISE2019': ''}),
        )
        self.assertEqual(plan['expected']['config/arkime-secret.env']['ARKIME_WISE_CONFIG_PIN_CODE'], '')
        self.install_expected_fixture(plan)
        with redirect_stdout(self.log):
            app.restore_supported_env(self.live, self.target, self.backup, self.plan)
        self.assertNotIn('WISE2019', (self.live / 'config/arkime-secret.env').read_text())
        self.audit()

    def test_custom_pin_is_not_rotated_by_legacy_rule(self):
        plan = self.prepare(
            {'config/arkime-secret.env': f'ARKIME_WISE_CONFIG_PIN_CODE={SECRET}\n'},
            {'config/arkime-secret.env': 'ARKIME_WISE_CONFIG_PIN_CODE=\n'},
            mapped('arkime_secret', 'ARKIME_WISE_CONFIG_PIN_CODE', {'WISE2019': ''}),
        )
        self.assertEqual(plan['expected']['config/arkime-secret.env']['ARKIME_WISE_CONFIG_PIN_CODE'], SECRET)
        self.install_expected_fixture(plan)
        self.audit()
        self.assertNotIn(SECRET, self.report.read_text())
        self.assertNotIn(SECRET, self.log.getvalue())

    def test_empty_host_pin_does_not_authorize_arbitrary_runtime_value(self):
        plan = self.prepare(
            {'config/a.env': 'PIN=legacy\n'}, {'config/a.env': 'PIN=\n'}, mapped('a', 'PIN', {'legacy': ''})
        )
        self.install_expected_fixture(plan)
        (self.live / 'config/a.env').write_text(f'PIN={SECRET}\n')
        self.rejected_audit()
        self.assertNotIn(SECRET, self.log.getvalue())

    def test_legacy_plan_is_rejected_without_restoration(self):
        self.plan.mkdir()
        text = f'PIN={SECRET}\n'
        write_env(self.live, {'config/a.env': text})
        write_env(self.target, {'config/a.env.example': 'PIN=legacy\n'})
        archive_env(self.backup, {'config/a.env': 'PIN=legacy\n'})
        (self.plan / 'migration-expectations.json').write_text(
            json.dumps(
                {
                    'schema': 1,
                    'original': {'config/a.env': {'PIN': 'legacy'}},
                    'expected': {'config/a.env': {'PIN': 'legacy'}},
                    'absent': [],
                    'events': [],
                }
            )
        )
        with self.assertRaises((app.Abort, ValueError)):
            app.restore_supported_env(self.live, self.target, self.backup, self.plan)
        self.assertEqual((self.live / 'config/a.env').read_text(), text)

    def test_unexpected_mutation_is_not_silently_restored(self):
        plan = self.prepare({'config/a.env': f'KEEP={SECRET}\n'}, {'config/a.env': 'KEEP=default\n'})
        self.install_expected_fixture(plan)
        (self.live / 'config/a.env').write_text('KEEP=unexpected\n')
        before = (self.live / 'config/a.env').read_bytes()
        with self.assertRaises((app.Abort, ValueError)):
            app.restore_supported_env(self.live, self.target, self.backup, self.plan)
        self.assertEqual((self.live / 'config/a.env').read_bytes(), before)


class CompletenessTests(ConfigurationFixture):
    def test_missing_source_uses_target_example(self):
        plan = self.prepare(
            {'config/a.env': 'KEEP=1\n'},
            {'config/a.env': 'KEEP=1\n', 'config/b.env': 'SOURCE=default\n'},
            {'copied_environment_variables': {'a': {'b': {'COPIED': 'SOURCE'}}}},
        )
        self.assertEqual(plan['expected']['config/a.env']['COPIED'], 'default')
        self.assertEqual(plan['expected']['config/b.env']['SOURCE'], 'default')

    def test_new_defaults_are_expected_and_verified(self):
        plan = self.prepare({'config/a.env': 'KEEP=custom\n'}, {'config/a.env': 'KEEP=default\nNEW=new-default\n'})
        self.assertEqual(plan['expected']['config/a.env'], {'KEEP': 'custom', 'NEW': 'new-default'})
        self.install_expected_fixture(plan)
        self.audit()
        (self.live / 'config/a.env').write_text('KEEP=custom\nNEW=unexpected\n')
        self.rejected_audit()

    def test_new_required_file_missing_is_failure(self):
        plan = self.prepare(
            {'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n', 'config/new.env': 'REQUIRED=default\n'}
        )
        self.assertIn('config/new.env', plan['expected'])
        self.install_expected_fixture(plan)
        (self.live / 'config/new.env').unlink()
        self.rejected_audit()

    def test_empty_new_required_file_is_still_required(self):
        plan = self.prepare(
            {'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n', 'config/new.env': '# required empty file\n'}
        )
        self.install_expected_fixture(plan)
        (self.live / 'config/new.env').unlink()
        self.rejected_audit()

    def test_unknown_existing_variable_and_custom_file_preserved(self):
        plan = self.prepare(
            {'config/a.env': 'KEEP=custom\nLOCAL_OPTION=private-setting\n', 'config/custom.env': 'SITE_VALUE=site\n'},
            {'config/a.env': 'KEEP=default\n'},
        )
        self.assertEqual(plan['expected']['config/a.env']['LOCAL_OPTION'], 'private-setting')
        self.assertEqual(plan['expected']['config/custom.env']['SITE_VALUE'], 'site')
        self.install_expected_fixture(plan)
        self.audit()
        (self.live / 'config/custom.env').write_text('SITE_VALUE=changed\n')
        self.rejected_audit()

    def test_unexpected_additional_key_is_failure(self):
        plan = self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        self.install_expected_fixture(plan)
        with (self.live / 'config/a.env').open('a') as handle:
            handle.write('UNPLANNED=1\n')
        self.rejected_audit()

    def test_unexpected_additional_file_is_failure(self):
        plan = self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        self.install_expected_fixture(plan)
        write_env(self.live, {'config/unplanned.env': 'UNPLANNED=1\n'})
        self.rejected_audit()

    def test_officially_retired_key_must_not_reappear(self):
        plan = self.prepare(
            {'config/a.env': 'KEEP=1\nOLD=old\n'},
            {'config/a.env': 'KEEP=1\n'},
            {'removed_environment_variables': {'a': ['OLD']}},
        )
        self.assertNotIn('OLD', plan['expected']['config/a.env'])
        self.install_expected_fixture(plan)
        with (self.live / 'config/a.env').open('a') as handle:
            handle.write('OLD=old\n')
        self.rejected_audit()

    def test_incomplete_rename_list_uses_first_alias_only(self):
        plan = self.prepare(
            {'config/second.env': 'VALUE=second\n'},
            {'config/dest.env': 'VALUE=default\n'},
            {'renamed_environment_variable_files': {'dest': ['missing', 'second']}},
        )
        self.assertEqual(plan['expected']['config/dest.env']['VALUE'], 'default')
        self.assertEqual(plan['expected']['config/second.env']['VALUE'], 'second')

    def test_rename_first_alias_is_preserved(self):
        plan = self.prepare(
            {'config/first.env': 'VALUE=first\n', 'config/second.env': 'VALUE=second\n'},
            {'config/dest.env': 'VALUE=default\n'},
            {'renamed_environment_variable_files': {'dest': ['first', 'second']}},
        )
        self.assertEqual(plan['expected']['config/dest.env']['VALUE'], 'first')
        self.assertNotIn('config/first.env', plan['expected'])
        self.assertEqual(plan['expected']['config/second.env']['VALUE'], 'second')

    def test_new_default_cannot_silently_shadow_removed_custom_source(self):
        with self.assertRaises((app.Abort, ValueError)):
            self.prepare(
                {'config/old.env': f'VALUE={SECRET}\n'},
                {'config/new.env': 'VALUE=default\n'},
                {
                    'copied_environment_variables': {'new': {'old': {'VALUE': 'VALUE'}}},
                    'removed_environment_variables': {'old': ['VALUE']},
                },
            )


class ConvergenceAndBindingTests(ConfigurationFixture):
    def test_pending_source_release_migration_blocks_before_upgrade(self):
        (self.live / 'config/env-var-actions.yml').write_text(json.dumps(mapped('a', 'KEEP', {'old': 'new'})))
        with self.assertRaises((app.Abort, ValueError)):
            self.prepare({'config/a.env': 'KEEP=old\n'}, {'config/a.env': 'KEEP=old\n'})
        self.assertEqual((self.live / 'config/a.env').read_text(), 'KEEP=old\n')

    def test_source_template_changed_after_preparation_blocks_install(self):
        import config_migration

        self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        (self.live / 'config/a.env.example').write_text('KEEP=changed\n')
        with self.assertRaises(ValueError):
            config_migration.revalidate_before_install(self.live, self.target, self.plan)
        self.assertEqual((self.live / 'config/a.env').read_text(), 'KEEP=1\n')

    def test_live_assignment_changed_after_review_blocks_install(self):
        import config_migration

        self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        (self.live / 'config/a.env').write_text('KEEP=changed\n')
        with self.assertRaises(ValueError):
            config_migration.revalidate_before_install(self.live, self.target, self.plan)
        self.assertEqual((self.live / 'config/a.env').read_text(), 'KEEP=changed\n')

    def test_chained_mapping_converges_before_acceptance(self):
        plan = self.prepare(
            {'config/a.env': 'VALUE=first\n'},
            {'config/a.env': 'VALUE=last\n'},
            mapped('a', 'VALUE', {'first': 'middle', 'middle': 'last'}),
        )
        self.assertEqual(plan['expected']['config/a.env']['VALUE'], 'last')
        self.install_expected_fixture(plan)
        self.audit()
        (self.live / 'config/a.env').write_text('VALUE=middle\n')
        self.rejected_audit()

    def test_mapping_cycle_is_rejected_before_live_mutation(self):
        with self.assertRaises((app.Abort, ValueError)):
            self.prepare(
                {'config/a.env': 'VALUE=first\n'},
                {'config/a.env': 'VALUE=first\n'},
                mapped('a', 'VALUE', {'first': 'second', 'second': 'first'}),
            )
        self.assertEqual((self.live / 'config/a.env').read_text(), 'VALUE=first\n')

    def test_changed_rules_block_audit(self):
        plan = self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        self.install_expected_fixture(plan)
        (self.live / 'config/env-var-actions.yml').write_text('removed_environment_variables: {a: [KEEP]}\n')
        self.rejected_audit()

    def test_changed_target_template_blocks_audit(self):
        plan = self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        self.install_expected_fixture(plan)
        (self.live / 'config/a.env.example').write_text('KEEP=2\n')
        self.rejected_audit()

    def test_changed_control_source_blocks_audit(self):
        plan = self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        self.install_expected_fixture(plan)
        with (self.live / 'scripts/control.py').open('a') as handle:
            handle.write('\n# modified after plan\n')
        self.rejected_audit()

    def test_changed_backup_blocks_audit(self):
        plan = self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        self.install_expected_fixture(plan)
        archive_env(self.backup, {'config/a.env': 'KEEP=2\n'})
        self.rejected_audit()

    def test_modified_private_plan_is_rejected(self):
        plan = self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        self.install_expected_fixture(plan)
        plan['expected']['config/a.env']['KEEP'] = 'unreviewed'
        (self.plan / 'migration-expectations.json').write_text(json.dumps(plan))
        self.rejected_audit()

    def test_native_function_change_is_rejected_before_execution(self):
        path = self.target / 'scripts/control.py'
        text = path.read_text()
        self.assertIn('def checkEnvFilesAndValues():', text)
        path.write_text(
            text.replace(
                'def checkEnvFilesAndValues():',
                'def checkEnvFilesAndValues():\n    raise RuntimeError("unreviewed")',
                1,
            )
        )
        with self.assertRaises((app.Abort, ValueError)):
            self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        self.assertEqual((self.live / 'config/a.env').read_text(), 'KEEP=1\n')

    def test_plan_and_reports_are_private(self):
        plan = self.prepare({'config/a.env': f'KEEP={SECRET}\n'}, {'config/a.env': 'KEEP=default\n'})
        self.install_expected_fixture(plan)
        self.audit()
        self.assertEqual(self.plan.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.plan / 'migration-expectations.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.report.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(SECRET, self.report.read_text())


class RejectedInputsTests(ConfigurationFixture):
    def test_native_unquoted_copy_that_loses_value_is_blocked(self):
        # Native UpdateEnvFiles uses quote_mode='never'; the inline comment changes parsing.
        with self.assertRaises((app.Abort, ValueError)):
            self.prepare(
                {'config/old.env': 'VALUE="alpha # beta"\n', 'config/new.env': 'KEEP=1\n'},
                {'config/new.env': 'KEEP=1\n'},
                {'copied_environment_variables': {'new': {'old': {'VALUE': 'VALUE'}}}},
            )

    def test_unknown_rule_section_rejected(self):
        with self.assertRaises((app.Abort, ValueError)):
            self.prepare(
                {'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'}, {'unreviewed_mutation': {'a': 'b'}}
            )

    def test_invalid_mapping_shape_rejected(self):
        with self.assertRaises((app.Abort, ValueError)):
            self.prepare(
                {'config/a.env': 'KEEP=1\n'},
                {'config/a.env': 'KEEP=1\n'},
                {'copied_environment_variables': {'a': {'a': {'KEEP': {'KEEP': ['invalid']}}}}},
            )

    def test_duplicate_env_assignments_rejected(self):
        with self.assertRaises((app.Abort, ValueError)):
            self.prepare({'config/a.env': 'KEEP=1\nKEEP=2\n'}, {'config/a.env': 'KEEP=1\n'})

    def test_interpolated_value_requires_explicit_review(self):
        with self.assertRaises((app.Abort, ValueError)):
            self.prepare({'config/a.env': 'KEEP=${UNCONTROLLED_SECRET}\n'}, {'config/a.env': 'KEEP=1\n'})

    def test_traversal_in_backup_rejected(self):
        with self.assertRaises((app.Abort, ValueError)):
            self.prepare({'../outside.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})

    def test_traversal_in_rule_rejected(self):
        with self.assertRaises((app.Abort, ValueError)):
            self.prepare(
                {'config/a.env': 'KEEP=1\n'},
                {'config/a.env': 'KEEP=1\n'},
                {'renamed_environment_variable_files': {'../outside': 'a'}},
            )

    def test_symlink_env_is_never_followed_during_audit(self):
        plan = self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        self.install_expected_fixture(plan)
        path = self.live / 'config/a.env'
        outside = self.base / 'outside.env'
        outside.write_text('KEEP=1\n')
        path.unlink()
        path.symlink_to(outside)
        self.rejected_audit()
        self.assertEqual(outside.read_text(), 'KEEP=1\n')

    def test_symlink_parent_is_never_followed_during_audit(self):
        plan = self.prepare({'config/a.env': 'KEEP=1\n'}, {'config/a.env': 'KEEP=1\n'})
        self.install_expected_fixture(plan)
        original_dir = self.live / 'config'
        outside_dir = self.base / 'outside-config'
        original_dir.rename(outside_dir)
        original_dir.symlink_to(outside_dir, target_is_directory=True)
        self.rejected_audit()


class RelocationTests(ConfigurationFixture):
    def relocation_plan(self):
        return self.prepare(
            {'config/a.env': 'KEEP=1\n'},
            {'config/a.env': 'KEEP=1\n'},
            {'relocated_files': {'old/data': 'new/data'}},
        )

    def test_file_move_requires_identity_preservation(self):
        old = self.live / 'old/data'
        old.parent.mkdir()
        old.write_bytes(b'synthetic database fixture')
        before = old.stat()
        plan = self.relocation_plan()
        self.assertEqual(plan['relocations'][0]['action'], 'MOVE')
        self.install_expected_fixture(plan)
        target = self.live / 'new/data'
        target.parent.mkdir()
        old.rename(target)
        self.assertEqual((target.stat().st_dev, target.stat().st_ino), (before.st_dev, before.st_ino))
        self.audit()

    def test_nonperformed_move_blocks_audit(self):
        old = self.live / 'old/data'
        old.mkdir(parents=True)
        (old / 'fixture').write_bytes(b'data')
        plan = self.relocation_plan()
        self.install_expected_fixture(plan)
        self.rejected_audit()

    def test_copied_directory_does_not_count_as_verified_move(self):
        old = self.live / 'old/data'
        old.mkdir(parents=True)
        (old / 'fixture').write_bytes(b'data')
        plan = self.relocation_plan()
        self.install_expected_fixture(plan)
        target = self.live / 'new/data'
        target.parent.mkdir()
        shutil.copytree(old, target)
        shutil.rmtree(old)
        self.rejected_audit()

    def test_destination_collision_stops_before_data_changes(self):
        for name in ('old/data', 'new/data'):
            path = self.live / name
            path.mkdir(parents=True)
            (path / 'fixture').write_text(name)
        with self.assertRaises((app.Abort, ValueError)):
            self.relocation_plan()
        for name in ('old/data', 'new/data'):
            self.assertEqual((self.live / name / 'fixture').read_text(), name)

    def test_release_created_destination_conflict_is_preflighted(self):
        source = self.live / 'old/data'
        source.mkdir(parents=True)
        (source / 'fixture').write_text('data')
        (self.target / 'new/data').mkdir(parents=True)
        with self.assertRaises((app.Abort, ValueError)):
            self.relocation_plan()
        self.assertEqual((source / 'fixture').read_text(), 'data')

    def test_relocation_symlink_is_rejected(self):
        outside = self.base / 'outside-data'
        outside.mkdir()
        (outside / 'fixture').write_text('data')
        (self.live / 'old').mkdir()
        (self.live / 'old/data').symlink_to(outside, target_is_directory=True)
        with self.assertRaises((app.Abort, ValueError)):
            self.relocation_plan()
        self.assertEqual((outside / 'fixture').read_text(), 'data')

    def test_relocation_cannot_run_without_live_path_inventory(self):
        import config_migration

        with self.assertRaises(ValueError):
            config_migration.plan_relocations(None, self.target, {'relocated_files': {'old': 'new'}})

    def test_cross_device_move_is_rejected_without_data_copy(self):
        import config_migration

        source = self.live / 'old/data'
        source.mkdir(parents=True)
        (source / 'fixture').write_text('data')
        real_identity = config_migration.identity

        def another_device(path):
            value = real_identity(path)
            return [value[0] + 1, *value[1:]] if value and path == source else value

        with patch.object(config_migration, 'identity', side_effect=another_device):
            with self.assertRaises(ValueError):
                config_migration.plan_relocations(self.live, self.target, {'relocated_files': {'old/data': 'new/data'}})
        self.assertEqual((source / 'fixture').read_text(), 'data')

    def test_chained_relocations_are_rejected_before_application_changes(self):
        import config_migration

        source = self.live / 'first'
        source.mkdir()
        (source / 'fixture').write_text('data')
        with self.assertRaises(ValueError):
            config_migration.plan_relocations(
                self.live, self.target, {'relocated_files': {'first': 'middle', 'middle': 'last'}}
            )
        self.assertEqual((source / 'fixture').read_text(), 'data')


class ConfigurationRecoveryTests(ConfigurationFixture):
    def test_complete_recovery_command_writes_separate_evidence_only(self):
        import config_migration
        import configuration_recovery
        import migration_native

        packages = self.base / 'packages'
        packages.mkdir()
        source_root = FIXTURES / 'v26.08.0'
        target_root = FIXTURES / 'v26.10.0'
        compose_old = (
            'services:\n  api:\n    image: ghcr.io/idaholab/malcolm/api:26.08.0\n'
            '    command: gunicorn manage:app\n    restart: "no"\n'
        )
        compose_new = compose_old.replace('26.08.0', '26.10.0').replace(
            'gunicorn manage:app', 'gunicorn --workers 2 manage:app'
        )
        source_env = {
            f'config/{p.name.removesuffix(".example")}': p.read_bytes()
            for p in (source_root / 'config').glob('*.env.example')
        }
        backup = packages / 'pre-upgrade-config-26.08.0-fixture.tar.gz'
        archive_env(backup, {**source_env, 'docker-compose.yml': compose_old.replace('"no"', '"always"')})
        manifests = []
        for version, fixture, compose in (('26.08.0', source_root, compose_old), ('26.10.0', target_root, compose_new)):
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode='w:gz') as archive:
                for directory in ('scripts', 'config'):
                    for path in sorted((fixture / directory).glob('*')):
                        archive.add(path, arcname='Malcolm/' + path.relative_to(fixture).as_posix(), recursive=False)
                member = tarfile.TarInfo('Malcolm/docker-compose.yml')
                raw = compose.encode()
                member.size = len(raw)
                archive.addfile(member, io.BytesIO(raw))
            output = packages / f'malcolm-{version}-docker_install.zip'
            with zipfile.ZipFile(output, 'w') as archive:
                archive.writestr('application.tar.gz', data.getvalue())
            manifests.append(hashlib.sha256(output.read_bytes()).hexdigest() + '  ' + output.name + '\n')
        (packages / 'SHA256SUMS').write_text(''.join(manifests))
        native = migration_native.simulate_native(target_root, source_env, passes=2)
        for path in (target_root / 'config').glob('*'):
            shutil.copy2(path, self.live / 'config' / path.name)
        current = native['snapshots'][-1]
        for name, values in current.items():
            text = ''.join(f'{key}={value}\n' for key, value in values.items())
            self.assertEqual(config_migration.parse_env(text, name), values)
            (self.live / name).write_text(text)
        (self.live / 'docker-compose.yml').write_text(compose_new.replace('"no"', '"always"'))
        old_audit = packages / 'original-audit.txt'
        old_audit.write_text('CONFIGURATION AUDIT: FAILED\n')
        installation = packages / 'installation-report.json'
        installation.write_text('{"phase":"FAILED","migration_verified":false}\n')
        prior_review = packages / 'migration-review.json'
        prior_review.write_text('{"schema":1,"audit":"old"}\n')
        before = {p.relative_to(self.live).as_posix(): p.read_bytes() for p in self.live.rglob('*') if p.is_file()}
        backup_digest = hashlib.sha256(backup.read_bytes()).hexdigest()
        with patch.object(app, 'detect_current_version', return_value=('26.10.0', 'test fixture')):
            with patch.object(app, 'run', side_effect=AssertionError('Recovery must not run lifecycle commands')):
                with redirect_stdout(self.log):
                    audit = configuration_recovery.recover(self.live, packages, backup, '26.08.0', '26.10.0')
        after = {p.relative_to(self.live).as_posix(): p.read_bytes() for p in self.live.rglob('*') if p.is_file()}
        self.assertEqual(after, before)
        self.assertEqual(hashlib.sha256(backup.read_bytes()).hexdigest(), backup_digest)
        self.assertEqual(old_audit.read_text(), 'CONFIGURATION AUDIT: FAILED\n')
        self.assertEqual(installation.read_text(), '{"phase":"FAILED","migration_verified":false}\n')
        self.assertEqual(prior_review.read_text(), '{"schema":1,"audit":"old"}\n')
        self.assertTrue((packages / 'configuration-recovery.json').is_file())
        self.assertIn('CONFIGURATION AUDIT: PASSED', (audit / 'env-verification-recovery.txt').read_text())
        self.assertEqual(list(packages.glob('configuration-recovery-*')), [])

    def recovery_plan(self, current_pin):
        import config_migration

        old_report = self.base / 'original-audit.txt'
        old_report.write_text('CONFIGURATION AUDIT: FAILED\n')
        archive_env(self.backup, {'config/arkime-secret.env': 'ARKIME_WISE_CONFIG_PIN_CODE=WISE2019\n'})
        write_env(self.live, {'config/arkime-secret.env': f'ARKIME_WISE_CONFIG_PIN_CODE={current_pin}\n'})
        write_env(self.target, {'config/arkime-secret.env.example': 'ARKIME_WISE_CONFIG_PIN_CODE=\n'})
        rules = mapped('arkime_secret', 'ARKIME_WISE_CONFIG_PIN_CODE', {'WISE2019': ''})
        for root in (self.target, self.live):
            (root / 'config/env-var-actions.yml').write_text(json.dumps(rules))
        shutil.copy2(self.target / 'config/arkime-secret.env.example', self.live / 'config/arkime-secret.env.example')
        before = (self.live / 'config/arkime-secret.env').read_bytes()
        with redirect_stdout(self.log):
            plan = config_migration.prepare(self.backup, self.target, self.plan, root=self.live, recovery=True)
        self.assertEqual((self.live / 'config/arkime-secret.env').read_bytes(), before)
        self.assertEqual(old_report.read_text(), 'CONFIGURATION AUDIT: FAILED\n')
        return plan

    def test_recovery_expectation_comes_from_backup_and_rules_not_current_value(self):
        plan = self.recovery_plan(SECRET)
        self.assertEqual(plan['expected']['config/arkime-secret.env']['ARKIME_WISE_CONFIG_PIN_CODE'], '')
        self.rejected_audit()
        self.assertIn(SECRET, (self.live / 'config/arkime-secret.env').read_text())
        self.assertNotIn(SECRET, self.report.read_text())
        self.assertNotIn(SECRET, self.log.getvalue())

    def test_recovery_accepts_expected_empty_pin_without_restarting_services(self):
        plan = self.recovery_plan('')
        self.assertEqual(plan['verification_scope'], 'configuration-only-recovery')
        self.audit()
        self.assertIn('historical data relocation', self.report.read_text())
        self.assertFalse((self.base / 'installation-report.json').exists())

    def test_recovery_scope_never_authorizes_installation(self):
        import config_migration

        self.recovery_plan('')
        with self.assertRaisesRegex(ValueError, 'recovery audit cannot authorize'):
            config_migration.revalidate_before_install(self.live, self.target, self.plan)

    def test_historical_compose_uses_original_local_settings_and_target_changes(self):
        import configuration_recovery
        from compose_merge import load

        scratch = self.base / 'history'
        scratch.mkdir()
        baseline = scratch / 'extract-old' / 'Malcolm'
        target = scratch / 'extract-new' / 'Malcolm'
        for path in (baseline, target):
            path.mkdir(parents=True)
        base = (
            'services:\n  api:\n    image: ghcr.io/idaholab/malcolm/api:26.08.0\n'
            '    command: gunicorn manage:app\n    restart: "no"\n'
        )
        old_local = base.replace('restart: "no"', 'restart: "always"')
        new_release = base.replace('26.08.0', '26.10.0').replace(
            'gunicorn manage:app', 'gunicorn --workers 2 manage:app'
        )
        (baseline / 'docker-compose.yml').write_text(base)
        (target / 'docker-compose.yml').write_text(new_release)
        archive_env(
            self.backup,
            {
                'docker-compose.yml': old_local,
                'docker-compose.site.yml': 'services: {site: {image: "site:original"}}\n',
            },
        )
        # Current settings deliberately differ, and must never become the new baseline.
        (self.live / 'docker-compose.yml').write_text(new_release)
        (self.live / 'docker-compose.site.yml').write_text('services: {site: {image: "site:unreviewed"}}\n')
        with redirect_stdout(self.log):
            configuration_recovery.historical_compose(self.backup, baseline, target, scratch)
        result = load((target / 'docker-compose.yml').read_text())['services']['api']
        self.assertEqual(result['restart'], 'always')
        self.assertEqual(result['command'], 'gunicorn --workers 2 manage:app')
        self.assertTrue(result['image'].endswith(':26.10.0'))
        self.assertIn('site:original', (target / 'docker-compose.site.yml').read_text())
        with self.assertRaises(app.Abort):
            app.verify_compose_values(self.live, target)
        self.assertEqual((self.live / 'docker-compose.yml').read_text(), new_release)

    def test_recovery_requires_original_compose_snapshot(self):
        import configuration_recovery

        scratch = self.base / 'history'
        scratch.mkdir()
        baseline = scratch / 'old'
        target = scratch / 'extract-new' / 'Malcolm'
        baseline.mkdir()
        target.mkdir(parents=True)
        archive_env(self.backup, {'config/a.env': 'KEEP=1\n'})
        with self.assertRaisesRegex(ValueError, 'Original docker-compose.yml is missing'):
            configuration_recovery.historical_compose(self.backup, baseline, target, scratch)


if __name__ == '__main__':
    unittest.main()
