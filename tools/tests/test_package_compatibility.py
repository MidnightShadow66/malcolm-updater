"""Packaging invariants that do not require a Docker daemon or an ELF fixture."""

import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'package-compatibility.py'
spec = importlib.util.spec_from_file_location('compatibility_packager', SCRIPT)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class CompatibilityPackagingTests(unittest.TestCase):
    def test_digest_argument_cannot_select_an_unreviewed_baseline(self):
        with self.assertRaisesRegex(ValueError, 'reviewed 0.5.7'):
            builder.verified_baseline(Path('absent.tar.gz'), '0' * 64)

    def test_checksum_inventory_must_cover_every_member(self):
        files = {'one': b'one', 'SHA256SUMS': (builder.sha256(b'one') + '  one\n').encode()}
        builder.verify_checksums(files)
        files['unlisted'] = b'content'
        with self.assertRaisesRegex(ValueError, 'complete package'):
            builder.verify_checksums(files)

    def test_modified_baseline_member_fails_hash_validation(self):
        files = {'one': b'altered', 'SHA256SUMS': (builder.sha256(b'original') + '  one\n').encode()}
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            builder.verify_checksums(files)

    def test_link_and_duplicate_members_are_rejected_without_extraction(self):
        for variant in ('link', 'duplicate', 'traversal'):
            with self.subTest(variant=variant):
                stream = io.BytesIO()
                with tarfile.open(fileobj=stream, mode='w') as archive:
                    member = tarfile.TarInfo('../outside' if variant == 'traversal' else 'source')
                    if variant == 'link':
                        member.type = tarfile.SYMTYPE
                        member.linkname = '/outside'
                    archive.addfile(member)
                    if variant == 'duplicate':
                        archive.addfile(member)
                with self.assertRaises(ValueError):
                    builder.read_tar(stream.getvalue())

    def test_retag_does_not_change_config_or_layer_bytes(self):
        # Placeholder bytes suffice here: the production caller verifies the
        # baseline and fixed digests before this serialization-only function.
        config, layer = b'config bytes', b'layer bytes'
        archive = builder.read_tar(builder.image_archive(config, layer, '0.7.6'))
        self.assertEqual(archive[builder.CONFIG_SHA256 + '.json'], config)
        self.assertEqual(archive[builder.LAYER_SHA256 + '/layer.tar'], layer)
        self.assertEqual(json.loads(archive['manifest.json'])[0]['RepoTags'], ['malcolm-updater:0.7.6-local'])

    def test_source_inventory_excludes_caches_but_rejects_binaries_and_links(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'code.py').write_text('pass\n')
            (root / '__pycache__').mkdir()
            (root / '__pycache__/code.pyc').write_bytes(b'\x00')
            self.assertEqual([p.name for p in builder.source_files(root)], ['code.py'])
            (root / 'copied-agent').write_bytes(b'\x7fELF\x00')
            with self.assertRaisesRegex(ValueError, 'Binary artifact'):
                builder.source_files(root)
            (root / 'copied-agent').unlink()
            (root / 'shortcut').symlink_to(root / 'code.py')
            with self.assertRaisesRegex(ValueError, 'symlink'):
                builder.source_files(root)

    def test_source_package_is_independent_of_mtime_and_owner_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'source'
            root.mkdir()
            code = root / 'run.sh'
            code.write_text('#!/bin/sh\nexit 0\n')
            code.chmod(0o755)
            one, two = Path(temporary) / 'one.tar.gz', Path(temporary) / 'two.tar.gz'
            builder.deterministic_tar(root, [code], one)
            os.utime(code, (10000000, 20000000))
            builder.deterministic_tar(root, [code], two)
            self.assertEqual(one.read_bytes(), two.read_bytes())
            with tarfile.open(one) as archive:
                member = archive.getmember('run.sh')
                self.assertEqual((member.uid, member.gid, member.mode, member.mtime), (0, 0, 0o755, 0))

    @unittest.skipUnless(shutil.which('tar'), 'requires the target Linux tar utility')
    def test_explicit_directories_restore_public_code_permissions_with_private_umask(self):
        with tempfile.TemporaryDirectory() as temporary:
            scratch = Path(temporary)
            root = scratch / 'source'
            (root / 'scripts/catalog').mkdir(parents=True, mode=0o700)
            code = root / 'scripts/catalog/release.py'
            code.write_text('pass\n')
            code.chmod(0o644)
            archive = scratch / 'package.tar.gz'
            builder.deterministic_tar(root, [code], archive)
            with tarfile.open(archive) as packaged:
                members = packaged.getmembers()
                self.assertEqual(
                    [member.name for member in members], ['scripts', 'scripts/catalog', 'scripts/catalog/release.py']
                )
                for member in members[:2]:
                    self.assertTrue(member.isdir())
                    self.assertEqual((member.uid, member.gid, member.mode, member.mtime), (0, 0, 0o755, 0))
                # Directory records do not become checksum inventory entries.
                self.assertEqual(builder.read_tar(archive.read_bytes()), {'scripts/catalog/release.py': b'pass\n'})
            for existing in (False, True):
                with self.subTest(existing_private_directories=existing):
                    target = scratch / ('existing' if existing else 'fresh')
                    target.mkdir()
                    if existing:
                        (target / 'scripts').mkdir(mode=0o700)
                        (target / 'scripts/catalog').mkdir(mode=0o700)
                    subprocess.run(
                        ['tar', '--no-same-owner', '-xpf', str(archive), '-C', str(target)],
                        check=True,
                        capture_output=True,
                        umask=0o077,
                    )
                    for directory in ('scripts', 'scripts/catalog'):
                        self.assertEqual((target / directory).stat().st_mode & 0o777, 0o755)
                    self.assertEqual((target / 'scripts/catalog/release.py').stat().st_mode & 0o777, 0o644)
                    self.assertEqual((target / 'scripts/catalog/release.py').read_bytes(), b'pass\n')


if __name__ == '__main__':
    unittest.main()
