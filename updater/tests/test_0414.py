"""Localization and fixed Compose container names; no Docker daemon required."""

import hashlib
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from ruamel.yaml import YAML

APP = Path(__file__).resolve().parents[1]
VERSION = (APP / 'VERSION').read_text().strip()
sys.path.insert(0, str(APP / 'scripts'))
import application
import host_runtime


class EnglishAndNames(unittest.TestCase):
    def test_primary_name_and_tag_in_both_profiles(self):
        for profile in ('malcolm', 'hedgehog'):
            data = YAML(typ='safe').load((APP / 'compose' / f'{profile}.yml').read_text())
            service = data['services']['updater']
            self.assertEqual(service['container_name'], 'malcolm-updater-1')
            self.assertEqual(service['image'], '${UPDATER_IMAGE:-malcolm-updater:' + VERSION + '-local}')

    def test_hedgehog_has_no_content_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = host_runtime.override(APP, Path(tmp), False)
            self.assertEqual(json.loads(output.read_text()), {'services': {}})

    def test_host_override_retains_primary_service_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(host_runtime.subprocess, 'run'), patch.object(
                host_runtime.subprocess, 'check_output', side_effect=lambda *a, **k: tmp if '-c' in a[0] else ''
            ):
                output = host_runtime.override(APP, Path(tmp), True)
            services = json.loads(output.read_text())['services']
            self.assertEqual(list(services), ['updater'])
            self.assertNotIn('container_name', services['updater'])

    @unittest.skipUnless((APP / "updater.tar").is_file(), "requires packaged image; run again after source build")
    def test_image_archive_tag_and_original_digests(self):
        with tarfile.open(APP / 'updater.tar') as archive:
            manifest = json.load(archive.extractfile('manifest.json'))[0]
            self.assertEqual(manifest['RepoTags'], ['malcolm-updater:' + VERSION + '-local'])
            config = archive.extractfile(manifest['Config']).read()
            layer = archive.extractfile(manifest['Layers'][0]).read()
            self.assertEqual('sha256:' + hashlib.sha256(config).hexdigest(), (APP / 'IMAGE-ID').read_text().strip())
            self.assertEqual('sha256:' + hashlib.sha256(layer).hexdigest(), (APP / 'LAYER-ID').read_text().strip())
            self.assertEqual(json.loads(config)['rootfs']['diff_ids'], [(APP / 'LAYER-ID').read_text().strip()])

    def test_english_integrity_selection(self):
        with patch.object(application, 'choose', side_effect=lambda title, items: items[0]):
            self.assertEqual(application.select_integrity_mode('ask'), 'full')
        with patch.object(application, 'choose', side_effect=lambda title, items: items[1]):
            self.assertEqual(application.select_integrity_mode('ask'), 'checksum')
        with patch.object(application, 'choose', side_effect=lambda title, items: items[2]), patch.object(
            application, 'confirm', return_value=False
        ):
            with self.assertRaisesRegex(application.Abort, 'not confirmed'):
                application.select_integrity_mode('ask')

    def test_english_integrity_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            application.record_integrity_decision(Path(tmp), 'full')
            self.assertIn('mode=full', (Path(tmp) / 'integrity-control.log').read_text())


if __name__ == '__main__':
    unittest.main()
