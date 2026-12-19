"""The operator-reviewed plan must survive Prepare -> Install unchanged."""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'scripts'))
import application as app
import audit_review as ar
import config_migration as cm
import fleet
import release_status as rs
import runtime_validation as rv

FIXTURES = APP / 'tests/fixtures/upstream'


class PreparedWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.live, self.target = self.base / 'live', self.base / 'target'
        self.directory = self.base / '26.10.0/malcolm'
        self.directory.mkdir(parents=True)
        for root, release in ((self.live, 'v26.08.0'), (self.target, 'v26.10.0')):
            (root / 'config').mkdir(parents=True)
            (root / 'scripts').mkdir()
            for name in ('control.py', 'malcolm_common.py', 'malcolm_utils.py'):
                shutil.copy2(FIXTURES / release / 'scripts' / name, root / 'scripts' / name)
        original = b'SECRET=legacy\n'
        (self.live / 'config/example.env').write_bytes(original)
        (self.live / 'config/example.env.example').write_bytes(original)
        (self.live / 'config/env-var-actions.yml').write_text('{}')
        (self.target / 'config/example.env.example').write_bytes(b'SECRET=\n')
        (self.target / 'config/env-var-actions.yml').write_text(
            json.dumps(
                {'copied_environment_variables': {'example': {'example': {'SECRET': {'SECRET': {'legacy': ''}}}}}}
            )
        )
        self.backup = self.directory / 'pre-upgrade-config-test.tar.gz'
        with tarfile.open(self.backup, 'w:gz') as archive:
            item = tarfile.TarInfo('config/example.env')
            item.size = len(original)
            archive.addfile(item, io.BytesIO(original))
        self.audit = self.directory / 'config-audit-test'
        with redirect_stdout(io.StringIO()):
            self.state = cm.prepare(
                self.backup,
                self.target,
                self.audit,
                self.live,
                source_version='26.08.0',
                target_version='26.10.0',
                profile='malcolm',
            )
        self.reference = dict(
            schema=2,
            target='26.10.0',
            source='26.08.0',
            profile='malcolm',
            root=str(self.live),
            plan_id=self.state['plan_id'],
            audit=self.audit.name,
            backup=self.backup.name,
        )
        (self.directory / 'migration-review.json').write_text(json.dumps(self.reference))
        for path in rs.files(self.directory, '26.10.0', 'malcolm'):
            path.write_text('{}')
        (self.directory / 'release-plan.json').write_text(json.dumps({'version': '26.10.0', 'assets': {}}))
        rs.ready(self.directory, '26.10.0', 'malcolm')

    def test_native_generated_plan_matches_review_export_contract(self):
        with patch.object(ar, 'cache_root', return_value=self.base):
            result = ar.bundle('26.10.0', 'plan')
        self.assertEqual(len(result['files']), 2)
        self.assertNotIn('SECRET=legacy', json.dumps(result))

    def test_original_configuration_drift_invalidates_readiness(self):
        self.assertTrue(rs.is_ready(self.directory, '26.10.0', 'malcolm'))
        (self.live / 'config/example.env').write_text('SECRET=custom-change\n')
        self.assertFalse(rs.is_ready(self.directory, '26.10.0', 'malcolm'))

    def test_review_pointer_change_invalidates_readiness(self):
        self.reference['plan_id'] = 'f' * 64
        (self.directory / 'migration-review.json').write_text(json.dumps(self.reference))
        self.assertFalse(rs.is_ready(self.directory, '26.10.0', 'malcolm'))

    def test_new_compose_override_invalidates_readiness(self):
        (self.live / 'docker-compose.override.yml').write_text('services: {}\n')
        self.assertFalse(rs.is_ready(self.directory, '26.10.0', 'malcolm'))

    def test_private_plan_change_invalidates_readiness(self):
        path = self.audit / 'migration-expectations.json'
        path.write_text(path.read_text().replace('legacy', 'changed'))
        self.assertFalse(rs.is_ready(self.directory, '26.10.0', 'malcolm'))

    def test_host_installs_cached_plan_without_resolve_download_or_replan(self):
        original_reference = (self.directory / 'migration-review.json').read_bytes()
        with (
            patch.object(fleet.app, 'detect_current_version', return_value=('26.08.0', 'test')),
            patch.object(fleet, 'preflight_host_compose') as preflight,
            patch.object(fleet, 'local') as install,
            patch.object(fleet.release, 'resolve') as resolve,
            patch.object(fleet, 'prepare') as download,
            patch.object(fleet.app, 'prepare_configuration_review') as replan,
        ):
            fleet.install_prepared_host(self.directory, self.live, '26.10.0')
        preflight.assert_called_once_with(self.directory, self.live, '26.08.0', '26.10.0', reuse_review=True)
        install.assert_called_once_with(self.directory, self.live, 'malcolm')
        resolve.assert_not_called()
        download.assert_not_called()
        replan.assert_not_called()
        self.assertEqual((self.directory / 'migration-review.json').read_bytes(), original_reference)

    def test_host_blocks_configuration_drift_before_any_installation(self):
        (self.live / 'config/example.env').write_text('SECRET=changed-after-review\n')
        with patch.object(fleet, 'local') as install, patch.object(fleet, 'preflight_host_compose') as preflight:
            with self.assertRaisesRegex(ValueError, 'configuration plan changed'):
                fleet.install_prepared_host(self.directory, self.live, '26.10.0')
        install.assert_not_called()
        preflight.assert_not_called()

    def test_core_reuses_bound_plan_instead_of_regenerating_it(self):
        before = (self.directory / 'migration-review.json').read_bytes()
        with patch.object(app, 'prepare_configuration_review') as replan:
            backup, audit, state = app.prepared_configuration_review(
                self.live, self.target, self.directory, '26.08.0', '26.10.0', 'malcolm'
            )
        replan.assert_not_called()
        self.assertEqual(state['plan_id'], self.state['plan_id'])
        self.assertEqual((backup, audit), (self.backup, self.audit))
        self.assertEqual((self.directory / 'migration-review.json').read_bytes(), before)

    def test_core_stale_plan_fails_without_replacing_reference(self):
        before = (self.directory / 'migration-review.json').read_bytes()
        (self.live / 'config/example.env').write_text('SECRET=changed\n')
        with patch.object(app, 'prepare_configuration_review') as replan:
            with self.assertRaises(app.Abort):
                app.prepared_configuration_review(
                    self.live, self.target, self.directory, '26.08.0', '26.10.0', 'malcolm'
                )
        replan.assert_not_called()
        self.assertEqual((self.directory / 'migration-review.json').read_bytes(), before)

    def recovery_fixture(self, *, legacy=True):
        recovered = self.directory / 'config-audit-recovery-test'
        with redirect_stdout(io.StringIO()):
            state = cm.prepare(
                self.backup,
                self.target,
                recovered,
                self.live,
                source_version='26.08.0',
                target_version='26.10.0',
                profile='malcolm',
                recovery=True,
            )
        reference = {**self.reference, 'audit': recovered.name, 'plan_id': state['plan_id']}
        (self.directory / 'configuration-recovery.json').write_text(json.dumps(reference))
        if legacy:
            old = self.directory / 'config-audit-legacy'
            old.mkdir()
            (old / 'migration-expectations.json').write_text(json.dumps({'schema': 1}))
            (self.directory / 'migration-review.json').unlink()
            record = {'target': '26.10.0', 'profile': 'malcolm', 'audit': str(old), 'backup': str(self.backup)}
        else:
            record = {**self.reference, 'migration_verified': True}
        (self.directory / 'installation-report.json').write_text(json.dumps(record))
        return recovered, state

    def test_explicit_recovery_checkpoint_replaces_only_legacy_context(self):
        recovered, state = self.recovery_fixture()
        _, selected, _, loaded = rv.configuration_context(self.directory, 'malcolm', '26.10.0', root=self.live)
        self.assertEqual(selected, recovered)
        self.assertEqual(loaded['plan_id'], state['plan_id'])
        self.assertEqual(loaded['verification_scope'], 'configuration-only-recovery')

    def test_tampered_new_plan_cannot_fall_back_to_recovery(self):
        self.recovery_fixture(legacy=False)
        path = self.audit / 'migration-expectations.json'
        path.write_text(path.read_text().replace('legacy', 'changed'))
        with self.assertRaisesRegex(ValueError, 'integrity check'):
            rv.configuration_context(self.directory, 'malcolm', '26.10.0', root=self.live)

    def test_recovery_checkpoint_cannot_rebind_another_root(self):
        self.recovery_fixture()
        with self.assertRaisesRegex(ValueError, 'does not match this installation'):
            rv.configuration_context(self.directory, 'malcolm', '26.10.0', root=self.base / 'other')

    def test_legacy_recovery_is_visible_but_never_retryable(self):
        recovered, _ = self.recovery_fixture()
        rs.update(self.directory, 'FAILED', verified=False)
        with (
            patch.object(ar, 'cache_root', return_value=self.base),
            patch.object(rs, 'cache_root', return_value=self.base),
        ):
            self.assertEqual(ar.bundle('26.10.0')['audit'], recovered.name)
            row = rs.inventory()[0]
        self.assertTrue(row['review'])
        self.assertTrue(row['configuration'])
        self.assertTrue(row['recovery'])
        self.assertFalse(row['retry'])
        self.assertFalse(row['ready'])


class RemoteSupportTests(unittest.TestCase):
    def test_all_migration_and_verification_dependencies_are_shipped(self):
        names = {path.name for path in fleet.support_files()}
        self.assertTrue(
            {
                'application.py',
                'config_migration.py',
                'migration_native.py',
                'runtime_validation.py',
                'audit_review.py',
                'compose_merge.py',
                'lifecycle.py',
                'proxy_install.py',
            }.issubset(names)
        )
