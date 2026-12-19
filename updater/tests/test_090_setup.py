"""Characterisation tests for setup.main, the installer core (0.9.0, part C6, before splitting it up).

The PKI is real (openssl): Malcolm's CA, server certificate and release key, a Hedgehog's request, its
enrollment on Malcolm and the acceptance on the Hedgehog. Docker, systemd, ownership changes and the
other root-only steps are replaced and recorded, so each scenario pins which steps run in which order.
"""

import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "scripts"))
import cache_permissions  # noqa: E402
import host_runtime  # noqa: E402
import ntp  # noqa: E402
import permissions  # noqa: E402
import privileges  # noqa: E402
import setup  # noqa: E402
import tcp_lp  # noqa: E402

LAYER = "sha256:" + "1" * 64
OWNER = types.SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_name="malcolm")
REAL_RUN = subprocess.run
OBSOLETE = ("scripts/content.py", "activation/yara.sh", "systemd/malcolm-updater-feeds.timer")


class Installer(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.app = self.tmp / "app"
        (self.app / "config").mkdir(parents=True)
        for example in ("updater-host.example.env", "updater-client.example.env"):
            shutil.copy(HERE / "config" / example, self.app / "config" / example)
        (self.app / "VERSION").write_text("0.9.0\n")
        (self.app / "LAYER-ID").write_text(LAYER + "\n")
        self.image = dict(RootFS=dict(Layers=[LAYER]), Architecture="amd64", Os="linux",
                          Config=dict(User="10001:10001", Entrypoint=["/usr/local/bin/malcolm-updater"]))  # fmt: skip
        self.calls = []
        self.euid = 0

    def malcolm_root(self, profile, name):
        root = self.tmp / name / "Malcolm"
        (root / "config").mkdir(parents=True)
        (root / "config/process.env").write_text(f"MALCOLM_PROFILE={profile}\n")
        return root

    def fake_run(self, args, *rest, **options):
        args = [str(a) for a in args]
        if args[0] == "openssl":
            return REAL_RUN(args, *rest, **options)
        self.calls.append(" ".join(a.replace(str(self.tmp), "") for a in args))
        stdout = json.dumps([self.image]).encode() if args[:3] == ["docker", "image", "inspect"] else b""
        return subprocess.CompletedProcess(args, 0, stdout, b"")

    def install(self, root, node, *argv, state, machine="x86_64"):
        """Run setup.main as on ``node``; return what it printed."""
        for path in OBSOLETE:
            (self.app / path).parent.mkdir(parents=True, exist_ok=True)
            (self.app / path).write_text("")
        record = lambda label: lambda *a, **k: self.calls.append(
            label + " " + " ".join(map(str, a)).replace(str(self.tmp), "")
        )  # noqa: E731,E501
        patches = [
            patch.object(setup, "APP", self.app),
            patch.object(setup, "STATE", state),
            patch.object(sys, "argv", ["setup.py", "--root", str(root), *argv]),
            patch.object(setup.os, "geteuid", lambda: self.euid),
            patch.object(setup.os, "uname", lambda: types.SimpleNamespace(machine=machine, nodename=node)),
            patch.object(setup.os, "umask", lambda mask: 0o022),
            patch.object(setup.os, "chown", record("chown")),
            patch.object(setup.subprocess, "run", self.fake_run),
            patch.object(privileges, "installation_user", lambda root: OWNER),
            patch.object(setup, "chown_tree", record("chown_tree")),
            patch.object(setup, "install_units", record("install_units")),
            patch.object(setup, "stop_legacy_units", record("stop_legacy_units")),
            patch.object(
                setup, "start_updater", lambda compose, env, host: self.calls.append(f"start_updater host={host}")
            ),
            patch.object(setup, "default_route", lambda: ("ens18", "192.0.2.5")),
            patch.object(cache_permissions, "main", record("repair_cache")),
            patch.object(permissions, "repair_updater_env", record("repair_updater_env")),
            patch.object(tcp_lp, "enable", lambda: "enabled"),
            patch.object(ntp, "set_timezone", record("set_timezone")),
            patch.object(ntp, "apply", record("ntp_apply")),
            patch.object(host_runtime, "override", lambda app, base, host: base / "runtime-compose.json"),
        ]
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(io.StringIO()) as out:
            for p in patches:
                stack.enter_context(p)
            setup.main()
        return out.getvalue()


class MalcolmTests(Installer):
    def test_first_installation_on_malcolm(self):
        state = self.tmp / "state"
        root = self.malcolm_root("malcolm", "m")
        printed = self.install(root, "malcolm", "--address", "192.0.2.5", "--timezone", "UTC", state=state)
        host = state / "host"
        for path in ("catalog/releases", "catalog/approvals", "catalog/installation-decisions", "catalog/enrollment",
                     "catalog/agents", "catalog/install-assets", "catalog/policies", "receipts/locks", "sensors"):  # fmt: skip
            self.assertTrue((host / path).is_dir(), path)
        for path in ("private/ca.key", "private/ca.pem", "private/release.key", "tls/ca.pem", "tls/server.pem"):
            self.assertTrue((host / path).is_file(), path)
        self.assertEqual(oct((host / "tls/server.key").stat().st_mode & 0o777), "0o400")
        self.assertEqual(oct((host / "private").stat().st_mode & 0o777), "0o700")
        subject = REAL_RUN(
            ["openssl", "x509", "-in", host / "tls/server.pem", "-noout", "-subject"], capture_output=True, text=True
        ).stdout
        self.assertIn("CN = malcolm", subject)
        cfg = (root / "config/updater-host.env").read_text()
        self.assertNotIn("REPLACE_WITH_ED25519_RAW_PUBLIC_KEY_HEX", cfg)
        self.assertEqual(oct((root / "config/updater-host.env").stat().st_mode & 0o777), "0o600")
        self.assertEqual(printed, "TCP-LP for the sender: enabled\n")
        self.assertEqual(
            self.calls,
            [
                "chown /state/host/tls/server.key 1000 1000",
                "repair_cache ",
                "stop_legacy_units feeds",
                "repair_updater_env /m/Malcolm",
                "docker compose version",
                "chown_tree /state/host 1000 1000",
                "docker compose --env-file /m/Malcolm/config/updater-host.env -p updater-malcolm -f /app/compose/malcolm.yml "
                "-f /state/host/runtime-compose.json config --quiet",
                "docker load -i /app/updater.tar",
                "docker image inspect malcolm-updater:0.9.0-local",
                "install_units host namespace(pw_uid=1000, pw_gid=1000, pw_name='malcolm') 192.0.2.5",
                "set_timezone UTC",
                "start_updater host=True",
                "systemctl daemon-reload",
                "docker compose --env-file /m/Malcolm/config/updater-host.env -p updater-malcolm -f /app/compose/malcolm.yml "
                "-f /state/host/runtime-compose.json ps",
            ],
        )
        for path in OBSOLETE:
            self.assertFalse((self.app / path).exists(), path)

    def test_a_reinstallation_keeps_keys_and_configuration(self):
        state = self.tmp / "state"
        root = self.malcolm_root("malcolm", "m")
        self.install(root, "malcolm", state=state)
        kept = {
            p: (state / "host" / p).read_bytes() for p in ("private/ca.pem", "private/release.key", "tls/server.pem")
        }
        cfg = (root / "config/updater-host.env").read_text()
        self.calls.clear()
        self.install(root, "malcolm", state=state)
        self.assertEqual({p: (state / "host" / p).read_bytes() for p in kept}, kept)
        self.assertEqual((root / "config/updater-host.env").read_text(), cfg)
        self.assertIn("install_units host namespace(pw_uid=1000, pw_gid=1000, pw_name='malcolm') 192.0.2.5", self.calls)

    def test_an_unexpected_image_is_refused_before_units_are_installed(self):
        self.image["Config"]["User"] = "0:0"
        with self.assertRaisesRegex(ValueError, "differs from the expected image"):
            self.install(self.malcolm_root("malcolm", "m"), "malcolm", state=self.tmp / "state")
        self.assertFalse([c for c in self.calls if c.startswith(("install_units", "start_updater"))])


class EnrollmentTests(Installer):
    def test_request_issue_and_accept(self):
        hstate, mstate = self.tmp / "hstate", self.tmp / "mstate"
        hedgehog = self.malcolm_root("hedgehog", "h")
        malcolm = self.malcolm_root("malcolm", "m")
        # 1. Root on the Hedgehog: a request, the state tree to the installation user, the units.
        printed = self.install(hedgehog, "hh1", state=hstate)
        csr = hstate / "client/hh1.csr"
        self.assertEqual(printed, f"Provide this public request to the Malcolm administrator: {csr}\n")
        self.assertEqual(self.calls, ["chown /hstate/client/tls/sensor.key 1000 1000", "chown_tree /hstate/client 1000 1000",
                                      "install_units client namespace(pw_uid=1000, pw_gid=1000, pw_name='malcolm') "])  # fmt: skip
        self.assertFalse((hedgehog / "config/updater-client.env").exists())
        # 2. On Malcolm: issue the certificate for that request.
        self.install(malcolm, "malcolm", state=mstate)
        self.calls.clear()
        printed = self.install(malcolm, "malcolm", "--issue", str(csr), "--address", "192.0.2.5", state=mstate)
        response = mstate / "host/sensors/hh1.json"
        self.assertEqual(printed, f"{response}\n")
        result = json.loads(response.read_text())
        self.assertEqual(sorted(result), ["address", "ca", "cert", "sensor", "server", "signing"])
        self.assertEqual((result["sensor"], result["address"], result["server"]), ("hh1", "192.0.2.5", "malcolm"))
        self.assertEqual(
            self.calls, ["chown /mstate/host/tls/server.key 1000 1000", "repair_cache ", "stop_legacy_units feeds"]
        )
        # 3. As the installation user on the Hedgehog: accept the response, start the client.
        self.euid, self.calls = OWNER.pw_uid, []
        self.install(hedgehog, "hh1", "--accept", str(response), "--installed-version", "26.06.0", state=hstate)
        cfg = (hedgehog / "config/updater-client.env").read_text()
        self.assertIn("INSTALLED_VERSION=26.06.0", cfg)
        self.assertIn(result["signing"], cfg)
        self.assertIn("192.0.2.5", cfg)
        self.assertEqual((hstate / "client/tls/sensor.pem").read_text(), result["cert"])
        self.assertEqual(
            self.calls,
            [
                "repair_updater_env /h/Malcolm",
                "docker compose version",
                "docker compose --env-file /h/Malcolm/config/updater-client.env -p updater-hedgehog -f /app/compose/hedgehog.yml "
                "-f /hstate/client/runtime-compose.json config --quiet",
                "docker load -i /app/updater.tar",
                "docker image inspect malcolm-updater:0.9.0-local",
                "start_updater host=False",
                "docker compose --env-file /h/Malcolm/config/updater-client.env -p updater-hedgehog -f /app/compose/hedgehog.yml "
                "-f /hstate/client/runtime-compose.json ps",
            ],
        )
        # A second acceptance is refused once the configuration exists.
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.install(hedgehog, "hh1", "--accept", str(response), "--installed-version", "26.06.0", state=hstate)

    def test_responses_for_another_sensor_or_key_are_refused(self):
        hstate, mstate = self.tmp / "hstate", self.tmp / "mstate"
        hedgehog, malcolm = self.malcolm_root("hedgehog", "h"), self.malcolm_root("malcolm", "m")
        self.install(hedgehog, "hh1", state=hstate)
        self.install(malcolm, "malcolm", state=mstate)
        self.install(malcolm, "malcolm", "--issue", str(hstate / "client/hh1.csr"), state=mstate)
        response = mstate / "host/sensors/hh1.json"
        good = json.loads(response.read_text())
        self.euid = OWNER.pw_uid
        cases = (
            (dict(good, sensor="hh2"), "different sensor"),
            (dict(good, signing="xyz"), "Invalid manifest key"),
        )
        for changed, message in cases:
            response.write_text(json.dumps(changed))
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.install(hedgehog, "hh1", "--accept", str(response), "--installed-version", "26.06.0", state=hstate)
        (hstate / "client/tls/sensor.key").chmod(0o600)
        (hstate / "client/tls/sensor.key").unlink()
        setup.key(hstate / "client/tls/sensor.key", "EC")  # the Hedgehog's key changed after its request
        response.write_text(json.dumps(good))
        with self.assertRaisesRegex(ValueError, "different key"):
            self.install(hedgehog, "hh1", "--accept", str(response), "--installed-version", "26.06.0", state=hstate)
        with self.assertRaisesRegex(ValueError, "--installed-version"):
            self.install(hedgehog, "hh1", "--accept", str(response), "--installed-version", "26.6", state=hstate)


class RefusalTests(Installer):
    def test_preconditions(self):
        malcolm, hedgehog = self.malcolm_root("malcolm", "m"), self.malcolm_root("hedgehog", "h")
        state = self.tmp / "state"
        with self.assertRaisesRegex(ValueError, "Requires Linux amd64"):
            self.install(malcolm, "m", state=state, machine="aarch64")
        (malcolm / "config/process.env").write_text("MALCOLM_PROFILE=both\n")
        with self.assertRaisesRegex(ValueError, "Invalid MALCOLM_PROFILE"):
            self.install(malcolm, "m", state=state)
        (malcolm / "config/process.env").write_text("MALCOLM_PROFILE=malcolm\n")
        self.euid = OWNER.pw_uid
        with self.assertRaisesRegex(ValueError, "Run as root"):
            self.install(malcolm, "m", state=state)
        self.euid = 0
        with self.assertRaisesRegex(ValueError, "other profile"):
            self.install(hedgehog, "hh1", "--issue", "x.csr", state=state)
        with self.assertRaisesRegex(ValueError, "other profile"):
            self.install(malcolm, "m", "--accept", "x.json", state=state)
        with self.assertRaisesRegex(ValueError, "Invalid DNS name"):
            self.install(malcolm, "bad_name", state=state)


if __name__ == "__main__":
    unittest.main()
