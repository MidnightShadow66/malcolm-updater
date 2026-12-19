"""Regression coverage for preparing Malcolm 26.08.0 before image transfer."""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_051_migration import archive_env

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import config_migration as cm
import fleet
import release_status as rs

FIXTURES = SCRIPTS.parent / 'tests/fixtures/upstream'


class LegacyMigrationTests(unittest.TestCase):
    def test_26061_to_26080_plan_revalidates(self):
        for profile in ('malcolm', 'hedgehog'):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary)
                source = work / 'source'
                shutil.copytree(FIXTURES / 'v26.06.1', source)
                target = FIXTURES / 'v26.08.0'
                for template in (source / 'config').glob('*.env.example'):
                    template.with_suffix('').write_bytes(template.read_bytes())
                process = source / 'config/process.env'
                process.write_text(process.read_text().replace('MALCOLM_PROFILE=malcolm', f'MALCOLM_PROFILE={profile}'))
                custom = source / 'config/local.env'
                custom.write_text('SITE_CUSTOM=synthetic-value\n')
                backup = work / 'config.tar.gz'
                archive_env(backup, cm.inventory(source))
                audit = work / 'audit'
                with redirect_stdout(io.StringIO()):
                    plan = cm.prepare(
                        backup,
                        target,
                        audit,
                        source,
                        source_version='26.06.1',
                        target_version='26.08.0',
                        profile=profile,
                    )
                self.assertEqual(plan['expected']['config/process.env']['MALCOLM_PROFILE'], profile)
                self.assertEqual(plan['expected']['config/local.env']['SITE_CUSTOM'], 'synthetic-value')
                self.assertEqual(plan['native_validation']['native_semantics'], '26.06-26.09')
                self.assertEqual(cm.revalidate_before_install(source, target, audit)['plan_id'], plan['plan_id'])

    def test_skipped_empty_mapping_blocks_review(self):
        original = {'config/a.env': {'PIN': 'legacy'}}
        rules = {'copied_environment_variables': {'a': {'a': {'PIN': {'PIN': {'legacy': ''}}}}}}
        with self.assertRaisesRegex(cm.MigrationError, 'skips an empty-value mapping'):
            cm.plan_model(original, {}, rules, native_semantics='26.06-26.09')


class PreparationOrderTests(unittest.TestCase):
    def test_blocked_preflight_never_downloads_images(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            with (
                patch.object(sys, 'argv', ['fleet.py', 'prepare-host', '--release', '26.08.0', '--cache', str(cache)]),
                patch.object(os, 'geteuid', return_value=1000),
                patch.object(fleet.app, 'detect_profile', return_value='malcolm'),
                patch.object(fleet.app, 'detect_current_version', return_value=('26.06.1', 'test')),
                patch.object(fleet.release, 'resolve', return_value=('26.08.0', {})),
                patch.object(fleet, 'prepare_application_files') as zip_files,
                patch.object(fleet, 'preflight_host_compose', side_effect=fleet.app.Abort('Unreviewed migration')),
                patch.object(fleet, 'prepare_images') as images,
                self.assertRaisesRegex(fleet.app.Abort, 'Configuration and Compose preflight: Unreviewed migration'),
            ):
                fleet.main()
            directory = cache / '26.08.0/malcolm'
            zip_files.assert_called_once_with(directory, None)
            images.assert_not_called()
            state = rs.read(directory)
            self.assertEqual(state['state'], 'BLOCKED')
            self.assertIn('Unreviewed migration', state['error'])
            self.assertFalse(state['verified'])

    def test_prepared_review_is_rechecked_after_image_verification(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            directory = cache / '26.08.0/malcolm'
            archive = rs.files(directory, '26.08.0', 'malcolm')[0]
            actions = []

            def preflight(*args, reuse_review=False, **kwargs):
                actions.append('recheck' if reuse_review else 'review')

            with (
                patch.object(sys, 'argv', ['fleet.py', 'prepare-host', '--release', '26.08.0', '--cache', str(cache)]),
                patch.object(os, 'geteuid', return_value=1000),
                patch.object(fleet.app, 'detect_profile', return_value='malcolm'),
                patch.object(fleet.app, 'detect_current_version', return_value=('26.06.1', 'test')),
                patch.object(fleet.release, 'resolve', return_value=('26.08.0', {})),
                patch.object(fleet, 'prepare_application_files', side_effect=lambda *a: actions.append('ZIP')),
                patch.object(fleet, 'preflight_host_compose', side_effect=preflight),
                patch.object(fleet, 'prepare_images', side_effect=lambda *a: (archive, 'digest')),
                patch.object(fleet.app, 'verify_manifest', side_effect=lambda *a: actions.append('image checksum')),
                patch.object(
                    fleet.app, 'validate_image_archive', side_effect=lambda *a: actions.append('Docker archive')
                ),
                patch.object(rs, 'ready', side_effect=lambda *a: actions.append('ready')),
                redirect_stdout(io.StringIO()),
            ):
                fleet.main()
            self.assertEqual(actions, ['ZIP', 'review', 'image checksum', 'Docker archive', 'recheck', 'ready'])
