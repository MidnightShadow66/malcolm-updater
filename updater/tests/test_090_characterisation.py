"""Characterisation tests (0.9.0, part C): pin the current behaviour of security boundaries before clean-up.

Root helper over a real Unix socket, the firewall allow-list, signature checks and the uninstaller's steps.
"""

import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "scripts"))
import access  # noqa: E402
import agent_wire  # noqa: E402
import overview  # noqa: E402
import privhelper  # noqa: E402
import settings_web  # noqa: E402
import uninstall  # noqa: E402


def ed25519_key(folder):
    key = folder / "release.key"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", key], check=True, capture_output=True)
    der = subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-outform", "DER"], check=True, capture_output=True)
    return key, der.stdout[-32:].hex()


class RootHelperSocketTests(unittest.TestCase):
    """privhelper.serve: peer credentials, one JSON request per connection, every failure answered."""

    def serve(self, uid, role="malcolm"):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        path = Path(scratch.name) / "priv.sock"
        config = dict(role=role, user="malcolm", iface="ens18", address="192.0.2.5")
        user = types.SimpleNamespace(pw_uid=uid, pw_gid=os.getegid())
        for target, name, value in (
            (privhelper, "HELPER_SOCKET", path),
            (privhelper, "load_config", lambda: config),
            (privhelper.pwd, "getpwnam", lambda name: user),
            (privhelper.os, "chown", lambda *args: None),  # to root:group needs root
            (privhelper.os, "umask", lambda mask: 0o022),  # process-wide; the socket mode comes from chmod
            (privhelper.ntp, "REQUEST", privhelper.ntp.REQUEST),  # serve() confines it; restored afterwards
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        threading.Thread(target=privhelper.serve, daemon=True).start()
        for _ in range(200):  # bind() creates the socket just before chmod and listen()
            if path.exists() and path.stat().st_mode & 0o777 == 0o660:
                break
            time.sleep(0.01)
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o660")
        return path

    def ask(self, path, payload):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            for _ in range(100):  # listen() follows chmod
                try:
                    conn.connect(str(path))
                    break
                except ConnectionRefusedError:
                    time.sleep(0.01)
            conn.sendall(payload)
            conn.shutdown(socket.SHUT_WR)
            return json.loads(conn.makefile("rb").read())

    def test_installation_user_is_served_and_errors_are_answered(self):
        path = self.serve(uid=os.geteuid())
        with patch.object(privhelper.shaping, "link_speed", return_value=1000000):
            self.assertEqual(self.ask(path, b'{"op": "link-speed"}\n'), dict(iface="ens18", kbit=1000000))
        self.assertEqual(self.ask(path, b'{"op": "rm -rf /"}\n'), dict(error="Unknown operation"))
        self.assertIn("error", self.ask(path, b"not json\n"))
        # The helper is still serving after the failures.
        self.assertEqual(self.ask(path, b'{"op": "nope"}\n'), dict(error="Unknown operation"))

    def test_other_callers_are_refused(self):
        if os.geteuid() == 0:
            self.skipTest("root is always allowed")
        path = self.serve(uid=os.geteuid() + 1)
        # Refused before the request is read (a caller that already sent data may see a reset instead).
        self.assertEqual(self.ask(path, b""), dict(error="Caller not allowed"))

    def test_a_non_socket_path_is_not_replaced(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        path = Path(scratch.name) / "priv.sock"
        path.write_text("keep")
        user = types.SimpleNamespace(pw_uid=os.geteuid(), pw_gid=os.getegid())
        with patch.object(privhelper, "HELPER_SOCKET", path), patch.object(
            privhelper, "load_config", lambda: dict(role="malcolm", user="malcolm")
        ), patch.object(privhelper.pwd, "getpwnam", lambda name: user), patch.object(
            privhelper.ntp, "REQUEST", privhelper.ntp.REQUEST
        ), patch.object(
            privhelper.os, "umask", lambda mask: 0o022
        ):
            with self.assertRaisesRegex(ValueError, "non-socket"):
                privhelper.serve()
        self.assertEqual(path.read_text(), "keep")

    def test_configuration_must_be_root_owned(self):
        if os.geteuid() == 0:
            self.skipTest("a root-owned file is accepted")
        with tempfile.NamedTemporaryFile("w", suffix=".json") as config:
            json.dump(dict(role="malcolm"), config)
            config.flush()
            with patch.object(privhelper, "CONFIG", Path(config.name)):
                with self.assertRaisesRegex(ValueError, "root-owned"):
                    privhelper.load_config()


class RootHelperOperationTests(unittest.TestCase):
    MALCOLM = dict(role="malcolm", iface="ens18", address="192.0.2.5")

    def test_a_hedgehog_helper_only_does_time(self):
        hedgehog = dict(self.MALCOLM, role="hedgehog")
        for op in ("fw-apply", "fw-status", "tc-apply", "tc-remove", "link-speed"):
            with self.assertRaisesRegex(ValueError, "not available on a Hedgehog"):
                privhelper.handle(dict(op=op, rules=[]), hedgehog)

    def test_arguments_are_validated_per_operation(self):
        with self.assertRaisesRegex(ValueError, "Invalid rule list"):
            privhelper.handle(dict(op="fw-apply", rules=[{}] * 2001), self.MALCOLM)
        with self.assertRaisesRegex(ValueError, "Invalid rule list"):
            privhelper.handle(dict(op="fw-apply", rules="all"), self.MALCOLM)
        with self.assertRaisesRegex(ValueError, "Invalid NTP request"):
            privhelper.handle(dict(op="ntp-apply", servers="pool", replace=False), self.MALCOLM)
        with self.assertRaisesRegex(ValueError, "Invalid NTP request"):
            privhelper.handle(dict(op="ntp-apply", servers=[], replace="yes"), self.MALCOLM)
        with patch.object(privhelper.shaping, "link_speed", return_value=None):
            with self.assertRaisesRegex(ValueError, "Link speed unknown"):
                privhelper.handle(dict(op="tc-apply", ceil_kbit=1000), self.MALCOLM)

    def test_interface_and_address_come_from_the_configuration_not_the_request(self):
        with patch.object(privhelper.firewall, "reconcile", return_value="ok") as reconcile:
            privhelper.handle(dict(op="fw-apply", rules=[], iface="eth9", address="0.0.0.0"), self.MALCOLM)
        reconcile.assert_called_once_with([], "ens18", "192.0.2.5")


class FirewallAllowListTests(unittest.TestCase):
    """access.desired: which sources may reach TCP 8448 and UDP 123."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.host = Path(scratch.name)
        for sub in ("sensors", "catalog/agents", "receipts"):
            (self.host / sub).mkdir(parents=True)
        for name, address, where in (("hh1", "192.0.2.6", "catalog/agents"), ("hh2", "192.0.2.7", "receipts")):
            (self.host / "sensors" / (name + ".pem")).write_text("")
            suffix = ".json" if where == "catalog/agents" else ".agent.json"
            (self.host / where / (name + "-fp" + suffix)).write_text(json.dumps(dict(address=address)))
        (self.host / "sensors/hh3.pem").write_text("")  # no known address
        for target, name, value in (
            (access, "HOST", self.host),
            (overview.menu, "fingerprint", lambda cert: cert.stem + "-fp"),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def desired(self, networks=()):
        window = dict(open=bool(networks), networks=list(networks))
        with patch.object(settings_web, "window", return_value=window):
            return access.desired()

    def test_one_rule_per_known_address_and_nothing_for_unknown(self):
        self.assertEqual(
            self.desired(),
            [
                dict(proto="tcp", port=8448, src="192.0.2.6", label="sensor:hh1"),
                dict(proto="tcp", port=8448, src="192.0.2.7", label="sensor:hh2"),
            ],
        )

    def test_enrollment_window_and_no_ntp_rules(self):
        # NTP needs no rule per sensor: Malcolm's firewall already allows UDP 123.
        rules = self.desired(networks=["203.0.113.0/24"])
        self.assertIn(dict(proto="tcp", port=8448, src="203.0.113.0/24", label="window:203-0-113-0-24"), rules)
        self.assertEqual({rule["proto"] for rule in rules}, {"tcp"})
        self.assertEqual(len(rules), 3)

    def test_an_unreadable_sensor_folder_leaves_the_firewall_unchanged(self):
        (self.host / "sensors").chmod(0)
        self.addCleanup((self.host / "sensors").chmod, 0o700)
        if os.access(self.host / "sensors", os.R_OK):
            self.skipTest("root reads any folder")
        with self.assertRaisesRegex(PermissionError, "firewall left unchanged"):
            self.desired()


class SignatureTests(unittest.TestCase):
    """agent_wire.unseal: only an envelope signed with Malcolm's release key, unchanged, is accepted."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        folder = Path(scratch.name)
        self.key, self.public = ed25519_key(folder)
        (folder / "other").mkdir()
        _, self.other_public = ed25519_key(folder / "other")

    def test_valid_other_key_changed_payload_and_malformed_signature(self):
        sealed = agent_wire.envelope(dict(job="x"), self.key)
        self.assertEqual(agent_wire.unseal(sealed, self.public)[1], dict(job="x"))
        # Deliberate change in 0.9.0: a signature that does not verify is a ValueError with a clear
        # message (it was openssl's CalledProcessError). Both fail closed; see SECURITY_REVIEW.md.
        with self.assertRaisesRegex(ValueError, "Signature verification failed"):
            agent_wire.unseal(sealed, self.other_public)
        outer = json.loads(sealed)
        outer["manifest_hex"] = agent_wire.encode(dict(job="y")).hex()
        with self.assertRaisesRegex(ValueError, "Signature verification failed"):
            agent_wire.unseal(json.dumps(outer).encode(), self.public)
        with self.assertRaisesRegex(ValueError, "Invalid signing key or signature"):
            agent_wire.unseal(json.dumps(dict(outer, signature_hex="00" * 63)).encode(), self.public)
        with self.assertRaisesRegex(ValueError, "Invalid signing key or signature"):
            agent_wire.unseal(sealed, "not-a-key")


class UninstallerTests(unittest.TestCase):
    def test_a_failing_step_is_reported_and_the_rest_continues(self):
        with patch.object(uninstall, "problems", []), redirect_stdout(io.StringIO()) as out:
            uninstall.step("Units", lambda: (_ for _ in ()).throw(OSError("busy")))
            uninstall.step("Containers", lambda: "none")
            self.assertEqual(uninstall.problems, ["Units: busy"])
        self.assertEqual(out.getvalue(), "Units: FAILED (busy)\nContainers: none\n")

    def test_units_are_disabled_removed_once_and_reloaded(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        folder = Path(scratch.name)
        for unit in ("malcolm-updater-sensor.service", "malcolm-updater-web@.service", "other.service"):
            (folder / unit).write_text("")
        with patch.object(uninstall, "UNIT_DIR", folder), patch.object(uninstall, "run") as run:
            self.assertEqual(uninstall.units(), "malcolm-updater-sensor.service, malcolm-updater-web@.service")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["other.service"])
        disabled = [c.args[3] for c in run.call_args_list if c.args[:3] == ("systemctl", "disable", "--now")]
        self.assertEqual(disabled, list(uninstall.UNITS))
        self.assertEqual(run.call_args_list[-1].args, ("systemctl", "daemon-reload"))

    def test_refuses_without_root_or_confirmation(self):
        for euid, argv, message in ((1000, ["--yes"], "Run as root"), (0, [], "Run again with --yes")):
            with patch.object(sys, "argv", ["uninstall.py", *argv]), patch("os.geteuid", return_value=euid):
                with self.assertRaisesRegex(SystemExit, message):
                    uninstall.main()


if __name__ == "__main__":
    unittest.main()
