"""0.9.0: Download & install for Hedgehogs, with the installation signed automatically after SHA-256 confirmation."""

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import urllib.error
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "scripts"))
import agent_wire  # noqa: E402
import application  # noqa: E402
import auto_install  # noqa: E402
import install_jobs  # noqa: E402
import overview  # noqa: E402
import privileges  # noqa: E402
import release_web  # noqa: E402
import settings_web  # noqa: E402
import webbridge  # noqa: E402
import webserver  # noqa: E402

GIB = 2**30
DECISION = "d" * 32


def openssl(*args):
    return subprocess.run(["openssl", *args], capture_output=True, check=True).stdout


class Fleet(unittest.TestCase):
    """A Malcolm catalogue with a signed Hedgehog release and joined Hedgehogs."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.host = self.root / "host"
        self.catalog = self.host / "catalog"
        for sub in ("sensors", "receipts/locks", "private", "catalog/agents", "catalog/policies"):
            (self.host / sub).mkdir(parents=True)
        key = self.host / "private/release.key"
        openssl("genpkey", "-algorithm", "ED25519", "-out", key)
        self.public = openssl("pkey", "-in", key, "-pubout", "-outform", "DER")[-32:].hex()
        archive = self.root / "hedgehog_26.09.0_images.tar.xz"
        archive.write_bytes(os.urandom(70000))
        self.mid = subprocess.check_output(
            [sys.executable, HERE / "scripts/catalog.py", "--root", self.catalog, "package", "--archive", archive,
             "--expected-sha256", hashlib.sha256(archive.read_bytes()).hexdigest(), "--key", key,
             "--product", "hedgehog", "--architecture", "amd64", "--version", "26.09.0"],
            text=True,
        ).strip()  # fmt: skip
        self.catalog.joinpath("settings.json").write_text(json.dumps(dict(timezone="UTC")))
        for name, attr in (("HOST", self.host), ("CATALOG", self.catalog)):
            self.start(patch.object(overview.menu, name, attr))
        self.start(patch.object(settings_web, "CATALOG", self.catalog))
        self.start(patch.object(settings_web, "SETTINGS", self.catalog / "settings.json"))
        # The installer's estimate needs a real image archive; a fixed 8 GiB plus the 10 GiB reserve here.
        self.start(patch.object(application, "runtime_requirement", return_value=(8 * GIB, 10 * GIB)))
        self.fp = {}

    def start(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def join(self, name, agent=True, report=True, state_free=100 * GIB, docker_free=100 * GIB):
        cert = self.host / "sensors" / (name + ".pem")
        key = self.root / (name + ".key")
        openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-keyout", key,
                "-out", cert, "-subj", "/CN=" + name, "-days", "2")  # fmt: skip
        fp = hashlib.sha256(openssl("x509", "-in", cert, "-outform", "DER")).hexdigest()
        if agent:
            (self.catalog / "agents" / (fp + ".json")).write_text(json.dumps(dict(sensor=name)))
        if report:
            disk = dict(state_free=state_free, docker_free=docker_free)
            self.report(fp, version="26.06.0", disk=disk)
        self.fp[name] = fp
        return fp

    def report(self, fp, **values):
        path = self.host / "receipts" / (fp + ".agent.json")
        current = json.loads(path.read_text()) if path.exists() else {}
        path.write_text(json.dumps({**current, "at": int(time.time()), **values}))

    def approve(self, *names, hours=168):
        return release_web.action(
            "release-grant-install", dict(sensors=list(names), manifest=self.mid, hours=hours), DECISION
        )

    def confirm(self, name):
        """The sender's receipt: the Hedgehog reported its staged, SHA-256-verified archive."""
        fp = self.fp[name]
        manifest = dict(overview.menu.releases())[self.mid]
        receipt = dict(sensor=name, fingerprint=fp, manifest=self.mid, sha256=manifest["sha256"])
        (self.host / "receipts" / f"{fp}-{self.mid}.json").write_text(json.dumps(receipt))

    def install_window(self, open_now):
        today = time.gmtime().tm_wday
        days = list(range(7)) if open_now else [(today + 3) % 7]
        windows = [dict(type=t, days=days if t == "install" else list(range(7)), start="00:00", end="24:00",
                        rate=0, unit="kbit", mb=0) for t in ("download", "install")]  # fmt: skip
        policy = dict(windows=windows, capacity_kbit=0, mb_day=0, mb_month=0, billing_day=1, yield_traffic=True,
                      dscp=True, keep_previous=True, drop_archive=True)  # fmt: skip
        for fp in self.fp.values():
            (self.catalog / "policies" / (fp + ".json")).write_text(json.dumps(policy))

    def record(self, name):
        return auto_install.current(overview.menu, self.fp[name])

    def job(self, name):
        path = self.catalog / "installation-decisions" / f"{self.fp[name]}-{self.mid}.job"
        return json.loads(bytes.fromhex(json.loads(path.read_text())["manifest_hex"])) if path.exists() else None


def fake_publish_job(menu, sensor, fp, mid, manifest, grant, operator):
    """Stands in for the real signing in the tests that are about when it happens (see RealSigningTests)."""
    job = dict(id=os.urandom(16).hex(), sensor=sensor, fingerprint=fp, manifest=mid, operator=operator,
               expires=min(grant["expires_unix"], int(time.time()) + 86400))  # fmt: skip
    path = menu.CATALOG / "installation-decisions" / f"{fp}-{mid}.job"
    path.write_text(json.dumps(dict(manifest_hex=json.dumps(job).encode().hex(), signature_hex="")))


class ApprovalTests(Fleet):
    def test_approval_with_valid_and_invalid_conditions_in_bulk(self):
        self.join("hh-ok")
        self.join("hh-quiet", report=False)  # never reported
        self.join("hh-full", state_free=1 * GIB)  # too little space for the download
        self.join("hh-old", agent=False)  # no pull agent: cannot install by itself
        down = self.join("hh-down")
        self.report(down, version=None)  # stack not running
        result = self.approve("hh-ok", "hh-quiet", "hh-full", "hh-old", "hh-down", "hh-unknown")
        self.assertEqual(result["done"], ["hh-ok"])
        reasons = {item["sensor"]: item["reason"] for item in result["skipped"]}
        self.assertIn("not reported yet", reasons["hh-quiet"])
        self.assertIn("free for the download", reasons["hh-full"])
        self.assertIn("no pull agent", reasons["hh-old"])
        self.assertIn("stack is not running", reasons["hh-down"])
        self.assertIn("Unknown Hedgehog", reasons["hh-unknown"])
        record = self.record("hh-ok")
        grant = json.loads((self.catalog / "approvals" / (self.fp["hh-ok"] + ".json")).read_text())
        # One validity for both steps.
        self.assertEqual((record["decision"], record["expires_unix"]), (DECISION, grant["expires_unix"]))
        self.assertAlmostEqual(grant["expires_unix"], time.time() + 168 * 3600, delta=5)
        self.assertIsNone(self.record("hh-old"))
        # The separate buttons still work for an older agent.
        self.assertEqual(release_web.action("release-grant", dict(sensors=["hh-old"], manifest=self.mid, hours=1))["done"], ["hh-old"])  # fmt: skip

    def test_hours_and_decision_are_required(self):
        self.join("hh1")
        for hours in (0, 8761, "168"):
            self.assertIn("1 to 8760", self.approve("hh1", hours=hours)["skipped"][0]["reason"])
        with self.assertRaisesRegex(ValueError, "decision id"):
            release_web.action("release-grant-install", dict(sensor="hh1", manifest=self.mid, hours=1), None)

    def test_a_plain_download_approval_ends_the_combined_one(self):
        self.join("hh1")
        self.approve("hh1")
        release_web.action("release-grant", dict(sensor="hh1", manifest=self.mid, hours=24))
        self.assertIsNone(self.record("hh1"))
        self.assertEqual(list((self.catalog / "installation-decisions").glob("*.auto.json")), [])


class AutomaticInstallationTests(Fleet):
    def setUp(self):
        super().setUp()
        self.start(patch.object(install_jobs, "publish_job", side_effect=fake_publish_job))
        self.join("hh1")
        self.install_window(True)
        self.approve("hh1")

    def step(self):
        events = []
        self.assertEqual(auto_install.step(overview.menu, events.append), [])
        return events

    def test_installs_after_sha256_confirmation_and_not_before(self):
        self.assertEqual(self.step(), [])
        self.assertIsNone(self.job("hh1"))
        self.assertEqual(overview.sensor_row(self.host / "sensors/hh1.pem", dict(overview.menu.releases()))[3],
                         "Download & install approved")  # fmt: skip
        self.confirm("hh1")
        [event] = self.step()
        job = self.job("hh1")
        self.assertEqual(event, dict(action="release-install", sensor="hh1", manifest=self.mid, decision=DECISION,
                                     job=job["id"]))  # fmt: skip
        self.assertEqual(job["operator"], "updater-admin")
        self.assertIsNone(self.record("hh1")["before"])  # no job existed when it was approved
        self.assertEqual(self.step(), [])  # signed once; waits for the Hedgehog

    def test_waits_for_the_install_window(self):
        self.install_window(False)
        self.confirm("hh1")
        self.assertEqual(self.step(), [])
        self.assertIsNone(self.job("hh1"))
        self.install_window(True)
        self.assertEqual(len(self.step()), 1)

    def test_too_little_docker_space_holds_with_one_log_line(self):
        self.report(self.fp["hh1"], disk=dict(state_free=100 * GIB, docker_free=12 * GIB))
        self.confirm("hh1")
        [event] = self.step()
        self.assertEqual(event["action"], "install-held")
        self.assertIn("needs 18.0 GiB free for Docker images, has 12.0 GiB", event["reason"])
        self.assertEqual((event["need"], event["has"]), (18 * GIB, 12 * GIB))
        self.assertEqual(self.step(), [])  # not logged again every minute
        self.assertIsNone(self.job("hh1"))
        self.assertEqual(self.record("hh1")["held"]["reason"], event["reason"])
        # Free space that moves a little is shown, but not logged again.
        self.report(self.fp["hh1"], disk=dict(state_free=100 * GIB, docker_free=int(11.9 * GIB)))
        self.assertEqual(self.step(), [])
        self.assertEqual(self.record("hh1")["held"]["has"], int(11.9 * GIB))
        self.report(self.fp["hh1"], disk=dict(state_free=100 * GIB, docker_free=50 * GIB))
        [event] = self.step()
        self.assertEqual(event["action"], "release-install")
        self.assertNotIn("held", self.record("hh1"))

    def test_revocation_between_download_and_installation(self):
        self.confirm("hh1")
        release_web.action("sensor-revoke", dict(sensors=["hh1"]))
        self.assertIsNone(self.record("hh1"))
        self.assertEqual(self.step(), [])
        self.assertIsNone(self.job("hh1"))

    def test_revocation_withdraws_a_signed_job_that_has_not_started(self):
        self.confirm("hh1")
        self.step()
        release_web.action("sensor-revoke", dict(sensors=["hh1"]))
        self.assertIsNone(self.job("hh1"))
        self.assertEqual(self.step(), [])

    def test_expired_validity(self):
        fp = self.fp["hh1"]
        for path in (
            self.catalog / "approvals" / (fp + ".json"),
            auto_install.record_path(overview.menu, fp, self.mid),
        ):
            path.write_text(json.dumps(dict(json.loads(path.read_text()), expires_unix=int(time.time()) - 1)))
        self.confirm("hh1")
        self.assertIsNone(self.record("hh1"))
        self.assertEqual(self.step(), [])
        self.assertIsNone(self.job("hh1"))

    def test_a_failed_installation_is_not_retried_by_itself(self):
        self.confirm("hh1")
        self.step()
        job = self.job("hh1")
        outcome = self.host / "receipts" / f"{self.fp['hh1']}-{self.mid}.job.json"
        outcome.write_text(json.dumps(dict(id=job["id"], result="failed", reason="no space")))
        self.assertEqual(self.step(), [])
        self.assertEqual(self.job("hh1")["id"], job["id"])

    def outcome(self, job, result="failed"):
        path = self.host / "receipts" / f"{self.fp['hh1']}-{self.mid}.job.json"
        path.write_text(json.dumps(dict(id=job["id"], result=result, reason="no space")))

    def install(self):
        """*Approve installation* (or *Retry installation*) by the administrator."""
        release_web.action("release-install", dict(sensor="hh1", manifest=self.mid))
        return self.job("hh1")

    def test_a_job_the_administrator_signed_during_this_approval_ends_it(self):
        # Also the state after a crash between signing and updating the record: the job is not in it.
        self.install_window(False)
        self.confirm("hh1")
        self.outcome(self.install())
        self.install_window(True)
        self.assertEqual(self.step(), [])

    def test_a_retry_by_the_administrator_is_not_logged_as_automatic(self):
        self.confirm("hh1")
        self.step()
        self.outcome(self.job("hh1"))
        retry = self.install()
        self.assertEqual(self.step(), [])  # waits for the Hedgehog; no automatic event
        self.assertEqual(self.job("hh1")["id"], retry["id"])

    def test_a_job_that_expired_before_it_ran_is_signed_again(self):
        self.confirm("hh1")
        self.step()
        path = self.catalog / "installation-decisions" / f"{self.fp['hh1']}-{self.mid}.job"
        expired = dict(self.job("hh1"), expires=int(time.time()) - 1)
        path.write_text(json.dumps(dict(manifest_hex=json.dumps(expired).encode().hex(), signature_hex="")))
        [event] = self.step()
        self.assertNotEqual(event["job"], expired["id"])

    def test_a_job_from_before_this_approval_does_not_end_it(self):
        self.confirm("hh1")
        self.step()
        earlier = self.job("hh1")
        self.outcome(earlier)
        self.approve("hh1")  # Download & install again, after the failure
        self.assertEqual(self.record("hh1")["before"], earlier["id"])
        [event] = self.step()
        self.assertNotEqual(event["job"], earlier["id"])

    def test_an_approval_changed_while_signing_signs_nothing(self):
        self.confirm("hh1")

        def meanwhile(menu, fp):
            release_web.action("release-grant", dict(sensor="hh1", manifest=self.mid, hours=24))
            return True

        with patch.object(auto_install, "in_install_window", meanwhile):
            self.assertEqual(self.step(), [])
        self.assertIsNone(self.job("hh1"))
        self.assertEqual(list((self.catalog / "installation-decisions").glob("*.auto.json")), [])

    def test_a_receipt_for_another_release_is_refused(self):
        receipt = self.host / "receipts" / f"{self.fp['hh1']}-{self.mid}.json"
        self.confirm("hh1")
        receipt.write_text(json.dumps(dict(json.loads(receipt.read_text()), sha256="0" * 64)))
        [event] = self.step()
        self.assertEqual((event["action"], event["reason"]), ("install-held", "Receipt does not match approval"))
        self.assertIsNone(self.job("hh1"))

    def test_failures_to_fetch_the_files_hold_with_the_reason(self):
        self.confirm("hh1")
        offline = urllib.error.URLError("GitHub unreachable")
        with patch.object(install_jobs, "publish_job", side_effect=offline):
            [event] = self.step()
            self.assertEqual((event["action"], event["reason"]), ("install-held", "<urlopen error GitHub unreachable>"))
            self.assertNotIn("need", event)  # Docker figures belong to the disk problem only
            self.assertEqual(self.step(), [])  # the same reason is not logged again
        with patch.object(install_jobs, "publish_job", side_effect=ValueError("The Hedgehog has not reported")):
            [event] = self.step()  # another reason is
            self.assertEqual(event["reason"], "The Hedgehog has not reported")
        [event] = self.step()
        self.assertEqual(event["action"], "release-install")

    def test_a_deleted_release_holds_instead_of_failing_every_minute(self):
        self.confirm("hh1")
        with patch.object(overview.menu, "releases", return_value=[]):
            [event] = self.step()
            self.assertEqual(event["reason"], "The release is no longer in the catalogue")
            self.assertEqual(self.step(), [])

    def test_an_unreadable_combined_approval_keeps_the_row(self):
        auto_install.record_path(overview.menu, self.fp["hh1"], self.mid).write_text("not json")
        with patch("builtins.print"):
            row = overview.sensor_row(self.host / "sensors/hh1.pem", dict(overview.menu.releases()))
        self.assertEqual(row[3], "Download approved")

    def test_one_failing_hedgehog_does_not_stop_the_others(self):
        self.join("hh2")
        self.install_window(True)
        self.approve("hh2")
        self.confirm("hh1")
        self.confirm("hh2")
        (self.host / "receipts" / (self.fp["hh1"] + ".agent.json")).write_text("not json")
        events = []
        errors = auto_install.step(overview.menu, events.append)
        self.assertEqual([e["sensor"] for e in events], ["hh2"])
        self.assertEqual(len(errors), 1)
        self.assertIn(self.fp["hh1"], errors[0])

    def test_state_is_only_in_files(self):
        # A restart of the management backend is a new process: the next pass goes on from the files.
        self.confirm("hh1")
        script = (
            "import sys; sys.path.insert(0, sys.argv[1]); import overview, auto_install;"
            "overview.menu.HOST = overview.menu.Path(sys.argv[2]); overview.menu.CATALOG = overview.menu.HOST / 'catalog';"
            "print(auto_install.current(overview.menu, sys.argv[3])['decision'])"
        )
        output = subprocess.check_output([sys.executable, "-c", script, HERE / "scripts", self.host, self.fp["hh1"]])
        self.assertEqual(output.decode().strip(), DECISION)
        self.assertEqual(len(self.step()), 1)


class PeriodicTaskTests(unittest.TestCase):
    def test_a_failing_or_hanging_run_does_not_end_the_task(self):
        runs = [subprocess.TimeoutExpired("x", 1), types.SimpleNamespace(returncode=1, stderr="boom"),
                types.SimpleNamespace(returncode=0, stderr="")]  # fmt: skip
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 3:
                raise StopIteration

        with patch.object(webserver.subprocess, "run", side_effect=runs) as run, patch.object(
            webserver.time, "sleep", side_effect=sleep
        ), patch("builtins.print") as printed, self.assertRaises(StopIteration):
            webserver.every_minute("auto-install", ["x"], 600)
        self.assertEqual(run.call_count, 3)
        self.assertEqual(sleeps, [60, 60, 60])
        self.assertEqual(printed.call_count, 2)

    def test_auto_install_is_not_reachable_over_http(self):
        self.assertNotIn("auto-install", webserver.READ | webserver.WRITE)
        self.assertIn("release-grant-install", webserver.WRITE)

    @patch.dict(webserver.last_warning, clear=True)
    def test_warnings_of_successful_runs_reach_the_journal(self):
        runs = [types.SimpleNamespace(returncode=0, stderr='{"event": "firewall_changed"}\n')]
        with patch.object(webserver.subprocess, "run", side_effect=runs), patch.object(
            webserver.time, "sleep", side_effect=StopIteration
        ), patch("builtins.print") as printed, self.assertRaises(StopIteration):
            webserver.every_minute("firewall reconcile", ["x"], 180)
        printed.assert_called_once_with('firewall reconcile: {"event": "firewall_changed"}', flush=True)
        with patch("builtins.print") as printed:
            webserver.journal_warnings(["sensors"], types.SimpleNamespace(returncode=0, stderr=b"x.json unreadable\n"))
            webserver.journal_warnings(["sensors"], types.SimpleNamespace(returncode=1, stderr=b"failed"))
        printed.assert_called_once_with("sensors: x.json unreadable", flush=True)
        # The same warning on every poll is written once; a change, or a return after a clean run, again.
        with patch("builtins.print") as printed:
            for stderr in (b"x.json unreadable\n", b"x.json unreadable\n", b"", b"x.json unreadable\n", b"y.json"):
                webserver.journal_warnings(["sensors"], types.SimpleNamespace(returncode=0, stderr=stderr))
        self.assertEqual([c.args[0] for c in printed.call_args_list], ["sensors: x.json unreadable", "sensors: y.json"])


class DecisionLogTests(Fleet):
    def setUp(self):
        super().setUp()
        self.start(patch.object(install_jobs, "publish_job", side_effect=fake_publish_job))
        results = self.root / "results"
        results.mkdir(mode=0o700)
        (self.root / "jobs").mkdir()
        user = types.SimpleNamespace(pw_uid=os.geteuid())
        for name, value in (("RESULTS", results), ("STATE", self.root / "jobs"),
                            ("installation_user", lambda root: user), ("detect_profile", lambda root: "malcolm"),
                            ("tmux", lambda *a, **k: types.SimpleNamespace(returncode=1))):  # no job running; fmt: skip
            self.start(patch.object(webbridge, name, value))
        self.join("hh1")
        self.join("hh2")
        self.install_window(True)

    def bridge(self, *args, data=None):
        with patch.object(sys, "stdin", io.StringIO(json.dumps(data) if data else "")), patch("builtins.print"):
            webbridge.main(list(args))

    def test_one_line_for_the_decision_and_one_per_automatic_installation(self):
        self.bridge("release-grant-install", data=dict(sensors=["hh1", "hh2"], manifest=self.mid, hours=48))
        self.confirm("hh1")
        self.bridge("auto-install")
        lines = [json.loads(line) for line in (self.root / "results/decisions.jsonl").read_text().splitlines()]
        decision, automatic = lines
        self.assertEqual(
            {k: decision[k] for k in ("kind", "user", "action", "sensors", "manifest", "hours", "done")},
            dict(kind="management", user="updater-admin", action="release-grant-install", sensors=["hh1", "hh2"],
                 manifest=self.mid, hours=48, done=["hh1", "hh2"]),
        )  # fmt: skip
        self.assertRegex(decision["decision"], "^[a-f0-9]{32}$")
        self.assertEqual((automatic["user"], automatic["action"], automatic["sensor"], automatic["decision"]),
                         ("automatic", "release-install", "hh1", decision["decision"]))  # fmt: skip
        self.assertIn("automatic  release-install", webbridge.management_log()[0])


class PrepareAndInstallTests(unittest.TestCase):
    """Malcolm's Prepare & install (job 13): installs only when the release is READY TO INSTALL."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.results = Path(scratch.name)
        patcher = patch.object(webbridge, "RESULTS", self.results)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.options = dict(release="26.10.0", source="", timeout=900, decision="e" * 32)

    def run_job(self, ready, failing=None):
        calls = []

        def action(step, source=None, release=None, approved=False):
            calls.append((step, release, approved))
            if step == failing:
                raise subprocess.CalledProcessError(3, ["fleet.py", step])

        with patch.object(overview.menu, "application_action", side_effect=action):
            try:
                webbridge.prepare_and_install(self.options, ready=lambda tag: ready)
                error = None
            except webbridge.Stopped as exc:
                error = str(exc)
        log = [json.loads(line) for line in (self.results / "decisions.jsonl").read_text().splitlines()]
        return calls, error, [(e["user"], e["action"], e.get("phase")) for e in log], log

    def test_ready_to_install_leads_to_the_installation(self):
        calls, error, log, entries = self.run_job(ready=True)
        self.assertIsNone(error)
        self.assertEqual(calls, [("prepare-host", "26.10.0", True), ("host", "26.10.0", True)])
        self.assertEqual(log, [("automatic", "install-malcolm", None)])
        self.assertEqual(entries[0]["decision"], "e" * 32)

    def test_not_ready_after_preparation_stops_without_installing(self):
        calls, error, log, _ = self.run_job(ready=False)
        self.assertEqual(calls, [("prepare-host", "26.10.0", True)])
        self.assertIn("stopped during the preparation: the release is not READY TO INSTALL", error)
        self.assertEqual(log, [("automatic", "prepare-install-stopped", "preparation")])

    def test_failed_preparation_stops_without_installing(self):
        calls, error, log, _ = self.run_job(ready=True, failing="prepare-host")
        self.assertEqual([c[0] for c in calls], ["prepare-host"])
        self.assertIn("stopped during the preparation: exit 3", error)
        self.assertEqual(log, [("automatic", "prepare-install-stopped", "preparation")])

    def test_audit_failed_during_installation_is_reported_as_where_it_stopped(self):
        # The installation's configuration audit (FAILED) ends fleet.py host with an error, as today.
        calls, error, log, _ = self.run_job(ready=True, failing="host")
        self.assertEqual([c[0] for c in calls], ["prepare-host", "host"])
        self.assertIn("stopped during the installation: exit 3", error)
        self.assertEqual(
            log, [("automatic", "install-malcolm", None), ("automatic", "prepare-install-stopped", "installation")]
        )

    def test_a_programming_error_is_logged_but_not_reported_as_a_normal_stop(self):
        with patch.object(overview.menu, "application_action", side_effect=TypeError("bug")):
            with self.assertRaises(TypeError):
                webbridge.prepare_and_install(self.options, ready=lambda tag: True)
        [entry] = [json.loads(line) for line in (self.results / "decisions.jsonl").read_text().splitlines()]
        self.assertEqual(
            (entry["action"], entry["phase"], entry["reason"]), ("prepare-install-stopped", "preparation", "TypeError")
        )


class RealSigningTests(Fleet):
    """The automatic route with the real publish_job and signature, up to a job the Hedgehog accepts."""

    def test_job_signed_after_confirmation_passes_the_agents_checks(self):
        fp = self.join("hh1")
        self.install_window(True)
        cache, offline = self.root / "cache", self.root / "offline"
        prepared = cache / "26.09.0" / "hedgehog"
        prepared.mkdir(parents=True)
        offline.mkdir()
        zips = {}
        for version, folder in (("26.06.0", offline), ("26.09.0", prepared)):
            name = f"malcolm-{version}-docker_install.zip"
            data = os.urandom(4096)
            (folder / name).write_bytes(data)
            zips[version] = dict(name=name, size=len(data), sha256=hashlib.sha256(data).hexdigest())
        new = zips["26.09.0"]
        plan = dict(offline=str(offline), assets={new["name"]: dict(size=new["size"], sha256=new["sha256"])})
        (prepared / "release-plan.json").write_text(json.dumps(plan))
        old = zips["26.06.0"]
        asset = dict(name=old["name"], size=old["size"], digest="sha256:" + old["sha256"])
        (offline / "release-26.06.0.json").write_text(json.dumps(dict(tag_name="v26.06.0", assets=[asset])))
        # Only the switch to the installation user (runuser, needs root) for the cache lookup is replaced.
        self.start(patch.object(privileges, "as_user", lambda command, root: ["echo", str(cache)]))
        self.approve("hh1")
        self.confirm("hh1")
        events = []
        errors = auto_install.step(overview.menu, events.append)
        self.assertEqual((errors, [e["action"] for e in events]), ([], ["release-install"]))
        raw = (self.catalog / "installation-decisions" / f"{fp}-{self.mid}.job").read_bytes()
        _, job = agent_wire.unseal(raw, self.public)  # the agent's signature check with Malcolm's public key
        # The agent's own checks (sensor_agent.cycle) for a Hedgehog running 26.06.0.
        self.assertEqual((job["fingerprint"], job["sensor"], job["source"], job["target"], job["manifest"]),
                         (fp, "hh1", "26.06.0", "26.09.0", self.mid))  # fmt: skip
        self.assertRegex(job["id"], "^[a-f0-9]{32}$")
        self.assertGreater(job["expires"], time.time())
        self.assertEqual(job["sha256"], dict(overview.menu.releases())[self.mid]["sha256"])
        self.assertEqual(job["zips"]["26.09.0"]["sha256"], new["sha256"])
        self.assertEqual(job["operator"], "updater-admin")


class HeaderVersionTests(unittest.TestCase):
    def test_header_carries_the_release_version(self):
        # app.js reads the version from the header ("updater X") for the installer name in Add Hedgehog.
        version = (HERE / "VERSION").read_text().strip()
        self.assertIn(f"<small>updater {version}</small>", (HERE / "web/index.html").read_text())


if __name__ == "__main__":
    unittest.main()
