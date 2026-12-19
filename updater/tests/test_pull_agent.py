"""Regression tests for the enrollment and installation protocol."""

import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_wire as wire
import onboard
import policy_server as server
import sensor_agent


class PullProtocolTests(unittest.TestCase):
    def test_registration_code_binds_csr_to_server_and_expiry(self):
        import enrollment_code

        with tempfile.TemporaryDirectory() as name:
            key = Path(name) / "key"
            subprocess.run(
                ["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-out", key],
                check=True,
            )
            csr = subprocess.check_output(["openssl", "req", "-new", "-key", key, "-subj", "/CN=sensor01"]).decode()
        item = dict(
            sensor="sensor01",
            csr=csr,
            server="malcolm01",
            address="192.0.2.1",
            nonce="1" * 32,
            expires=int(time.time()) + 600,
        )
        for prefix, record in (("HH1.", item), ("HH2.", dict(item, sensor_address="192.0.2.50"))):
            raw = wire.encode(record)
            code = prefix + base64.urlsafe_b64encode(raw).decode()
            self.assertEqual(enrollment_code.decode(code), (hashlib.sha256(raw).hexdigest(), raw, record))
            with patch.object(enrollment_code.time, "time", return_value=item["expires"]), self.assertRaises(
                ValueError
            ):
                enrollment_code.decode(code)
        number = enrollment_code.verification(csr)
        self.assertRegex(number, r"^[0-9]{4} · [0-9]{4}$")
        self.assertEqual(number, enrollment_code.verification(csr))  # stable for the same key

    def test_signature_is_checked(self):
        with tempfile.TemporaryDirectory() as name:
            key = Path(name) / "key"
            subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", key], check=True)
            public = subprocess.check_output(["openssl", "pkey", "-in", key, "-pubout", "-outform", "DER"])[-32:].hex()
            envelope = wire.envelope({"test": 1}, key)
            self.assertEqual(wire.unseal(envelope, public)[1], {"test": 1})
            fields = json.loads(envelope)
            fields["manifest_hex"] = wire.encode({"test": 2}).hex()
            with self.assertRaisesRegex(ValueError, "Signature verification failed"):
                wire.unseal(wire.encode(fields), public)

    def test_revocation_and_one_time_start(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            fp, mid = "a" * 64, "b" * 64
            for directory in ("installation-decisions", "agents", "approvals", "receipts/locks"):
                (root / directory).mkdir(parents=True)
            job = dict(
                id="1" * 32,
                fingerprint=fp,
                manifest=mid,
                sensor="sensor01",
                sha256="c" * 64,
                target="26.10.0",
                expires=int(time.time()) + 600,
            )
            path = root / "installation-decisions" / f"{fp}-{mid}.job"
            path.write_bytes(wire.encode(dict(manifest_hex=wire.encode(job).hex())))
            (root / "agents" / (fp + ".json")).touch()
            grant = {"sensor": "sensor01", "manifest": mid}
            approval = root / "approvals" / (fp + ".json")
            req = dict(operation="install_start", id=job["id"])
            with patch.object(server, "ROOT", root), patch.object(server, "RECEIPTS", root / "receipts"), patch.object(
                server, "frame"
            ) as frame:
                server.serve_install(None, fp, req, grant, mid)
                frame.assert_called_with(None, b"")
                approval.write_bytes(wire.encode(grant))
                server.serve_install(None, fp, req, grant, mid)
                frame.assert_called_with(None, b"start")
                server.serve_install(None, fp, req, grant, mid)
                frame.assert_called_with(None, b"")
                approval.unlink()
                server.serve_install(
                    None, fp, dict(operation="install_result", id=job["id"], result="installed"), None, mid
                )
                frame.assert_called_with(None, b"ok")
                self.assertTrue((root / "receipts" / f"{fp}-{mid}.installed.json").is_file())

    def test_failed_installation_reports_the_installer_reason(self):
        # 0.7.9 showed "Failed · see the sensor journal"; the reason was only in the Hedgehog journal.
        observed = [
            "STOP: Insufficient runtime storage at /var/lib/docker; stack remains running.",
            "/var/lib/docker: 26.9 GiB free, estimated requirement 28.2 GiB (including reserve)",
        ]
        reason = "Not enough free space at /var/lib/docker: needs 28.2 GiB, has 26.9 GiB"
        self.assertEqual(sensor_agent.failure_reason(observed), reason)
        self.assertEqual(sensor_agent.failure_reason(["STOP: Compose validation failed"]), "Compose validation failed")
        self.assertEqual(sensor_agent.failure_reason([]), "installer exited with an error")
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            state = root / "install-result.json"
            record = dict(id="1" * 32, manifest="b" * 64, result="failed")
            script = "import sys; print(%r); print(%r); sys.exit(1)" % tuple(observed)
            with self.assertRaises(subprocess.CalledProcessError), patch("sys.stdout"):
                sensor_agent.run_installer([sys.executable, "-c", script], record, state)
            self.assertEqual(json.loads(state.read_text())["reason"], reason)
            # Malcolm keeps the reason with the result and shows it instead of "Review sensor journal".
            fp, mid = "a" * 64, "b" * 64
            (root / "receipts/locks").mkdir(parents=True)
            (root / "installation-decisions").mkdir()
            (root / "agents").mkdir()
            (root / "agents" / (fp + ".json")).touch()
            job = dict(
                id="1" * 32,
                fingerprint=fp,
                manifest=mid,
                sensor="s1",
                sha256="c" * 64,
                target="26.09.0",
                expires=int(time.time()) + 600,
            )
            (root / "installation-decisions" / f"{fp}-{mid}.job").write_bytes(
                wire.encode(dict(manifest_hex=wire.encode(job).hex()))
            )
            (root / "receipts" / f"{fp}-{mid}.job.json").write_text(json.dumps(dict(id=job["id"], result="started")))
            with patch.object(server, "ROOT", root), patch.object(server, "RECEIPTS", root / "receipts"), patch.object(
                server, "frame"
            ) as frame:
                server.serve_install(
                    None, fp, dict(operation="install_result", **json.loads(state.read_text())), None, mid
                )
                frame.assert_called_with(None, b"ok")
            stored = json.loads((root / "receipts" / f"{fp}-{mid}.job.json").read_text())
            self.assertEqual((stored["result"], stored["reason"]), ("failed", reason))

    def test_zip_resume_reuses_verified_output(self):
        with tempfile.TemporaryDirectory() as name:
            destination = Path(name) / "source.zip"
            data = b"x" * wire.BLOCK + b"last"
            job = dict(
                id="1" * 32,
                manifest="b" * 64,
                zips={"26.08.0": {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}},
            )
            with patch.object(sensor_agent, "exchange", side_effect=[data[: wire.BLOCK], b"", b"last"]) as exchange:
                self.assertFalse(sensor_agent.download_zip({}, job, "26.08.0", destination))
                self.assertTrue(sensor_agent.download_zip({}, job, "26.08.0", destination))
                self.assertTrue(sensor_agent.download_zip({}, job, "26.08.0", destination))
                self.assertEqual([call.args[1]["index"] for call in exchange.call_args_list], [0, 1, 1])
