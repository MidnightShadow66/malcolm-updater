"""0.7.14: a Hedgehog can join before its stack has ever run; Malcolm waits for a version."""

import json
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "scripts"))
import application as app  # noqa: E402
import install_jobs  # noqa: E402
import policy_server as server  # noqa: E402
import release_web  # noqa: E402
import sensor_agent  # noqa: E402


class StackNotRunningTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_configured_version_comes_from_the_compose_file(self):
        # a test Hedgehog: configured for 26.06.1, nothing started yet.
        images = "ghcr.io/idaholab/malcolm/arkime:26.06.1\nghcr.io/idaholab/malcolm/zeek:26.06.1\n"
        calls = []
        with patch.object(app, "detect_profile", return_value="hedgehog"), patch.object(
            app, "output", side_effect=lambda cmd, cwd=None: calls.append(cmd) or images
        ):
            self.assertEqual(app.configured_version(self.root), "26.06.1")
        # Like Malcolm's own scripts: only docker-compose.yml, never an override file (0.9.1).
        self.assertEqual(
            calls, [["docker", "compose", "--profile", "hedgehog", "-f", "docker-compose.yml", "config", "--images"]]
        )
        with self.assertRaises(app.Abort):
            app.from_images("")  # running containers: none, so the agent reports no version

    def test_sender_records_a_stopped_stack(self):
        fp = "a" * 64
        (self.root / "agents").mkdir()
        (self.root / "agents" / (fp + ".json")).touch()
        (self.root / "receipts").mkdir()
        sock = types.SimpleNamespace(getpeername=lambda: ("192.0.2.8", 50000))
        with patch.object(server, "ROOT", self.root), patch.object(
            server, "RECEIPTS", self.root / "receipts"
        ), patch.object(server, "frame") as frame:
            server.agent_status(sock, fp, dict(operation="agent_status", version=None, disk={}, clock=time.time()))
            frame.assert_called_with(sock, b"ok")
            self.assertIsNone(json.loads((self.root / "receipts" / (fp + ".agent.json")).read_text())["version"])
            for bad in ("", "latest", 26):
                with self.assertRaises((ValueError, TypeError)):
                    server.agent_status(sock, fp, dict(operation="agent_status", version=bad))

    def test_download_and_installation_wait_for_the_stack(self):
        fp = "b" * 64
        receipts = self.root / "receipts"
        receipts.mkdir()
        report = receipts / (fp + ".agent.json")
        report.write_text(json.dumps(dict(version=None, at=int(time.time()))))
        with patch.object(release_web.menu, "HOST", self.root):
            self.assertIn("stack is not running", release_web.stack_problem(fp))
            report.write_text(json.dumps(dict(version="26.08.0", at=int(time.time()))))
            self.assertIsNone(release_web.stack_problem(fp))
            report.unlink()
            self.assertIn("not reported yet", release_web.stack_problem(fp))  # 0.7.15: still joining
        report.write_text(json.dumps(dict(version=None, at=int(time.time()))))
        menu = types.SimpleNamespace(HOST=self.root, load=lambda p: json.loads(Path(p).read_text()))
        grant = dict(expires_unix=time.time() + 3600)
        with self.assertRaisesRegex(ValueError, "stack is not running"):
            install_jobs.publish_job(menu, "hh2", fp, "c" * 64, dict(version="26.09.0"), grant, "op")

    def test_agent_reports_no_version_once_and_asks_for_no_job(self):
        malcolm = self.root / "Malcolm"
        (malcolm / "config").mkdir(parents=True)
        (malcolm / "config/updater-client.env").write_text(
            "UPDATER_ADDRESS=192.0.2.5:8448\nUPDATER_SERVER_NAME=malcolm\nSIGNING_PUBLIC_KEY_HEX=00\n"
        )
        (self.root / "tls").mkdir()
        (self.root / "tls/ca.pem").write_text("ca")
        (self.root / "private").mkdir()
        sent = []

        def exchange(profile, value, *args, **kwargs):
            sent.append(value)
            return b"ok" if value["operation"] == "agent_status" else b""  # no job waiting

        running = {"value": None}

        def detect(root):
            if running["value"] is None:
                raise app.Abort("Cannot determine a single running Malcolm version")
            return running["value"], "running Compose containers"

        with patch.object(sensor_agent, "ROOT", malcolm), patch.object(
            sensor_agent, "TLS", self.root / "tls"
        ), patch.object(sensor_agent, "PRIVATE", self.root / "private"), patch.object(
            sensor_agent, "keep_ntp"
        ), patch.object(
            sensor_agent, "disk_report", return_value={}
        ), patch.object(
            sensor_agent, "exchange", side_effect=exchange
        ), patch.object(
            app, "detect_current_version", side_effect=detect
        ), patch(
            "builtins.print"
        ) as printed:
            sensor_agent.cycle()
            sensor_agent.cycle()
            self.assertEqual([v["operation"] for v in sent], ["agent_status", "agent_status"])
            self.assertTrue(all(v["version"] is None for v in sent))
            self.assertEqual(printed.call_count, 1)  # one journal line, not one per cycle
            running["value"] = "26.06.1"
            sent.clear()
            sensor_agent.cycle()
            self.assertEqual(sent[0]["version"], "26.06.1")
            self.assertEqual(sent[1], dict(operation="install_job"))
            self.assertFalse((self.root / "private" / "stack-stopped").exists())
            self.assertEqual(printed.call_count, 2)


if __name__ == "__main__":
    unittest.main()
