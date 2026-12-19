import io, json, os, subprocess, sys, tempfile, unittest, tarfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import cache_permissions, webserver


class CachePermissions(unittest.TestCase):
    @unittest.skipUnless(os.geteuid() == 0, 'root cache ownership repair requires root privileges')
    def test_root_owned_cache_repaired(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home'
            home.mkdir()
            try:
                os.chown(home, 12345, 12345)
            except PermissionError:
                self.skipTest('runtime does not permit changing ownership to the fixture UID')
            folder = home / '.cache/malcolm-updater/github'
            folder.mkdir(parents=True)
            (folder / 'metadata.json').write_text('{}')
            cache_permissions.repair(home, 12345, 12345)
            for path in (folder, folder.parent, folder / 'metadata.json'):
                self.assertEqual(path.stat().st_uid, 12345)
                self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_symlink_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home'
            home.mkdir()
            (home / '.cache').symlink_to(tmp)
            with self.assertRaises(OSError):
                cache_permissions.repair(home, os.geteuid(), os.getegid())


if __name__ == '__main__':
    unittest.main()
