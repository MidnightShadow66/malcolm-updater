import sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import release_status as rs


class ReleaseState(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.v = '26.08.0'
        self.d = self.root / self.v / 'hedgehog'
        self.d.mkdir(parents=True)
        self.patch = patch.object(rs, 'cache_root', return_value=self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def stage(self):
        for p in rs.files(self.d, self.v, 'hedgehog'):
            p.write_bytes(b'fixture')
        rs.update(self.d, 'VERIFYING', reset=True)
        rs.ready(self.d, self.v, 'hedgehog')

    def test_ready_persistent(self):
        self.stage()
        self.assertTrue(rs.is_ready(self.d, self.v, 'hedgehog'))
        self.assertEqual(rs.inventory()[0]['state'], 'READY TO INSTALL')

    def test_deleted(self):
        self.stage()
        rs.files(self.d, self.v, 'hedgehog')[0].unlink()
        self.assertFalse(rs.is_ready(self.d, self.v, 'hedgehog'))
        self.assertEqual(rs.inventory()[0]['state'], 'NOT VERIFIED')

    def test_changed(self):
        self.stage()
        rs.files(self.d, self.v, 'hedgehog')[1].write_bytes(b'changed')
        self.assertFalse(rs.is_ready(self.d, self.v, 'hedgehog'))

    def test_legacy(self):
        self.assertEqual(rs.inventory()[0]['state'], 'NOT VERIFIED')

    def test_interrupted(self):
        rs.update(self.d, 'COMPRESSING', reset=True, done=23, total=23)
        self.assertEqual(rs.inventory()[0]['state'], 'INTERRUPTED')
        self.assertEqual(rs.inventory(True)[0]['state'], 'COMPRESSING')

    def test_failure(self):
        self.stage()
        rs.update(self.d, 'FAILED', error='test', verified=False)
        self.assertFalse(rs.is_ready(self.d, self.v, 'hedgehog'))

    def test_progress(self):
        rs.update(self.d, 'COMPRESSING', reset=True, done=23, total=23, rate=1024)
        row = rs.inventory(True)[0]
        self.assertEqual(row['done'], 23)
        self.assertEqual(row['rate'], 1024)
