"""Focused regression tests; no Docker daemon or live GitHub access required."""

import hashlib
import io
import json
import lzma
import math
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / 'scripts'))
import application as app
import fleet
import release
import storage_config
import storage_web
import webserver


def asset(name, data=b'x'):
    return dict(name=name, size=len(data), digest='sha256:' + hashlib.sha256(data).hexdigest())


def record(v, names):
    return dict(tag_name='v' + v, assets=[asset(f'malcolm-{v}-docker_install.zip')] + [asset(n) for n in names])


class ReleaseTests(unittest.TestCase):
    def test_embedded_actual_2610(self):
        raw = json.loads((BASE / 'references/release-26.10.0.json').read_text())
        for profile, count in [('malcolm', 4), ('hedgehog', 2)]:
            with patch.object(release, 'metadata', return_value=('26.10.0', raw)):
                v, assets = release.resolve('26.10.0', profile)
                self.assertEqual(v, '26.10.0')
                names = [n for n in assets if release.is_image(n, profile)]
                self.assertEqual(len(names), count)
                self.assertTrue(all('arm64' not in n for n in names))

    def test_2609_both_profiles(self):
        v = '26.09.0'
        names = [
            f'{profile}-{v}_images.tar.xz.{i:02}'
            for profile, n in [('malcolm', 4), ('hedgehog', 2)]
            for i in range(1, n + 1)
        ]
        names += ['malcolm-26.09.0_images.arm64.tar.xz.01', 'malcolm-26.09.0_images.tar.xz.sha']
        with patch.object(release, 'metadata', return_value=(v, record(v, names))):
            for profile, count in [('malcolm', 4), ('hedgehog', 2)]:
                _, assets = release.resolve(v, profile)
                with patch.object(fleet, 'ASSETS', assets):
                    self.assertEqual(len(fleet.parts(profile)), count)
        self.assertEqual(release.distribution_name('hedgehog-26.09.0_images.tar.xz'), 'hedgehog_26.09.0_images.tar.xz')

    def test_legacy_hedgehog_alias(self):
        v = '26.08.0'
        name = f'malcolm-{v}_hedgehog_images.tar.xz'
        with patch.object(release, 'metadata', return_value=(v, record(v, [name]))):
            _, assets = release.resolve(v, 'hedgehog')
            self.assertIn(name, assets)
            self.assertNotIn(name, [n for n in assets if release.is_image(n, 'malcolm')])
        self.assertEqual(release.distribution_name(name), 'hedgehog_26.08.0_images.tar.xz')

    def test_incomplete_and_ambiguous_rejected(self):
        v = '26.09.0'
        prefix = f'malcolm-{v}_images.tar.xz'
        for names in ([prefix + '.02'], [prefix, prefix + '.01'], [prefix, 'malcolm_20261101_abc_images.tar.xz']):
            with patch.object(release, 'metadata', return_value=(v, record(v, names))):
                with self.assertRaises(ValueError):
                    release.resolve(v, 'malcolm')

    def test_numeric_sort(self):
        v = '26.09.0'
        prefix = f'malcolm-{v}_images.tar.xz'
        with patch.object(
            release, 'metadata', return_value=(v, record(v, [prefix + '.' + str(i) for i in range(1, 13)]))
        ):
            _, assets = release.resolve(v, 'malcolm')
            with patch.object(fleet, 'ASSETS', assets):
                self.assertEqual([int(n.rsplit('.', 1)[1]) for n in fleet.parts('malcolm')], list(range(1, 13)))

    def test_sha_missing_rejected(self):
        v = '26.09.0'
        raw = record(v, [f'malcolm-{v}_images.tar.xz'])
        raw['assets'][-1]['digest'] = None
        with patch.object(release, 'metadata', return_value=(v, raw)):
            with self.assertRaises(ValueError):
                release.resolve(v, 'malcolm')

    def test_join_and_integrity(self):
        names = ['first', 'second']
        blobs = [b'abc', b'def']
        assets = {n: {'size': len(b), 'sha256': hashlib.sha256(b).hexdigest()} for n, b in zip(names, blobs)}
        with patch.object(fleet, 'ASSETS', assets):
            self.assertEqual(
                fleet.verify_joined(io.BytesIO(b'abcdef'), None, names), hashlib.sha256(b'abcdef').hexdigest()
            )
            for bad in (b'abzdef', b'abcd', b'abcdefg'):
                with self.assertRaises(ValueError):
                    fleet.verify_joined(io.BytesIO(bad), None, names)


class ComposeTests(unittest.TestCase):
    def test_legacy_updater_mounts_migrated_to_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'current'
            work = Path(tmp) / 'work'
            new = work / 'extract' / 'Malcolm'
            baseline = work / 'baseline'
            for p in (root, new, baseline):
                p.mkdir(parents=True)
            base = 'services:\n  nginx-proxy:\n    image: ghcr.io/idaholab/malcolm/nginx-proxy:26.06.1\n    volumes:\n    - /old:/old\n  other:\n    image: sample\n'
            mounts = '    # malcolm-updater HTTPS route\n    - /var/lib/malcolm-updater/web/nginx.conf:/etc/nginx/nginx.conf:ro\n    - /run/malcolm-updater-proxy:/run/malcolm-updater-proxy:ro\n'
            name = 'docker-compose.yml'
            (baseline / name).write_text(base)
            (root / name).write_text(base.replace('    volumes:\n', '    volumes:\n' + mounts))
            target = base.replace('26.06.1', '26.10.0').replace('/old:/old', '/new:/new')
            (new / name).write_text(target)
            app.check_compose_upgrade(root, new, '26.10.0')
            from proxy_install import managed_mounts, without_managed, NEW, OLD
            from compose_merge import load, equal

            result = (new / name).read_text()
            self.assertTrue(managed_mounts(result))
            self.assertIn(NEW, result)
            self.assertNotIn(OLD, result)
            self.assertTrue(equal(load(without_managed(result)), load(target)))
            self.assertIn('26.06.1', (root / name).read_text())

    def test_conflict_does_not_modify_live_compose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'current'
            work = Path(tmp) / 'work'
            new = work / 'extract' / 'Malcolm'
            baseline = work / 'baseline'
            for p in (root, new, baseline):
                p.mkdir(parents=True)
            name = 'docker-compose.yml'
            (baseline / name).write_text('services:\n  test:\n    command: base\n')
            local = 'services:\n  test:\n    command: local\n'
            (root / name).write_text(local)
            (new / name).write_text('services:\n  test:\n    command: upstream\n')
            with self.assertRaises(app.Abort):
                app.check_compose_upgrade(root, new, '26.10.0')
            self.assertEqual((root / name).read_text(), local)


class StorageTests(unittest.TestCase):
    def test_missing_mount_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / 'storage.json'
            conf.write_text(json.dumps(dict(cache_root=tmp + '/releases', required_mount=tmp)))
            with patch.object(storage_config, 'CONFIG', conf):
                with self.assertRaises(ValueError):
                    storage_config.settings()

    def test_cache_inventory_deduplicates_hardlinks_and_excludes_backups(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = root / '26.09.0' / 'hedgehog'
            p.mkdir(parents=True)
            a = p / 'hedgehog-26.09.0_images.tar.xz'
            a.write_bytes(b'a' * 4096)
            (p / 'malcolm-26.09.0_hedgehog_images.tar.xz').hardlink_to(a)
            (p / 'pre-upgrade-config.tar.gz').write_bytes(b'safe')
            (p / 'hedgehog_20261101_bad_images.tar.xz').symlink_to('/etc/passwd')
            with patch.object(storage_web, 'cache_root', return_value=root):
                rows = storage_web.local_inventory()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['bytes'], a.stat().st_blocks * 512)
                self.assertEqual(len(storage_web.cache_files('26.09.0', 'hedgehog')), 2)

    def test_archive_removal_preserves_backup_and_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = root / '26.09.0' / 'malcolm'
            d.mkdir(parents=True)
            archive = d / 'malcolm-26.09.0_images.tar.xz'
            archive.write_bytes(b'archive')
            backup = d / 'pre-upgrade-config.tar.gz'
            backup.write_bytes(b'backup')
            link = d / 'malcolm_123_images.tar.xz'
            link.symlink_to(backup)
            with patch.object(storage_web, 'cache_root', return_value=root):
                self.assertEqual(storage_web.remove_cache_files('26.09.0', 'malcolm'), [archive.name])
            self.assertFalse(archive.exists())
            self.assertEqual(backup.read_bytes(), b'backup')
            self.assertTrue(link.is_symlink())

    def test_rollback_archive_protection(self):
        with (
            patch.object(storage_web, 'local_call', return_value=[]),
            patch.object(storage_web, 'archive_protection', return_value={('26.10.0', 'malcolm'): 'Rollback package'}),
        ):
            with self.assertRaises(ValueError):
                storage_web.delete(dict(version='26.10.0', profile='malcolm'))

    def test_active_archive_is_removable_while_active_and_rollback_images_are_protected(self):
        cache = [
            dict(kind='cache', version='26.08.0', profile='malcolm'),
            dict(kind='cache', version='26.07.0', profile='malcolm'),
        ]
        image_list = (
            'ghcr.io/idaholab/malcolm/arkime:26.08.0\tsha256:active\n'
            'ghcr.io/idaholab/malcolm/arkime:26.06.1\tsha256:rollback\n'
        )
        with (
            patch.object(app, 'detect_current_version', return_value=('26.08.0', None)),
            patch.object(storage_web, 'catalog_inventory', return_value=[]),
            patch.object(
                storage_web.subprocess,
                'check_output',
                side_effect=[image_list, 'container', '[{"Image":"sha256:active"}]'],
            ),
        ):
            self.assertEqual(storage_web.archive_protection(cache), {('26.07.0', 'malcolm'): 'Rollback package'})
            images = {row['version']: row['protected'] for row in storage_web.image_rows()}
        self.assertEqual(images, {'26.08.0': 'Images used by a container', '26.06.1': 'Rollback-images'})
        with (
            patch.object(storage_web, 'local_call', side_effect=[cache, ['archive.tar.xz']]) as command,
            patch.object(storage_web, 'archive_protection', return_value={}),
            patch.object(storage_web, 'cache_root', return_value=Path('/')),
            patch.object(storage_web, 'audit', side_effect=lambda event: event),
        ):
            result = storage_web.delete(dict(kind='cache', version='26.08.0', profile='malcolm'))
        self.assertEqual(command.call_args.args, ('delete', '26.08.0', 'malcolm'))
        self.assertEqual(result['files'], ['archive.tar.xz'])

    def test_runtime_preflight_blocks_before_stop(self):
        gib = 1024**3
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'archive.tar.xz'
            p.write_bytes(lzma.compress(b'test'))
            with patch.object(
                shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(100 * gib, 70 * gib, 30 * gib)
            ):
                with self.assertRaises(app.Abort):
                    app.runtime_preflight(p, tmp, 'malcolm', Path(tmp))
            with patch.object(
                shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(200 * gib, 70 * gib, 130 * gib)
            ):
                paths, reserve = app.runtime_preflight(p, tmp, 'malcolm', Path(tmp))
                self.assertEqual(reserve, 20 * gib)
                self.assertIn(Path(tmp), paths)


class AuthTests(unittest.TestCase):
    def test_session_unlimited(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            salt = b'x' * 16
            pw = 'test-password-long'
            (p / 'account.json').write_text(
                json.dumps(dict(salt=salt.hex(), hash=hashlib.scrypt(pw.encode(), salt=salt, n=16384, r=8, p=1).hex()))
            )
            with (
                patch.object(webserver, 'STATE', p),
                patch.object(webserver, 'sessions', {}),
                patch.object(webserver, 'attempts', []),
            ):
                token = webserver.login('updater-admin', pw)
                self.assertIsNotNone(token)
                self.assertTrue(math.isinf(webserver.sessions[token]))
                self.assertIsNone(webserver.login('updater-admin', 'bad'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
