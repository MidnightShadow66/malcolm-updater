"""0.7.16: TCP-LP made available by the installer, the warning while it is not, and the sender's log line."""

import contextlib
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import settings_web  # noqa: E402
import tcp_lp  # noqa: E402
import transfer_policy as policy  # noqa: E402


class Kernel:
    """modprobe and sysctl against a temporary allowed-list file instead of /proc."""

    def __init__(self, allowed, module=True):
        self.allowed, self.module, self.loaded, self.calls = allowed, module, False, []

    def run(self, cmd, **kwargs):
        self.calls.append(cmd)
        code = 0
        if cmd[:2] == ["modprobe", "tcp_lp"]:
            code = 0 if self.module else 1
            self.loaded = self.loaded or self.module
        elif cmd[:2] == ["modprobe", "-r"]:
            code = 1  # a connection still uses it: not an error for the uninstaller
        elif cmd[0] == "sysctl":
            line = Path(cmd[-1]).read_text().splitlines()[-1] if "-p" in cmd else cmd[-1]
            names = line.split("=", 1)[1].split()
            if "lp" in names and not self.loaded:
                raise AssertionError("the kernel refuses lp before tcp_lp is loaded")
            self.allowed.write_text(" ".join(names) + "\n")
        return subprocess.CompletedProcess(cmd, code, "", "modprobe: FATAL: Module tcp_lp not found" if code else "")


class TcpLpInstallerTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.allowed = self.root / "allowed"
        self.allowed.write_text("reno cubic bbr\n")
        for name, value in (("MODULES", "modules.conf"), ("SYSCTL", "sysctl.conf"), ("ALLOWED", "allowed")):
            patcher = patch.object(tcp_lp, name, self.root / value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def kernel(self, **options):
        kernel = Kernel(self.allowed, **options)
        patcher = patch.object(tcp_lp.subprocess, "run", side_effect=kernel.run)
        patcher.start()
        self.addCleanup(patcher.stop)
        return kernel

    def test_install_adds_lp_keeps_the_list_and_is_idempotent(self):
        self.kernel()
        self.assertFalse(tcp_lp.available())
        for _ in range(2):  # an upgrade runs it again
            self.assertEqual(tcp_lp.enable(), "allowed: reno cubic bbr lp")
        self.assertTrue(tcp_lp.available())
        self.assertEqual(tcp_lp.MODULES.read_text().splitlines()[-1], "tcp_lp")
        self.assertEqual(
            tcp_lp.SYSCTL.read_text().splitlines()[-1], "net.ipv4.tcp_allowed_congestion_control = reno cubic bbr lp"
        )

    def test_missing_module_writes_nothing_and_says_so(self):
        self.kernel(module=False)
        self.assertIn('"yield to other traffic" has no effect', tcp_lp.enable())
        self.assertFalse(tcp_lp.MODULES.exists() or tcp_lp.SYSCTL.exists())
        self.assertEqual(self.allowed.read_text().split(), ["reno", "cubic", "bbr"])

    def test_uninstall_removes_files_and_lp_and_tolerates_a_busy_module(self):
        kernel = self.kernel()
        tcp_lp.enable()
        self.assertEqual(tcp_lp.disable(), "allowed: reno cubic bbr (tcp_lp still in use, stays loaded)")
        self.assertFalse(tcp_lp.MODULES.exists() or tcp_lp.SYSCTL.exists())
        self.assertIn(["modprobe", "-r", "tcp_lp"], kernel.calls)
        self.assertFalse(any("tcp_congestion_control=" in " ".join(c) for c in kernel.calls))  # default untouched

    def test_uninstaller_and_installer_call_it_on_malcolm(self):
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        self.assertIn("if privileged and host:\n        import tcp_lp", (scripts / "setup.py").read_text())
        self.assertIn('step("TCP-LP", tcp_lp.disable)', (scripts / "uninstall.py").read_text())


class TcpLpWarningTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state = Path(scratch.name)
        self.catalog = self.state / "host/catalog"
        (self.catalog / "policies").mkdir(parents=True)
        (self.state / "host/sensors").mkdir()
        self.allowed = self.state / "allowed"
        self.allowed.write_text("reno cubic\n")
        for target, name, value in (
            (settings_web, "CATALOG", self.catalog),
            (settings_web.setup, "STATE", self.state),
            (tcp_lp, "ALLOWED", self.allowed),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def hedgehog(self, name, stored=None):
        (self.state / "host/sensors" / (name + ".pem")).write_text("")
        if stored is not None:
            (self.catalog / "policies" / (name + ".json")).write_text(json.dumps(stored))

    def test_warning_appears_for_profiles_in_use_and_disappears_with_lp(self):
        self.assertIsNone(settings_web.tcp_lp_warning())  # no Hedgehog yet
        self.hedgehog("hh1")  # no policy: follows Always
        self.hedgehog("hh2", {"profile": "4G/5G"})
        warning = settings_web.tcp_lp_warning()
        self.assertEqual(warning["profiles"], ["4G/5G", "Always"])  # Satellite is not in use
        self.assertEqual(
            warning["text"],
            'TCP-LP is not available on this Malcolm; "yield to other traffic" has no effect. '
            "Reinstall the updater or load tcp_lp.",
        )
        self.allowed.write_text("reno cubic lp\n")
        self.assertIsNone(settings_web.tcp_lp_warning())

    def test_profiles_without_yield_and_own_policies(self):
        settings_web.save_profile("Always", dict(policy.ALWAYS, yield_traffic=False))
        self.hedgehog("hh1")
        self.assertIsNone(settings_web.tcp_lp_warning())
        self.hedgehog("hh2", dict(policy.ALWAYS))  # its own windows and limits, yield on: no card, still a warning
        self.assertEqual(settings_web.tcp_lp_warning()["profiles"], [])

    def test_status_carries_the_warning_and_the_ui_shows_it(self):
        web = Path(__file__).resolve().parents[1] / "web"
        self.assertIn("tcp_lp=tcp_lp_warning()", (Path(settings_web.__file__).with_name("webbridge.py")).read_text())
        self.assertIn('id="m-tcp-lp" hidden', (web / "index.html").read_text())


class RetiredClientLimitTests(unittest.TestCase):
    def test_upgrade_removes_only_the_retired_keys_and_budget(self):
        import setup

        with tempfile.TemporaryDirectory() as tmp:
            cfg, state = Path(tmp) / "updater-client.env", Path(tmp) / "state"
            state.mkdir()
            (state / "budget.json").write_text('{"periods":[0,0,0],"charged":[0,0,0]}')
            kept = (
                "UPDATER_ADDRESS=192.0.2.5:8448\nINSTALLED_VERSION=26.10.0\nPOLL_SECONDS=60\n# a note of the operator\n"
            )
            cfg.write_text(
                "UPDATER_ADDRESS=192.0.2.5:8448\nINSTALLED_VERSION=26.10.0\nPOLL_SECONDS=60\n"
                "TRANSFER_BITS_PER_SECOND=0\nBYTES_PER_HOUR=0\nBYTES_PER_DAY=0\nBYTES_PER_MONTH=0\n"
                "# a note of the operator\n# TRANSFER_WINDOW_UTC=21:00-05:00\n"
            )
            for _ in range(2):  # a second upgrade changes nothing
                setup.retire_client_limits(cfg, state)
                self.assertEqual(cfg.read_text(), kept)
            self.assertFalse((state / "budget.json").exists())
            example = Path(setup.__file__).resolve().parents[1] / "config/updater-client.example.env"
            self.assertFalse(any(key in example.read_text() for key in setup.RETIRED_CLIENT_KEYS))


class SenderLogTests(unittest.TestCase):
    def test_refused_tcp_lp_is_logged_once_and_dscp_still_set(self):
        import policy_server

        class Socket:
            options = []

            def setsockopt(self, level, option, value):
                if option == policy_server.TCP_CONGESTION:
                    raise PermissionError(1, "Operation not permitted")
                self.options.append((level, option, value))

        policy_server.LP_REFUSED.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            for _ in range(3):
                policy_server.low_priority(Socket(), dict(yield_traffic=True, dscp=True))
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([line["event"] for line in lines], ["tcp_lp_unavailable"])
        self.assertEqual(Socket.options, [(socket.IPPROTO_IP, socket.IP_TOS, 0x20)] * 3)


if __name__ == "__main__":
    unittest.main()
