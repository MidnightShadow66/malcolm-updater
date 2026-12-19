"""Compression configuration, real XZ streaming, verification and API authorization."""

import io
import json
import lzma
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tarfile
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / 'scripts'))
import compression as c
import release_status as rs
import webserver


class CompressionTests(unittest.TestCase):
    def test_presets(self):
        with patch.object(c, 'resources', return_value=(8, 16384)):
            for profile, level, workers in [('fast', 3, 6), ('balanced', 6, 4), ('maximum', 9, 6)]:
                cfg = c.effective(dict(c.DEFAULT, profile=profile))
                self.assertEqual((cfg['level'], cfg['threads'], cfg['memory_mib']), (level, workers, 4096))

    def test_custom_resource_bounds(self):
        with patch.object(c, 'resources', return_value=(4, 512)):
            cfg = c.effective(dict(profile='custom', level=2, threads=64, memory_mib=8192))
            self.assertEqual((cfg['threads'], cfg['memory_mib']), (4, 256))
        with patch.object(c, 'resources', return_value=(1, 1024)):
            self.assertEqual(c.effective(c.DEFAULT)['threads'], 1)

    def test_validation(self):
        for bad in [
            dict(c.DEFAULT, profile='invalid'),
            dict(c.DEFAULT, level=10),
            dict(c.DEFAULT, threads=-1),
            dict(c.DEFAULT, memory_mib=63),
            dict(c.DEFAULT, threads=True),
            dict(c.DEFAULT, extra=1),
        ]:
            with self.assertRaises(ValueError):
                c.validate(bad)
        with self.assertRaises(ValueError):
            c.command(dict(level=3, threads=2, memory_mib=10))

    def test_config_persistence_by_owner_and_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'web'
            state.mkdir(mode=0o700)  # created by install-web.sh, owned by the installation user
            legacy = Path(tmp) / 'legacy.json'
            legacy.write_text(json.dumps(dict(profile='balanced', level=6, threads=0, memory_mib=0)))
            legacy.chmod(0o644)
            with patch.object(c, 'CONFIG', state / 'compression.json'), patch.object(c, 'LEGACY', legacy):
                self.assertEqual(c.settings()['profile'], 'balanced')  # 0.6.x location until the first save
                value = dict(profile='custom', level=2, threads=4, memory_mib=512)
                c.save_settings(value)
                self.assertEqual(c.settings(), value)
                self.assertEqual(c.CONFIG.stat().st_mode & 0o777, 0o644)
                c.CONFIG.chmod(0o666)
                with self.assertRaises(ValueError):
                    c.settings()
                state.chmod(0o777)
                with self.assertRaises(ValueError):
                    c.save_settings(value)

    def test_no_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(c, 'CONFIG', Path(tmp) / 'settings.json'):
            Path(tmp).chmod(0o755)
            target = Path(tmp) / 'target'
            target.write_text('{}')
            c.CONFIG.symlink_to(target)
            with self.assertRaises(ValueError):
                c.settings()
            with self.assertRaises(ValueError):
                c.save_settings(c.DEFAULT)
            self.assertEqual(target.read_text(), '{}')

    def test_xz_environment_sanitized(self):
        with patch.dict(os.environ, {'XZ_OPT': '--bad', 'XZ_DEFAULTS': '--bad'}):
            self.assertNotIn('XZ_OPT', c.clean_env())
            self.assertNotIn('XZ_DEFAULTS', c.clean_env())

    def test_real_stream_roundtrip(self):
        data = b'network-monitoring-fixture\n' * 200000
        out = io.BytesIO()
        reports = []
        sizes = []
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'input'
            p.write_bytes(data)
            c.stream(
                ['cat', str(p)],
                out,
                dict(profile='fast', level=3, threads=2, memory_mib=256),
                reports.append,
                sizes.append,
            )
            self.assertEqual(lzma.decompress(out.getvalue()), data)
            m = reports[-1]
            self.assertEqual(m['input_bytes'], len(data))
            self.assertEqual(m['archive_bytes'], len(out.getvalue()))
            self.assertEqual(sum(sizes), len(out.getvalue()))
            xz = Path(tmp) / 'archive.tar.xz'
            xz.write_bytes(out.getvalue())
            with c.decoded(xz) as stream:
                self.assertEqual(stream.read(), data)
            subprocess.run(c.decode_args(xz, True), check=True, env=c.clean_env())

    def test_producer_failure_and_capacity_failure(self):
        cfg = dict(profile='fast', level=3, threads=2, memory_mib=256)
        with self.assertRaisesRegex(ValueError, 'input failed'):
            c.stream(['sh', '-c', 'printf partial; exit 2'], io.BytesIO(), cfg, lambda m: None, lambda n: None)

        def full(n):
            raise OSError('disk reserve')

        with self.assertRaisesRegex(OSError, 'disk reserve'):
            c.stream(['printf', 'test'], io.BytesIO(), cfg, lambda m: None, full)

    def test_corrupted_xz_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            xz = Path(tmp) / 'archive.tar.xz'
            xz.write_bytes(lzma.compress(b'test')[:-6])
            with self.assertRaises(ValueError):
                with c.decoded(xz) as stream:
                    stream.read()

    def test_full_archive_integrity(self):
        import application as app

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'valid.tar.xz'
            with tarfile.open(path, 'w:xz') as tar:
                data = b'[]'
                m = tarfile.TarInfo('manifest.json')
                m.size = len(data)
                tar.addfile(m, io.BytesIO(data))
            app.validate_image_archive(path)
            path.write_bytes(path.read_bytes()[:-6])
            with self.assertRaises(app.Abort):
                app.validate_image_archive(path)

    def test_metrics_and_api(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(rs, 'cache_root', return_value=Path(tmp)):
            d = Path(tmp) / '26.08.0' / 'malcolm'
            d.mkdir(parents=True)
            rs.update(
                d, 'COMPRESSING', reset=True, input_rate=123, rate=45, compression_ratio=0.3, compression={'threads': 6}
            )
            row = rs.inventory(True)[0]
            self.assertEqual(row['compression']['input_rate'], 123)
            self.assertEqual(row['rate'], 45)
        self.assertIn('compression-settings', webserver.READ)
        self.assertIn('compression-save', webserver.WRITE)
        self.assertNotIn('compression-save', webserver.READ)


if __name__ == '__main__':
    unittest.main()
