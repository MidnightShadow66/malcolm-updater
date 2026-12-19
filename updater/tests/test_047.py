"""Regression tests for registry fallback; no live Docker/GHCR needed."""

import hashlib, io, json, sys, tempfile, tarfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import release, fleet, registry_builder as rb
from test_046 import record


class FallbackTests(unittest.TestCase):
    def test_missing_assets_fallback_only_online(self):
        for v in ('26.08.0', '26.07.1', '26.06.1', '26.06.0', '26.05.2', '26.04.1', '25.12.1'):
            for profile in ('malcolm', 'hedgehog'):
                with patch.object(release, 'metadata', return_value=(v, record(v, []))):
                    self.assertEqual(
                        list(release.resolve(v, profile, allow_registry=True)[1]), [f'malcolm-{v}-docker_install.zip']
                    )
                    with self.assertRaises(ValueError):
                        release.resolve(v, profile, Path('/offline'), allow_registry=True)

    def test_ambiguous_not_fallback(self):
        v = '26.09.0'
        raw = record(v, [f'malcolm-{v}_images.tar.xz', f'malcolm-{v}_images.tar.xz.01'])
        with patch.object(release, 'metadata', return_value=(v, raw)):
            with self.assertRaises(ValueError):
                release.resolve(v, 'malcolm', allow_registry=True)

    def test_fleet_generated_plan_and_manifest(self):
        v = '26.08.0'
        zipname = f'malcolm-{v}-docker_install.zip'
        data = b'zip'
        entry = dict(size=3, sha256=hashlib.sha256(data).hexdigest())
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / zipname).write_bytes(data)
            name = f'hedgehog_{v}_images.tar.xz'
            built = dict(size=3, sha256=hashlib.sha256(b'img').hexdigest(), source='ghcr-local')
            with patch.object(fleet, 'TARGET', v), patch.object(fleet, 'ASSETS', {zipname: entry}), patch.object(
                rb, 'build', return_value=(name, built)
            ), patch(
                'shutil.disk_usage', return_value=__import__('shutil')._ntuple_diskusage(100 * rb.GIB, 0, 100 * rb.GIB)
            ):
                path, sha = fleet.prepare(p, 'hedgehog', None)
                self.assertEqual(path.name, name)
                self.assertEqual(fleet.parts('hedgehog'), [name])
                self.assertIn(sha, (p / 'SHA256SUMS').read_text())

    def test_registry_platform_and_digest(self):
        ref = 'ghcr.io/idaholab/malcolm/zeek:26.08.0'

        def pack(o):
            raw = json.dumps(o).encode()
            return o, raw, {'Docker-Content-Digest': rb.digest(raw)}

        config = pack({'os': 'linux', 'architecture': 'amd64'})
        manifest = pack(
            {'config': {'digest': rb.digest(config[1])}, 'layers': [{'digest': 'sha256:' + 'f' * 64, 'size': 123}]}
        )
        index = pack(
            {
                'manifests': [
                    {'platform': {'os': 'linux', 'architecture': 'arm64'}, 'digest': 'sha256:' + 'a' * 64},
                    {'platform': {'os': 'linux', 'architecture': 'amd64'}, 'digest': rb.digest(manifest[1])},
                ]
            }
        )
        with patch.object(rb, 'json_response', side_effect=[({'token': 'x'}, b'', {}), index, manifest, config]):
            item = rb.resolve_image(ref, '26.08.0')
            self.assertTrue(item['pinned'].endswith(rb.digest(manifest[1])))
            self.assertEqual(item['config'], rb.digest(config[1]))
        with patch.object(rb, 'json_response', side_effect=[({'token': 'x'}, b'', {}), index, pack({'wrong': True})]):
            with self.assertRaises(ValueError):
                rb.resolve_image(ref, '26.08.0')

    def test_wrong_registry_or_version(self):
        for ref in (
            'evil.example/image:26.08.0',
            'ghcr.io/idaholab/malcolm/zeek:latest',
            'ghcr.io/idaholab/malcolm/zeek:26.09.0',
        ):
            with self.assertRaises(ValueError):
                rb.resolve_image(ref, '26.08.0')

    def test_saved_manifest_binding(self):
        ref = 'ghcr.io/idaholab/malcolm/zeek:26.08.0'
        cfg = b'{"architecture":"amd64"}'
        d = rb.digest(cfg)
        name = d[7:] + '.json'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'test.tar.xz'
            with tarfile.open(path, 'w:xz') as tar:
                for n, data in (
                    (name, cfg),
                    ('manifest.json', json.dumps([{'Config': name, 'RepoTags': [ref], 'Layers': []}]).encode()),
                ):
                    m = tarfile.TarInfo(n)
                    m.size = len(data)
                    tar.addfile(m, io.BytesIO(data))
            rb.verify_saved_archive(path, [{'ref': ref, 'config': d}])
            with self.assertRaises(ValueError):
                rb.verify_saved_archive(path, [{'ref': ref, 'config': 'sha256:' + 'a' * 64}])

    def test_capacity_gate(self):
        import shutil

        with patch.object(shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(10, 9, 1)):
            with self.assertRaises(ValueError):
                rb.require_space([Path('/tmp')], 2)


if __name__ == '__main__':
    unittest.main()
