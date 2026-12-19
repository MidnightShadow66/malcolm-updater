"""0.7 privilege separation: run-as rules, UFW reconcile, ntpsec block, helper roles."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import firewall  # noqa: E402
import lifecycle  # noqa: E402
import ntp  # noqa: E402
import privhelper  # noqa: E402
import privileges  # noqa: E402

USER = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_name="malcolm")


def tuple_line(src, dst="192.0.2.5", iface="ens18", comment="", port="8448", proto="tcp"):
    hexed = f" comment={comment.encode().hex()}" if comment else ""
    direction = f"in_{iface}" if iface else "in"
    return f"### tuple ### allow {proto} {port} {dst} any {src} {direction}{hexed}"


class AsUserTests(unittest.TestCase):
    def test_same_user_runs_unchanged_and_root_uses_runuser(self):
        with patch.object(privileges, "installation_user", return_value=USER):
            with patch.object(privileges.os, "geteuid", return_value=1000):
                self.assertEqual(privileges.as_user(["true"]), ["true"])
            with patch.object(privileges.os, "geteuid", return_value=0):
                self.assertEqual(privileges.as_user(["true"]), ["/usr/sbin/runuser", "-u", "malcolm", "--", "true"])
            with patch.object(privileges.os, "geteuid", return_value=1234), self.assertRaises(PermissionError):
                privileges.as_user(["true"])


class FirewallTests(unittest.TestCase):
    def run_reconcile(self, lines, desired):
        with tempfile.TemporaryDirectory() as tmp:
            rules = Path(tmp) / "user.rules"
            rules.write_text("\n".join(lines) + "\n")
            calls = []
            with patch.object(firewall, "USER_RULES", rules), patch.object(
                firewall, "_ufw", side_effect=lambda *words: calls.append(words)
            ):
                report = firewall.reconcile(desired, "ens18", "192.0.2.5")
            return report, calls

    def test_manual_rule_is_relabelled_in_place_not_deleted(self):
        # The existing manual rule: "192.0.2.5 8448/tcp on ens18 ALLOW IN 192.0.2.6 # Malcolm Updater ..."
        lines = [tuple_line("192.0.2.6", comment="Malcolm Updater Hedgehog")]
        report, calls = self.run_reconcile(
            lines, [dict(proto="tcp", port=8448, src="192.0.2.6", label="sensor:hedgehog1.example.org")]
        )
        self.assertEqual(report["adopted"], ["192.0.2.6"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "allow")
        self.assertNotIn("delete", calls[0])
        self.assertEqual(calls[0][-1], "malcolm-updater:sensor:hedgehog1.example.org")

    def test_new_sensor_added_removed_sensor_deleted_foreign_rules_untouched(self):
        lines = [
            tuple_line("198.51.100.9", comment="malcolm-updater:sensor:old"),
            tuple_line("203.0.113.9", comment="someone else's rule"),
            "### tuple ### allow tcp 22 0.0.0.0/0 any 0.0.0.0/0 in",
        ]
        report, calls = self.run_reconcile(
            lines, [dict(proto="tcp", port=8448, src="198.51.100.22", label="sensor:hh-river-intake-02")]
        )
        self.assertEqual(calls[0][:1], ("allow",))
        self.assertIn("198.51.100.22", calls[0])
        self.assertEqual(calls[1][:3], ("--force", "delete", "allow"))
        self.assertIn("198.51.100.9", calls[1])
        self.assertEqual(len(calls), 2)  # 203.0.113.9 and port 22 untouched
        self.assertEqual(report["removed"], ["malcolm-updater:sensor:old 198.51.100.9"])

    def test_unchanged_rules_cause_no_ufw_calls(self):
        lines = [tuple_line("198.51.100.22", comment="malcolm-updater:sensor:hh-1")]
        report, calls = self.run_reconcile(
            lines, [dict(proto="tcp", port=8448, src="198.51.100.22", label="sensor:hh-1")]
        )
        self.assertEqual(calls, [])

    def test_ntp_rules_of_earlier_versions_are_removed_other_ntp_rules_kept(self):
        lines = [
            tuple_line("198.51.100.22", comment="malcolm-updater:sensor:hh-1"),
            tuple_line("198.51.100.22", comment="malcolm-updater:ntp:hh-1", port="123", proto="udp"),
            tuple_line("0.0.0.0/0", dst="0.0.0.0/0", iface="", port="123", proto="udp"),
        ]
        report, calls = self.run_reconcile(
            lines, [dict(proto="tcp", port=8448, src="198.51.100.22", label="sensor:hh-1")]
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:3], ("--force", "delete", "allow"))
        self.assertEqual(calls[0][-7:], ("udp", "from", "198.51.100.22", "to", "192.0.2.5", "port", "123"))
        self.assertEqual(report["removed"], ["malcolm-updater:ntp:hh-1 198.51.100.22"])

    def test_rejects_other_ports_broad_sources_and_bad_labels(self):
        for rule in (
            dict(proto="udp", port=123, src="198.51.100.1", label="ntp:x"),
            dict(proto="tcp", port=22, src="198.51.100.1", label="sensor:x"),
            dict(proto="tcp", port=8448, src="0.0.0.0/0", label="sensor:x"),
            dict(proto="tcp", port=8448, src="198.51.100.1", label="sensor:x; rm -rf"),
        ):
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                self.run_reconcile([], [rule])


class NtpTests(unittest.TestCase):
    def test_block_written_replaced_and_undone(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "ntp.conf"
            conf.write_text(
                "driftfile /var/lib/ntpsec/ntp.drift\npool 0.debian.pool.ntp.org iburst\nrestrict 127.0.0.1\n"
            )
            with patch.object(ntp, "CONF", conf), patch.object(ntp, "_systemctl"), patch.object(
                ntp, "status", return_value={}
            ), patch.object(ntp.os, "fchown"):
                ntp.apply(["192.0.2.1", "ntp.example.local"], replace=True)
                text = conf.read_text()
                self.assertIn(
                    ntp.BEGIN + "\nserver 192.0.2.1 iburst\nserver ntp.example.local iburst\ntos minsane 2\n" + ntp.END,
                    text,
                )
                self.assertIn(ntp.DISABLED + "pool 0.debian.pool.ntp.org iburst", text)
                self.assertTrue(conf.with_name("ntp.conf.malcolm-updater.bak").exists())
                ntp.apply(["192.0.2.2"])  # without replace: the pool line comes back, one block only
                text = conf.read_text()
                self.assertEqual(text.count(ntp.BEGIN), 1)
                self.assertIn("\npool 0.debian.pool.ntp.org iburst\n", text)
                self.assertNotIn("192.0.2.1", text)

    def test_rejects_option_injection(self):
        for bad in ("192.0.2.1 minpoll 1", "host\nserver evil", "-x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ntp.server(bad)

    def test_confined_helper_queues_changes_and_host_service_applies_them(self):
        # 0.7.0-0.7.2 ran systemctl/timedatectl inside the helper, which systemd refuses without
        # CAP_SYS_ADMIN: saving Settings failed with "systemctl enable --now ntpsec.service".
        with tempfile.TemporaryDirectory() as tmp:
            queue = Path(tmp) / "host-request.json"
            with patch.object(ntp, "REQUEST", queue), patch.object(
                ntp, "status", return_value={"timezone": "UTC"}
            ), patch.object(ntp, "zone", side_effect=lambda z: z), patch.object(
                ntp, "_systemctl"
            ) as systemctl, patch.object(
                ntp.subprocess, "run"
            ) as run:
                self.assertEqual(ntp.set_timezone("Europe/Amsterdam")["timezone"], "Europe/Amsterdam")
                self.assertTrue(ntp._host_change(ntpsec=True))
                systemctl.assert_not_called()
                run.assert_not_called()
                self.assertEqual(json.loads(queue.read_text()), {"timezone": "Europe/Amsterdam", "ntpsec": True})
                ntp.run_queue(queue)
                self.assertFalse(queue.exists())
                self.assertEqual(run.call_args.args[0], ["/usr/bin/timedatectl", "set-timezone", "Europe/Amsterdam"])
                self.assertEqual(
                    [c.args for c in systemctl.call_args_list],
                    [("enable", "ntpsec.service"), ("restart", "ntpsec.service")],
                )

    def test_unknown_time_zone_rejected_before_queueing(self):
        with self.assertRaisesRegex(ValueError, "Unknown time zone"):
            ntp.zone("../../etc/passwd")


class LifecycleTests(unittest.TestCase):
    def test_host_network_sender_is_probed_on_its_listen_address(self):
        # 0.7.0-0.7.4 looked only at Docker port bindings, which a host-network container lacks,
        # so every Malcolm update stopped with "transfer port is not reachable".
        host = dict(HostConfig=dict(NetworkMode="host"), Config=dict(Env=["A=1", "UPDATER_LISTEN=192.0.2.5:8448"]))
        self.assertEqual(lifecycle.transfer_endpoints(host), [("192.0.2.5", "8448")])
        wildcard = dict(HostConfig=dict(NetworkMode="host"), Config=dict(Env=["UPDATER_LISTEN=0.0.0.0:8448"]))
        self.assertEqual(lifecycle.transfer_endpoints(wildcard), [("127.0.0.1", "8448")])
        published = dict(
            HostConfig=dict(NetworkMode="bridge"),
            Config=dict(Env=[]),
            NetworkSettings=dict(Ports={"8448/tcp": [dict(HostIp="0.0.0.0", HostPort="8448")]}),
        )
        self.assertEqual(lifecycle.transfer_endpoints(published), [("127.0.0.1", "8448")])

    def test_reachable_with_a_real_listener(self):
        import socket

        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            port = server.getsockname()[1]
            container = dict(HostConfig=dict(NetworkMode="host"), Config=dict(Env=[f"UPDATER_LISTEN=127.0.0.1:{port}"]))
            self.assertTrue(lifecycle.transfer_reachable(container))
        self.assertFalse(lifecycle.transfer_reachable(dict(HostConfig=dict(NetworkMode="host"), Config=dict(Env=[]))))


class HelperTests(unittest.TestCase):
    def test_hedgehog_role_only_allows_time_operations(self):
        config = dict(role="hedgehog", user="sensor", iface="", address="")
        with self.assertRaisesRegex(ValueError, "not available"):
            privhelper.handle(dict(op="fw-apply", rules=[]), config)
        with patch.object(privhelper.ntp, "status", return_value={"ok": 1}):
            self.assertEqual(privhelper.handle(dict(op="ntp-status"), config), {"ok": 1})

    def test_unknown_operation_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown"):
            privhelper.handle(
                dict(op="shell", cmd="id"), dict(role="malcolm", user="malcolm", iface="e", address="1.1.1.1")
            )


class UnitTests(unittest.TestCase):
    def test_helper_socket_directory_is_traversable_by_the_installation_user(self):
        # 0.7.0/0.7.1 used 0750 root:root, so the web backend got EACCES on every helper call.
        unit = (Path(__file__).resolve().parents[1] / "systemd/malcolm-updater-priv.service").read_text()
        mode = int(next(l for l in unit.splitlines() if l.startswith("RuntimeDirectoryMode=")).split("=")[1], 8)
        self.assertTrue(mode & 0o001, "others need search permission to reach the 0660 socket")
        self.assertFalse(mode & 0o002)

    def test_host_path_unit_watches_the_helper_queue(self):
        units = Path(__file__).resolve().parents[1] / "systemd"
        self.assertIn(f"PathChanged={ntp.QUEUE}", (units / "malcolm-updater-host.path").read_text())
        self.assertIn(str(ntp.QUEUE), (units / "malcolm-updater-host.service").read_text())


if __name__ == "__main__":
    unittest.main()
