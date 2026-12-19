"""0.7.17: 4 MiB chunks for new releases, one connection per poll, pauses as waiting."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "scripts"))


class ChunkSizeTests(unittest.TestCase):
    def test_new_releases_use_4_mib_chunks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "hedgehog_26.10.0_images.tar.xz"
            archive.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
            subprocess.run(
                ["openssl", "genpkey", "-algorithm", "ED25519", "-out", root / "sign.key"],
                check=True,
                capture_output=True,
            )
            release = subprocess.check_output(
                [sys.executable, APP / "scripts/catalog.py", "--root", root / "catalog", "package", "--archive", archive,
                 "--expected-sha256", hashlib.sha256(archive.read_bytes()).hexdigest(), "--key", root / "sign.key",
                 "--product", "hedgehog", "--architecture", "amd64", "--version", "26.10.0"],
                text=True,
            ).strip()  # fmt: skip
            envelope = json.loads((root / "catalog/releases" / release / "envelope.json").read_text())
            manifest = json.loads(bytes.fromhex(envelope["manifest_hex"]))
            self.assertEqual((manifest["chunk_bytes"], len(manifest["chunks"])), (4194304, 2))

    def test_prepare_hedgehog_release_takes_the_default(self):
        # Prepare Hedgehog Release runs catalog.py package without --chunk-bytes.
        self.assertNotIn("--chunk-bytes", (APP / "scripts/staging-menu.py").read_text())


class WindowTests(unittest.TestCase):
    def test_next_window_start(self):
        import datetime as dt
        import transfer_policy as policy

        zone = dt.timezone(dt.timedelta(hours=1))
        now = dt.datetime(2026, 12, 10, 18, 30, tzinfo=zone)  # a Thursday
        window = dict(type="download", days=[3], start="22:00", end="06:00", rate=0, unit="kbit", mb=0)
        install = dict(window, type="install", start="19:00")
        pol = dict(windows=[install, window])
        self.assertEqual(policy.next_window_start(pol, "download", now), now.replace(hour=22, minute=0))
        later = now.replace(hour=23)  # inside tonight's window: next week's Thursday is the next start
        self.assertEqual(
            policy.next_window_start(pol, "download", later), dt.datetime(2026, 12, 17, 22, 0, tzinfo=zone)
        )
        self.assertIsNone(policy.next_window_start(dict(windows=[install]), "download", now))


class SenderTests(unittest.TestCase):
    def setUp(self):
        import policy_server

        self.server = policy_server

    def test_paced_blocks_arrive_well_within_the_read_timeout(self):
        for kbit in (0, 1, 2, 3, 16, 32, 64, 10000):
            size = self.server.block_bytes(kbit)
            self.assertTrue(512 <= size <= 8192)
            if kbit:
                self.assertLessEqual(size * 8 / (1000 * kbit), 4.1, kbit)  # seconds per block; timeout 20 s
        self.assertEqual(self.server.block_bytes(0), 8192)  # unpaced

    def test_pause_reply_by_protocol(self):
        sent = []
        sock = type("Sock", (), {"sendall": lambda self, data: sent.append(data)})()
        self.server.CONN.v2 = False
        self.server.pause(sock, "window", 99999)
        self.assertEqual(b"".join(sent), b"\0\0\0\0")  # protocol 1: the empty reply
        sent.clear()
        self.server.CONN.v2 = True
        self.server.pause(sock, "window", 99999)
        body = b"".join(sent)
        self.assertEqual(body[4:5], self.server.PAUSE)
        self.assertEqual(json.loads(body[5:]), {"reason": "window", "retry_after": 3600})
        sent.clear()
        self.server.frame(sock, b"staged")
        self.assertEqual(b"".join(sent), b"\0\0\0\x07\0staged")


if __name__ == "__main__":
    unittest.main()
