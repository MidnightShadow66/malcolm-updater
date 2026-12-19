"""0.7.10: Hedgehog groups, the --join alias, the decisions log and Malcolm's clock for the page header."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "scripts"))
import groups  # noqa: E402
import webbridge  # noqa: E402


class GroupTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        patcher = patch.object(groups, "PATH", Path(scratch.name) / "host" / "groups.json")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_missing_file_means_no_groups(self):
        # Installations from before 0.7.10 have no groups.json: nothing to migrate.
        self.assertEqual(groups.load(), {})
        self.assertEqual(groups.membership(), {})
        groups.forget("a" * 64)  # no file is created for nothing
        self.assertFalse(groups.PATH.exists())

    def test_create_rename_delete(self):
        groups.create("Pilot")
        groups.assign(["a"], add=["Pilot"])
        with self.assertRaisesRegex(ValueError, "already exists"):
            groups.create("Pilot")
        for bad in ("", " Pilot", "x" * 41, "bad\nname"):
            with self.assertRaises(ValueError):
                groups.create(bad)
        groups.rename("Pilot", "Ring 1")
        self.assertEqual(groups.load(), {"Ring 1": ["a"]})  # members move with the name
        groups.create("Site A")
        with self.assertRaisesRegex(ValueError, "already exists"):
            groups.rename("Ring 1", "Site A")
        groups.delete("Ring 1")
        self.assertEqual(groups.load(), {"Site A": []})
        with self.assertRaisesRegex(ValueError, "Unknown group"):
            groups.delete("Ring 1")

    def test_assign_is_tri_state_and_allows_several_groups(self):
        for name in ("Pilot", "Site A", "Site B"):
            groups.create(name)
        groups.assign(["a", "b"], add=["Pilot", "Site A"])
        groups.assign(["c"], add=["Site B"])
        # Bulk edit of a and c: Pilot ticked for both, Site A unticked, Site B left as a dash (untouched).
        groups.assign(["a", "c"], add=["Pilot"], remove=["Site A"])
        self.assertEqual(groups.load(), {"Pilot": ["a", "b", "c"], "Site A": ["b"], "Site B": ["c"]})
        self.assertEqual(groups.membership()["c"], ["Pilot", "Site B"])
        with self.assertRaisesRegex(ValueError, "Unknown group"):
            groups.assign(["a"], add=["Nope"])
        with self.assertRaisesRegex(ValueError, "added and removed"):
            groups.assign(["a"], add=["Pilot"], remove=["Pilot"])

    def test_removed_hedgehog_leaves_every_group(self):
        groups.create("Pilot")
        groups.create("Site A")
        groups.assign(["a", "b"], add=["Pilot", "Site A"])
        groups.forget("a")
        self.assertEqual(groups.load(), {"Pilot": ["b"], "Site A": ["b"]})


class BridgeTests(unittest.TestCase):
    def test_audit_keeps_decisions_but_never_registration_codes(self):
        item = dict(code="HH2.secret", allow_from="192.0.2.7")
        self.assertEqual(
            webbridge.audit_detail("sensor-enroll", item, {"sensor": "hh-2"}),
            {"allow_from": "192.0.2.7", "sensor": "hh-2"},
        )
        detail = webbridge.audit_detail("group-assign", dict(sensors=["hh-1"], add=["Pilot"], remove=[]), None)
        self.assertEqual(detail, dict(sensors=["hh-1"], add=["Pilot"], remove=[]))

    def test_decisions_log_is_newest_first(self):
        with tempfile.TemporaryDirectory() as name, patch.object(webbridge, "RESULTS", Path(name)):
            webbridge.record("management", action="group-create", name="Pilot")
            webbridge.record("management", action="group-delete", name="Pilot")
            lines = webbridge.management_log()
        self.assertEqual(len(lines), 2)
        self.assertIn("updater-admin  group-delete", lines[0])
        self.assertIn('"name": "Pilot"', lines[1])

    def test_clock_reports_the_host_zone(self):
        with patch.dict(os.environ, {"TZ": "Europe/Amsterdam"}), patch.object(
            webbridge.os.path, "realpath", return_value="/usr/share/zoneinfo/Europe/Amsterdam"
        ):
            clock = webbridge.clock()
        self.assertEqual(clock["zone"], "Europe/Amsterdam")
        self.assertIn(clock["abbrev"], ("CET", "CEST"))
        self.assertIn(clock["offset"], ("+0100", "+0200"))


class UninstallTests(unittest.TestCase):
    def test_ntp_block_and_disabled_lines_are_undone(self):
        import ntp
        import uninstall

        with tempfile.TemporaryDirectory() as name:
            conf = Path(name) / "ntp.conf"
            conf.write_text(
                "driftfile /var/lib/ntpsec/ntp.drift\n#malcolm-updater-disabled: pool 2.debian.pool.ntp.org iburst\n\n"
                + ntp.BEGIN
                + "\nserver 192.0.2.123 iburst\n"
                + ntp.END
                + "\n"
            )
            with patch.object(ntp, "CONF", conf), patch.object(uninstall, "run") as run:
                run.return_value.returncode = 3  # ntpsec not running: no restart
                self.assertEqual(uninstall.ntp_restore(), "managed block removed")
                self.assertEqual(
                    conf.read_text(), "driftfile /var/lib/ntpsec/ntp.drift\npool 2.debian.pool.ntp.org iburst\n\n"
                )
                # With the copy from the first change, the original file comes back byte for byte.
                (Path(name) / "ntp.conf.malcolm-updater.bak").write_text("original\n")
                self.assertEqual(uninstall.ntp_restore(), "original ntp.conf restored")
                self.assertEqual(conf.read_text(), "original\n")
                self.assertEqual(uninstall.ntp_restore(), "nothing to undo")

    def test_only_labelled_ufw_rules_are_deleted(self):
        import firewall

        rules = [
            dict(
                action="allow",
                proto="tcp",
                port="8448",
                src="192.0.2.6",
                dst="192.0.2.5",
                iface="ens18",
                comment="malcolm-updater:sensor:hh-1",
            ),
            dict(
                action="allow", proto="tcp", port="8448", src="203.0.113.99", dst="192.0.2.5", iface="ens18", comment=""
            ),
        ]
        with patch.object(firewall, "existing", return_value=rules), patch.object(firewall, "_ufw") as ufw:
            self.assertEqual(firewall.remove_tagged(), ["malcolm-updater:sensor:hh-1 192.0.2.6"])
        ufw.assert_called_once_with(
            "--force",
            "delete",
            "allow",
            "in",
            "on",
            "ens18",
            "proto",
            "tcp",
            "from",
            "192.0.2.6",
            "to",
            "192.0.2.5",
            "port",
            "8448",
        )

    def test_refuses_without_root_or_confirmation(self):
        out = subprocess.run([sys.executable, HERE / "scripts/uninstall.py"], capture_output=True, text=True)
        self.assertNotEqual(out.returncode, 0)
        self.assertRegex(out.stderr, "Run as root|--yes")


class NtpRepairTests(unittest.TestCase):
    """0.7.12: The test Malcolm ran with an unreachable pool server and the default 'tos minsane 3'."""

    OBSERVED = "driftfile /var/lib/ntpsec/ntp.drift\ntos minclock 4 minsane 3\nserver ntp.pool.org iburst\n"

    def test_block_lowers_minsane_to_the_server_count(self):
        import ntp

        self.assertEqual(ntp.block(["192.0.2.123"])[-2], "tos minsane 1")
        self.assertEqual(ntp.block(["a", "b", "c", "d"])[-2], "tos minsane 3")
        with tempfile.TemporaryDirectory() as name:
            conf = Path(name) / "ntp.conf"
            conf.write_text(self.OBSERVED)
            with patch.object(ntp, "CONF", conf), patch.object(ntp, "REQUEST", None), patch.object(
                ntp, "_execute"
            ), patch.object(ntp, "status", return_value={}):
                ntp.apply(["192.0.2.123"])
            text = conf.read_text()
        # The block comes after the default tos line, so its minsane wins.
        self.assertLess(text.index("minsane 3"), text.index("tos minsane 1"))

    def test_malcolm_rewrites_a_lost_block(self):
        import settings_web

        calls = []

        def helper(op, timeout=10, **args):
            calls.append((op, args))
            return dict(timezone="Europe/Amsterdam", servers=[], block=[])

        values = dict(ntp_servers=["192.0.2.123"], ntp_replace=False)
        with patch.object(settings_web, "priv_call", helper):
            settings_web.repair_ntp(values, dict(block=[]))
        self.assertEqual(calls[0], ("ntp-apply", dict(servers=["192.0.2.123"], replace=False)))
        calls.clear()
        import ntp

        with patch.object(settings_web, "priv_call", helper):
            settings_web.repair_ntp(values, dict(block=ntp.block(["192.0.2.123"])))
            settings_web.repair_ntp(dict(ntp_servers=[], ntp_replace=False), dict(block=[]))
        self.assertEqual(calls, [])  # current block, or no servers set: ntpsec is left alone

    def test_hedgehog_keeps_its_servers(self):
        import ntp
        import sensor_agent

        calls = []

        def helper(op, timeout=10, **args):
            calls.append((op, args))
            return state

        with tempfile.TemporaryDirectory() as name, patch.object(sensor_agent, "PRIVATE", Path(name)), patch(
            "privileges.priv_call", helper
        ), patch("sys.stdout"):
            # Joined before 0.7.12: no ntp.json; the block without the tos line is brought up to date.
            state = dict(
                servers=["192.0.2.5", "192.0.2.123"],
                block=[ntp.BEGIN, "server 192.0.2.5 iburst", "server 192.0.2.123 iburst", ntp.END],
            )
            sensor_agent.keep_ntp()
            self.assertEqual(calls[-1], ("ntp-apply", dict(servers=["192.0.2.5", "192.0.2.123"], replace=False)))
            # With ntp.json from joining, a lost block is written again.
            (Path(name) / "ntp.json").write_text('["192.0.2.5"]')
            state = dict(servers=[], block=[])
            sensor_agent.keep_ntp()
            self.assertEqual(calls[-1], ("ntp-apply", dict(servers=["192.0.2.5"], replace=False)))
            calls.clear()
            state = dict(servers=["192.0.2.5"], block=ntp.block(["192.0.2.5"]))
            sensor_agent.keep_ntp()
            self.assertEqual([c[0] for c in calls], ["ntp-status"])  # up to date: no restart


class JoinWindowTests(unittest.TestCase):
    """0.7.13: route B (join window) failed in the test environment; the sender's container has no openssl.cnf."""

    def test_verification_without_openssl_config(self):
        import enrollment_code

        with tempfile.TemporaryDirectory() as name:
            key, csr = Path(name) / "k.pem", Path(name) / "c.pem"
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-config",
                    "/dev/null",
                    "-new",
                    "-newkey",
                    "ed25519",
                    "-nodes",
                    "-keyout",
                    key,
                    "-subj",
                    "/CN=hh-2",
                    "-out",
                    csr,
                ],
                check=True,
                capture_output=True,
            )
            with patch.dict(os.environ, {"OPENSSL_CONF": str(Path(name) / "missing.cnf")}):
                number = enrollment_code.verification(csr.read_text())
        self.assertRegex(number, r"^\d{4} · \d{4}$")

    def test_agent_keeps_asking_after_a_closed_connection(self):
        import sensor_agent

        data = dict(raw=b"{}".hex(), profile={})
        with patch.object(sensor_agent, "exchange", side_effect=ValueError("Incomplete frame header")), patch(
            "sys.stdout"
        ):
            sensor_agent.announce(data)  # no exception: the next cycle announces again
        with patch.object(sensor_agent, "exchange", side_effect=ConnectionRefusedError()):
            sensor_agent.announce(data)


class JoinAliasTests(unittest.TestCase):
    def test_install_sh_accepts_join_and_the_old_name(self):
        # --join is the UI's wording; --enroll-profile keeps working for existing instructions.
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            shutil.copy(HERE / "install.sh", root / "install.sh")
            (root / "scripts").mkdir()
            (root / "scripts" / "sensor_agent.py").write_text("import sys; print(' '.join(sys.argv[1:]))\n")
            (root / "scripts" / "setup.py").write_text("print('setup')\n")
            sums = subprocess.check_output(["sha256sum", "scripts/sensor_agent.py", "scripts/setup.py"], cwd=root)
            (root / "SHA256SUMS").write_bytes(sums)
            for option in ("--join", "--enroll-profile"):
                out = subprocess.check_output(["bash", root / "install.sh", option, "/tmp/p.json"], text=True)
                self.assertEqual(out.strip(), "enroll /tmp/p.json")
            self.assertEqual(subprocess.check_output(["bash", root / "install.sh"], text=True).strip(), "setup")


if __name__ == "__main__":
    unittest.main()
