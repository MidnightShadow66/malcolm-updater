"""0.7.11: one self-extracting installer for Malcolm and Hedgehog (install-run.sh.in).

Only the paths that stop before anything is installed are exercised here (the test may run as root);
role detection was checked by hand with a stub package, see docs/updater/TEST-REPORT.md.
"""

import hashlib
import io
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

TEMPLATE = Path(__file__).resolve().parents[1] / "install-run.sh.in"


def build(folder, version="9.9.9"):
    """A self-extracting file from the template around a tiny package with matching SHA256SUMS."""
    files = {"VERSION": f"{version}\n".encode(), "install.sh": b"#!/bin/sh\nexit 9\n"}
    files["SHA256SUMS"] = "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n" for n, d in files.items()).encode()
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    package = data.getvalue()
    header = TEMPLATE.read_text().replace("@SHA256@", hashlib.sha256(package).hexdigest()).replace("@VERSION@", version)
    run = Path(folder) / "t.run"
    run.write_bytes(header.encode() + package)
    return run


class InstallRunTests(unittest.TestCase):
    def test_verify_only_checks_the_embedded_package(self):
        with tempfile.TemporaryDirectory() as name:
            run = build(name)
            out = subprocess.run(["bash", run, "--verify-only"], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("Malcolm Updater 9.9.9 package verified.", out.stdout)
            damaged = bytearray(run.read_bytes())
            damaged[-40] ^= 1
            run.write_bytes(bytes(damaged))
            self.assertNotEqual(subprocess.run(["bash", run, "--verify-only"], capture_output=True).returncode, 0)

    def test_unknown_or_incomplete_options_are_refused(self):
        with tempfile.TemporaryDirectory() as name:
            run = build(name)
            for args in (["--bogus"], ["--join"], ["--ntp"], ["--root"]):
                out = subprocess.run(["bash", run, *args], capture_output=True, text=True)
                self.assertEqual(out.returncode, 2, args)
                self.assertIn("--join PROFILE", out.stderr)
            missing = subprocess.run(["bash", run, "--join", "/nonexistent/profile.json"], capture_output=True)
            self.assertNotEqual(missing.returncode, 0)

    def test_template_has_only_the_two_placeholders(self):
        text = TEMPLATE.read_text()
        self.assertTrue(text.endswith("__MALCOLM_UPDATER_ARCHIVE__\n"))
        self.assertEqual(sorted(set(__import__("re").findall(r"@[A-Z0-9]+@", text))), ["@SHA256@", "@VERSION@"])
        self.assertNotIn("/var/backups", text)  # no backup on upgrade


if __name__ == "__main__":
    unittest.main()
