"""0.7 management chain with a real temporary PKI: code → enrollment → firewall rules → policies."""

import base64
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import access  # noqa: E402
import onboard  # noqa: E402
import release_web  # noqa: E402
import settings_web  # noqa: E402
import setup  # noqa: E402
import transfer_policy  # noqa: E402
from agent_wire import encode  # noqa: E402


def openssl(*args, data=None):
    return subprocess.run(["openssl", *args], input=data, capture_output=True, check=True).stdout


class ManagementChainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        state = Path(self.tmp.name)
        host = state / "host"
        for sub in (
            "private",
            "tls",
            "sensors",
            "receipts",
            "catalog/agents",
            "catalog/enrollment",
            "catalog/policies",
        ):
            (host / sub).mkdir(parents=True)
        pki = host / "private"
        setup.key(pki / "ca.key", "EC")
        setup.write(
            pki / "ca.pem", openssl("req", "-new", "-x509", "-key", pki / "ca.key", "-subj", "/CN=CA", "-days", "2")
        )
        setup.write(host / "tls/ca.pem", (pki / "ca.pem").read_bytes())
        setup.key(pki / "release.key", "ED25519")
        self.patches = [
            patch.object(setup, "STATE", state),
            patch.object(onboard, "HOST", host),
            patch.object(onboard, "PENDING", host / "receipts/pending"),
            patch.object(access, "HOST", host),
            patch.object(settings_web, "CATALOG", host / "catalog"),
            patch.object(settings_web, "SETTINGS", host / "catalog/settings.json"),
            patch.object(setup.os, "uname", return_value=SimpleNamespace(nodename="malcolm01", machine="x86_64")),
        ]
        for p in self.patches:
            p.start()
        self.host = host
        key = state / "sensor.key"
        setup.key(key, "EC")
        self.csr = openssl("req", "-new", "-key", key, "-subj", "/CN=hh-river-02").decode()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def code(self, **extra):
        record = dict(sensor="hh-river-02", csr=self.csr, server="malcolm01", address="192.0.2.5",
                      sensor_address="198.51.100.22", nonce="3" * 32, expires=int(time.time()) + 3600)  # fmt: skip
        record.update(extra)
        raw = encode(record)
        return "HH2." + base64.urlsafe_b64encode(raw).decode(), raw

    def test_preview_enroll_with_nat_address_and_firewall_rules(self):
        code, raw = self.code()
        preview = onboard.preview(code)
        self.assertEqual((preview["sensor"], preview["sensor_address"]), ("hh-river-02", "198.51.100.22"))
        result = onboard.approve(code, allow_from="203.0.113.14")
        self.assertEqual(result, {"sensor": "hh-river-02", "address": "203.0.113.14"})
        agents = list((self.host / "catalog/agents").glob("*.json"))
        self.assertEqual(json.loads(agents[0].read_text())["address"], "203.0.113.14")
        response = json.loads(next((self.host / "catalog/enrollment").glob("*.json")).read_text())
        self.assertIn("BEGIN CERTIFICATE", response["cert"])
        # The firewall follows the enrolled sensor: one 8448 rule, and no NTP rule even though Malcolm serves time.
        with patch.object(access, "addresses", return_value={"hh-river-02": ("f" * 64, "203.0.113.14")}):
            rules = access.desired()
        self.assertEqual(rules, [dict(proto="tcp", port=8448, src="203.0.113.14", label="sensor:hh-river-02")])

    def test_window_adds_networks_and_announced_request_can_be_approved(self):
        settings_web._store(dict(settings_web.load(), enrollment_networks=["198.51.100.0/24"]))
        settings_web.set_window(True)
        with patch.object(access, "addresses", return_value={}):
            self.assertEqual(
                access.desired(), [dict(proto="tcp", port=8448, src="198.51.100.0/24", label="window:198-51-100-0-24")]
            )
        code, raw = self.code()
        import hashlib

        request_id = hashlib.sha256(raw).hexdigest()
        pending = self.host / "receipts/pending"
        pending.mkdir()
        (pending / (request_id + ".json")).write_text(
            json.dumps(dict(raw_hex=raw.hex(), sensor="hh-river-02", observed="198.51.100.99", claimed="198.51.100.22",
                            verification="1234 · 5678", at=int(time.time())))  # fmt: skip
        )
        self.assertEqual(onboard.pending()[0]["observed"], "198.51.100.99")
        self.assertEqual(onboard.approve_pending(request_id)["address"], "198.51.100.99")
        self.assertEqual(onboard.pending(), [])
        settings_web.set_window(False)
        with patch.object(access, "addresses", return_value={}):
            self.assertEqual(access.desired(), [])

    def test_profiles_and_assignment(self):
        custom = dict(transfer_policy.ALWAYS, mb_month=8000, billing_day=15)
        self.assertIn("Remote site", settings_web.save_profile("Remote site", custom))
        settings_web.assign(["a" * 64], {"profile": "Remote site"})
        stored = json.loads((self.host / "catalog/policies" / ("a" * 64 + ".json")).read_text())
        self.assertEqual(stored, {"profile": "Remote site"})
        self.assertEqual(transfer_policy.effective(stored, settings_web.profiles())["mb_month"], 8000)
        with self.assertRaisesRegex(ValueError, "still follow"):
            settings_web.delete_profile("Remote site")
        with self.assertRaises(ValueError):
            settings_web.save_profile("../evil", custom)

    def test_saving_the_uplink_leaves_time_settings_alone(self):
        # 0.7.2 re-applied NTP on every save, so a time problem blocked saving the uplink.
        calls = []

        def helper(op, timeout=10, **args):
            calls.append(op)
            if op == "ntp-status":
                return dict(timezone="UTC", synchronized=False, servers=[], ntpsec="inactive", peers=[])
            if op == "fw-status":
                return dict(active=True, rules=[], blocked={}, iface="ens18", address="192.0.2.5")
            if op == "link-speed":
                return dict(iface="ens18", kbit=1_000_000)
            return {}

        with patch.object(settings_web, "priv_call", helper):
            self.assertEqual(settings_web.load()["share_pct"], 50)
            values = settings_web.save(
                dict(
                    share_pct=50, link_mode="port", max_transfers=32, ntp_servers=[], ntp_replace=False, timezone="UTC"
                )
            )
        self.assertNotIn("ntp-apply", calls)
        self.assertNotIn("tz-set", calls)
        self.assertEqual((values["share_pct"], values["link_kbit"], values["max_transfers"]), (50, 1_000_000, 32))

    def test_builtin_profiles_override_and_reset(self):
        found = settings_web.profiles()
        self.assertEqual(list(found)[:3], ["Always", "4G/5G", "Satellite"])
        self.assertEqual((found["4G/5G"]["capacity_kbit"], found["Satellite"]["capacity_kbit"]), (150_000, 100_000))
        # The sender knows the built-ins without any file on disk.
        self.assertEqual(transfer_policy.effective({"profile": "Satellite"}, {})["capacity_kbit"], 100_000)
        changed = dict(transfer_policy.BUILTIN["4G/5G"], mb_month=20000)
        settings_web.save_profile("4G/5G", changed)
        self.assertTrue((self.host / "catalog/profiles/4G%2F5G.json").is_file())  # '/' never reaches the path
        self.assertEqual(settings_web.profiles()["4G/5G"]["mb_month"], 20000)
        settings_web.delete_profile("4G/5G")  # reset to the built-in default
        self.assertEqual(settings_web.profiles()["4G/5G"]["mb_month"], 0)
        with self.assertRaisesRegex(ValueError, "built-in"):
            settings_web.delete_profile("Always")

    def test_disk_check_blocks_download_and_install_when_reported_too_small(self):
        fp = "e" * 64
        (self.host / "receipts" / (fp + ".agent.json")).write_text(
            json.dumps(dict(version="26.06.1", at=0, disk=dict(state_free=3 * 2**30, docker_free=12 * 2**30)))
        )
        manifest = dict(size=2 * 2**30, filename="hedgehog_26.09.0_images.tar.xz")  # not in the catalogue here
        with patch.object(release_web.menu, "HOST", self.host), patch.object(release_web.menu, "CATALOG", self.host):
            self.assertRegex(release_web.disk_problem(fp, "m", manifest, "release-grant"), "needs 7.0 GiB")
            self.assertRegex(release_web.disk_problem(fp, "m", manifest, "release-install"), "needs 22.0 GiB")
            self.assertIsNone(release_web.disk_problem("0" * 64, "m", manifest, "release-install"))  # unknown: allowed

    def test_install_check_uses_the_installer_estimate(self):
        # 0.7.9 in the test environment: the UI asked max(8, 6x archive) + 10 = 22.8 GiB and approved the installation; the
        # installer also counts 3x the unpacked size and stopped at 28.2 GiB with 26.9 GiB free.
        import application

        fp, mid = "f" * 64, "a" * 64
        archive = self.host / "releases" / mid / "hedgehog_26.09.0_images.tar.xz"
        archive.parent.mkdir(parents=True)
        archive.write_bytes(b"x")
        unpacked = int((28.2 - 10) / 3 * 2**30)
        xz = "totals\t1\t1\t1\t%d\t1\n" % unpacked
        (self.host / "receipts" / (fp + ".agent.json")).write_text(
            json.dumps(dict(at=0, disk=dict(state_free=40 * 2**30, docker_free=int(26.9 * 2**30))))
        )
        manifest = dict(size=int(2.14 * 2**30), filename=archive.name)
        with patch.object(release_web.menu, "HOST", self.host), patch.object(
            release_web.menu, "CATALOG", self.host
        ), patch.object(application.subprocess, "check_output", return_value=xz):
            self.assertEqual(
                release_web.disk_problem(fp, mid, manifest, "release-install"),
                "needs 28.2 GiB free for Docker images, has 26.9 GiB",
            )
            self.assertEqual(release_web.requirements(mid, manifest)["install"], 10 * 2**30 + 3 * unpacked)


if __name__ == "__main__":
    unittest.main()
