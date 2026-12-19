"""Characterisation tests for webbridge.main, per command (0.9.0, part C6 before splitting it up).

Each test pins what a command calls, what it prints, what it records in the decision log and when it is
refused. The backends are replaced; the bridge's own logic (locking, state checks, audit) runs for real.
"""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "scripts"))
import access  # noqa: E402
import application  # noqa: E402
import auto_install  # noqa: E402
import compression  # noqa: E402
import groups  # noqa: E402
import onboard  # noqa: E402
import overview  # noqa: E402
import permissions  # noqa: E402
import proxy_install  # noqa: E402
import release  # noqa: E402
import release_web  # noqa: E402
import sensors_web  # noqa: E402
import settings_web  # noqa: E402
import storage_web  # noqa: E402
import webbridge  # noqa: E402

QUESTION_ID = "a" * 32


class Bridge(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.results, self.state = self.root / "results", self.root / "jobs"
        self.active = False
        self.tmux_calls = []

        def tmux(*args, check=True):
            self.tmux_calls.append(args)
            if args[0] == "has-session":
                return types.SimpleNamespace(returncode=0 if self.active else 1)
            return types.SimpleNamespace(returncode=0, stdout="pane text\n")

        user = types.SimpleNamespace(pw_uid=os.geteuid())
        for name, value in (
            ("RESULTS", self.results),
            ("STATE", self.state),
            ("installation_user", lambda root: user),
            ("detect_profile", lambda root: "malcolm"),
            ("tmux", tmux),
            ("ROOT", self.root / "Malcolm"),
        ):
            self.patch(webbridge, name, value)
        self.patch(os, "umask", lambda mask: 0o022)

    def patch(self, target, name, value=None):
        patcher = patch.object(target, name, MagicMock() if value is None else value)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def bridge(self, *args, data=None):
        stdin = json.dumps(data) if isinstance(data, dict) else (data or "")
        with patch.object(sys, "stdin", io.StringIO(stdin)), patch("sys.stdout", new_callable=io.StringIO) as out:
            webbridge.main(list(args))
        text = out.getvalue().strip()
        return json.loads(text) if text.startswith(("{", "[")) else text

    def log(self):
        path = self.results / "decisions.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class AccessTests(Bridge):
    def test_only_the_installation_user_on_malcolm(self):
        self.patch(webbridge, "detect_profile", lambda root: "hedgehog")
        with self.assertRaisesRegex(ValueError, "Malcolm installation user"):
            self.bridge("storage")

    def test_unknown_commands_and_wrong_state_are_refused(self):
        for args in (["nope"], ["start"], ["start", "99"], ["run", "99"], ["decision"], ["storage", "x"]):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "Invalid action or session state"):
                self.bridge(*args)
        self.active = True
        with self.assertRaisesRegex(ValueError, "Invalid action or session state"):
            self.bridge("start", "5", data=dict(release="26.10.0"))

    def test_the_results_directory_must_be_private(self):
        self.results.mkdir(mode=0o755)
        self.results.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "Invalid persistent state directory"):
            self.bridge("storage")


class ReadCommandTests(Bridge):
    def test_read_commands_print_their_backend(self):
        cases = (
            ("storage", storage_web, "inventory", dict(rows=[1])),
            ("sensors", sensors_web, "sensors", dict(sensors=[])),
            ("settings", settings_web, "overview", dict(settings={})),
            ("trust-profile", settings_web, "trust_profile", dict(ca="x")),
            ("profiles", settings_web, "profiles", dict(Always={})),
        )
        for command, module, name, value in cases:
            with self.subTest(command=command):
                self.patch(module, name, MagicMock(return_value=value))
                self.assertEqual(self.bridge(command), value)
        self.assertEqual(self.log(), [])

    def test_enrollment(self):
        self.patch(onboard, "pending", MagicMock(return_value=[1]))
        self.patch(settings_web, "window", MagicMock(return_value=dict(open=False)))
        self.assertEqual(self.bridge("enrollment"), dict(pending=[1], window=dict(open=False)))

    def test_releases_reads_the_source_and_needs_no_lock(self):
        available = self.patch(release, "available", MagicMock(return_value=["26.10.0"]))
        self.assertEqual(self.bridge("releases", data=dict(source="/srv/offline")), ["26.10.0"])
        available.assert_called_once_with(Path("/srv/offline"))
        self.bridge("releases", data=dict(source=""))
        self.assertIsNone(available.call_args.args[0])
        self.assertFalse((self.state / "lock").exists())

    def test_management_log(self):
        self.patch(webbridge, "management_log", MagicMock(return_value=["line"]))
        self.assertEqual(self.bridge("management-log"), ["line"])

    def test_status_idle_and_interrupted(self):
        self.results.mkdir(mode=0o700)
        (self.results / "last.json").write_text(json.dumps(dict(result="Action started", running=True, output="old")))
        self.patch(overview, "rows", MagicMock(return_value=[["hh1"]]))
        self.patch(webbridge, "clock", MagicMock(return_value=dict(zone="UTC")))
        self.patch(settings_web, "tcp_lp_warning", MagicMock(return_value=None))
        self.patch(webbridge.subprocess, "check_output", MagicMock(return_value='[{"version": "26.10.0"}]'))
        status = self.bridge("status")
        self.assertEqual(
            status,
            dict(release_states=[{"version": "26.10.0"}], rows=[["hh1"]], active=False, output="old", transfer=None,
                 result="Action interrupted; inspect Malcolm and the upgrade files.", question=None,
                 clock=dict(zone="UTC"), tcp_lp=None),
        )  # fmt: skip
        self.assertEqual(webbridge.subprocess.check_output.call_args.args[0][-1], "idle")

    def test_status_while_a_job_runs_shows_progress_and_the_open_question(self):
        self.active = True
        self.results.mkdir(mode=0o700)
        qdir = self.state / "question-x"
        qdir.mkdir(parents=True)
        (self.state / "question-dir").write_text(str(qdir))
        question = dict(id=QUESTION_ID, kind="confirm", title="t", message="m", default="", choices=[])
        (qdir / "question.json").write_text(json.dumps(question))
        self.patch(webbridge, "pane", MagicMock(return_value="Verifying SHA-256: 50.0% (5.0 / 10.0 MB)"))
        self.patch(overview, "rows", MagicMock(return_value=[]))
        self.patch(webbridge, "clock", MagicMock(return_value={}))
        self.patch(settings_web, "tcp_lp_warning", MagicMock(return_value=None))
        self.patch(webbridge.subprocess, "check_output", MagicMock(side_effect=OSError("down")))
        status = self.bridge("status")
        self.assertEqual(status["transfer"], ["Verifying SHA-256", "50.0", "5.0", "10.0"])
        self.assertEqual(status["question"], question)
        self.assertEqual(status["release_states"], [])  # a failing release list is not fatal
        self.assertEqual(webbridge.subprocess.check_output.call_args.args[0][-1], "active")
        (self.results / ("answered-" + QUESTION_ID)).write_text("continue")
        self.assertIsNone(self.bridge("status")["question"])


class ManagementCommandTests(Bridge):
    def test_release_and_sensor_decisions_are_recorded(self):
        action = self.patch(release_web, "action", MagicMock(return_value=dict(done=["hh1"], skipped=[])))
        self.active = True  # sensor decisions stay available while a Malcolm job runs
        self.bridge("release-grant", data=dict(sensors=["hh1"], manifest="m", hours=24, code="secret"))
        action.assert_called_with("release-grant", dict(sensors=["hh1"], manifest="m", hours=24, code="secret"), None)
        self.bridge("release-grant-install", data=dict(sensors=["hh1"], manifest="m", hours=24))
        decision = action.call_args.args[2]
        self.assertRegex(decision, "^[a-f0-9]{32}$")
        self.bridge("targets")
        self.bridge("sensor-preview", data=dict(code="x"))
        log = self.log()
        self.assertEqual([e["action"] for e in log], ["release-grant", "release-grant-install"])
        self.assertNotIn("code", log[0])  # never codes or secrets
        self.assertEqual(log[1]["decision"], decision)
        self.assertEqual({e["kind"] for e in log} | {e["user"] for e in log}, {"management", "updater-admin"})

    def test_settings_commands_reconcile_the_firewall_when_access_changes(self):
        reconcile = self.patch(access, "reconcile")
        for command, name in (("settings-save", "save"), ("window-open", "set_window"), ("profile-save", "save_profile"),
                              ("profile-delete", "delete_profile")):  # fmt: skip
            self.patch(settings_web, name, MagicMock(return_value=dict(ok=command)))
        self.patch(settings_web, "assign", MagicMock(return_value=dict(ok="assign")))
        self.patch(webbridge, "fingerprints", MagicMock(return_value=["fp1"]))
        self.assertEqual(self.bridge("settings-save", data=dict(timezone="UTC")), dict(ok="settings-save"))
        self.assertEqual(reconcile.call_count, 1)
        self.bridge("window-open")
        settings_web.set_window.assert_called_with(True)
        self.assertEqual(reconcile.call_count, 2)
        self.bridge("profile-save", data=dict(name="Sat", policy={}))
        self.bridge("profile-delete", data=dict(name="Sat"))
        self.bridge("policy-assign", data=dict(sensors=["hh1"], policy="Sat"))
        settings_web.assign.assert_called_with(["fp1"], "Sat")
        self.assertEqual(reconcile.call_count, 2)
        self.assertEqual([e["action"] for e in self.log()],
                         ["settings-save", "window-open", "profile-save", "profile-delete", "policy-assign"])  # fmt: skip

    def test_window_close(self):
        self.patch(access, "reconcile")
        self.patch(settings_web, "set_window", MagicMock(return_value={}))
        self.bridge("window-close")
        settings_web.set_window.assert_called_with(False)
        access.reconcile.assert_called_once()

    def test_groups(self):
        for name in ("create", "rename", "delete", "assign"):
            self.patch(groups, name)
        self.patch(groups, "load", MagicMock(return_value={"b": [], "A": []}))
        self.patch(webbridge, "fingerprints", MagicMock(return_value=["fp1"]))
        self.assertEqual(self.bridge("groups"), dict(groups=["A", "b"]))
        self.bridge("group-create", data=dict(name="A"))
        groups.create.assert_called_with("A")
        self.bridge("group-rename", data=dict(old="A", new="B"))
        groups.rename.assert_called_with("A", "B")
        self.bridge("group-delete", data=dict(name="B"))
        groups.delete.assert_called_with("B")
        self.bridge("group-assign", data=dict(sensors=["hh1"], add=["A"]))
        groups.assign.assert_called_with(["fp1"], ["A"], [])
        self.assertEqual(
            [e["action"] for e in self.log()], ["group-create", "group-rename", "group-delete", "group-assign"]
        )

    def test_compression_settings_and_save(self):
        self.patch(compression, "settings", MagicMock(return_value=dict(level=6)))
        self.patch(compression, "effective", MagicMock(return_value=dict(threads=2)))
        self.assertEqual(self.bridge("compression-settings"), dict(settings=dict(level=6), effective=dict(threads=2)))
        self.patch(compression, "save_settings", MagicMock(return_value=dict(level=9)))
        self.assertEqual(self.bridge("compression-save", data=dict(level=9))["settings"], dict(level=9))
        [entry] = self.log()
        self.assertEqual({k: entry[k] for k in ("kind", "user", "settings")},
                         dict(kind="compression-settings", user="updater-admin", settings=dict(level=9)))  # fmt: skip
        self.active = True
        with self.assertRaisesRegex(ValueError, "Another management action is running"):
            self.bridge("compression-save", data=dict(level=1))

    def test_release_delete_waits_for_a_running_job(self):
        delete = self.patch(storage_web, "delete", MagicMock(return_value=dict(removed=1)))
        self.assertEqual(self.bridge("release-delete", data=dict(kind="archive")), dict(removed=1))
        delete.assert_called_once_with(dict(kind="archive"))
        self.active = True
        with self.assertRaisesRegex(ValueError, "Another management action is running"):
            self.bridge("release-delete", data=dict(kind="archive"))

    def test_auto_install_records_each_event_and_reports_errors(self):
        def step(menu, log):
            log(dict(action="release-install", sensor="hh1"))
            return []

        self.patch(auto_install, "step", step)
        self.bridge("auto-install")
        self.assertEqual([(e["user"], e["action"]) for e in self.log()], [("automatic", "release-install")])
        # Not under the bridge lock: a pass that fetches files from GitHub must not block the UI.
        locked = []
        real = webbridge.fcntl.flock
        with patch.object(webbridge.fcntl, "flock", lambda f, op: locked.append(Path(f.name).name) or real(f, op)):
            self.bridge("auto-install")
        self.assertEqual(locked, ["auto-install.lock"])
        self.patch(auto_install, "step", MagicMock(return_value=["fp1: broken", "fp2: gone"]))
        with self.assertRaisesRegex(ValueError, "fp1: broken; fp2: gone"):
            self.bridge("auto-install")


class StartTests(Bridge):
    def setUp(self):
        super().setUp()
        self.patch(release, "version")
        self.patch(webbridge, "release_ready", MagicMock(return_value=True))
        self.repair = self.patch(permissions, "repair_updater_env")

    def start(self, job, **options):
        self.bridge("start", job, data=options if options or job != "7" else None)
        return json.loads((self.state / "options.json").read_text()) if (self.state / "options.json").exists() else None

    def test_install_starts_a_tmux_job_with_validated_options(self):
        options = self.start("5", release="v26.10.0", timeout=600, source="")
        self.assertEqual(options, dict(release="26.10.0", source="", timeout=600))
        self.repair.assert_called_once()
        new = [c for c in self.tmux_calls if c[0] == "new-session"][0]
        self.assertEqual(new[-2:], ("run", "5"))
        last = json.loads((self.results / "last.json").read_text())
        self.assertEqual((last["result"], last["running"]), ("Action started", True))
        [entry] = self.log()
        self.assertEqual({k: entry[k] for k in ("kind", "job", "user", "release")},
                         dict(kind="job-start", job="5", user="updater-admin", release="26.10.0"))  # fmt: skip
        self.assertTrue(Path((self.state / "question-dir").read_text()).is_dir())

    def test_option_validation(self):
        cases = (
            ("5", dict(release="latest"), "Select a prepared release"),
            ("13", dict(release=""), "Select a release"),
            ("9", dict(release="latest"), "Select the installed release"),
            ("8", dict(release="26.10.0", timeout=10), "30–7200 seconds"),
            ("8", dict(release="26.10.0", timeout=True), "30–7200 seconds"),
            ("8", dict(release="26.10.0", source="relative"), "Offline directory missing"),
        )
        for job, options, message in cases:
            with self.subTest(job=job, options=options), self.assertRaisesRegex(ValueError, message):
                self.start(job, **options)
        self.patch(webbridge, "release_ready", MagicMock(return_value=False))
        with self.assertRaisesRegex(ValueError, "prepare it again"):
            self.start("5", release="26.10.0")
        self.assertFalse([c for c in self.tmux_calls if c[0] == "new-session"])

    def test_runtime_checks_ignore_the_source_and_prepare_takes_latest(self):
        self.assertEqual(self.start("9", release="26.10.0", source="/srv")["source"], "")
        self.assertEqual(self.start("8", release="")["release"], "latest")
        self.repair.assert_not_called()

    def test_prepare_and_install_records_its_decision(self):
        options = self.start("13", release="26.10.0")
        self.assertRegex(options["decision"], "^[a-f0-9]{32}$")
        self.assertEqual([(e["kind"], e.get("action") or e.get("job")) for e in self.log()],
                         [("management", "prepare-install"), ("job-start", "13")])  # fmt: skip
        self.assertEqual(self.log()[0]["decision"], options["decision"])
        self.repair.assert_called_once()

    def test_prepare_and_install_is_not_logged_when_it_cannot_start(self):
        self.repair.side_effect = PermissionError("Malcolm .env not writable")
        with self.assertRaises(PermissionError):
            self.start("13", release="26.10.0")
        self.assertEqual(self.log(), [])

    def test_a_job_without_options_and_old_answers_are_cleared(self):
        self.results.mkdir(mode=0o700)
        (self.results / "answered-old").write_text("x")
        self.assertIsNone(self.start("7"))
        self.assertFalse((self.results / "answered-old").exists())
        self.assertIsNone(self.log()[0]["release"])


class DecisionTests(Bridge):
    def setUp(self):
        super().setUp()
        self.active = True
        self.results.mkdir(mode=0o700)
        self.qdir = self.state / "question-x"
        self.qdir.mkdir(parents=True)
        (self.state / "question-dir").write_text(str(self.qdir))
        question = dict(id=QUESTION_ID, kind="confirm", title="t", message="m", default="", choices=[])
        (self.qdir / "question.json").write_text(json.dumps(question))

    def test_an_answer_is_claimed_recorded_and_forwarded_once(self):
        self.bridge("decision", data=dict(id=QUESTION_ID, action="continue"))
        self.assertEqual((self.results / ("answered-" + QUESTION_ID)).read_text(), "continue")
        [entry] = self.log()
        self.assertEqual({k: entry[k] for k in ("id", "kind", "action", "user")},
                         dict(id=QUESTION_ID, kind="confirm", action="continue", user="updater-admin"))  # fmt: skip
        answer = json.loads((self.qdir / f"answer-{QUESTION_ID}.json").read_text())
        self.assertEqual(answer, dict(id=QUESTION_ID, action="continue", value=None))
        with self.assertRaisesRegex(ValueError, "no longer active"):
            self.bridge("decision", data=dict(id=QUESTION_ID, action="continue"))

    def test_refusals(self):
        with self.assertRaisesRegex(ValueError, "no longer active"):
            self.bridge("decision", data=dict(id="b" * 32, action="continue"))
        with self.assertRaisesRegex(ValueError, "Invalid decision"):
            self.bridge("decision", data=dict(id=QUESTION_ID, action="maybe"))
        (self.results / ("answered-" + QUESTION_ID)).write_text("continue")
        with self.assertRaisesRegex(ValueError, "already submitted"):
            self.bridge("decision", data=dict(id=QUESTION_ID, action="continue"))
        self.assertEqual(self.log(), [])


class RunTests(Bridge):
    def setUp(self):
        super().setUp()
        self.results.mkdir(mode=0o700)
        self.qdir = self.state / "question-x"
        self.qdir.mkdir(parents=True)
        (self.qdir / "question.json").write_text("{}")
        (self.state / "question-dir").write_text(str(self.qdir))
        (self.state / "options.json").write_text(json.dumps(dict(release="26.10.0", source="/srv", timeout=600)))
        self.action = self.patch(overview.menu, "application_action")
        (self.root / "Malcolm").mkdir()
        (self.root / "Malcolm/docker-compose.yml").write_text("services: {}")
        for name in ("refresh_group", "self_test", "probe_from_nginx"):
            self.patch(proxy_install, name)
        self.patch(proxy_install, "managed_mounts", MagicMock(return_value=True))
        self.patch(os, "environ", dict(os.environ))

    def run_job(self, job):
        with patch("builtins.print"):
            self.bridge("run", job)
        return json.loads((self.results / "last.json").read_text())

    def test_install_runs_the_host_action_and_the_proxy_steps(self):
        self.assertEqual(self.run_job("5"), dict(result="Action completed", output="pane text", running=False))
        self.action.assert_called_once_with("host", "/srv", "26.10.0", approved=True)
        self.assertEqual(os.environ["MALCOLM_UPDATER_STARTUP_TIMEOUT"], "600")
        self.assertEqual(os.environ["MALCOLM_UPDATER_WEB"], "1")
        proxy_install.refresh_group.assert_called_once()
        proxy_install.probe_from_nginx.assert_called_once()
        self.assertFalse(self.qdir.exists())  # the question directory is cleaned up

    def test_job_mapping(self):
        for job, step in (("6", "prepare-sensors"), ("8", "prepare-host")):
            self.qdir.mkdir(exist_ok=True)
            self.run_job(job)
            self.assertEqual(self.action.call_args.args[:3], (step, "/srv", "26.10.0"))
        self.qdir.mkdir(exist_ok=True)
        self.run_job("7")
        self.action.assert_called_with("install-sensors", approved=True)
        proxy_install.refresh_group.assert_not_called()

    def test_runtime_checks_run_runtime_validation(self):
        run = self.patch(webbridge.subprocess, "run")
        for job, mode, retry in (("9", "all", False), ("10", "all", True), ("11", "configuration", False),
                                 ("12", "runtime", False)):  # fmt: skip
            self.qdir.mkdir(exist_ok=True)
            self.run_job(job)
            command = run.call_args.args[0]
            self.assertEqual(command[2:7], [str(HERE / "scripts/runtime_validation.py"), "--release", "26.10.0",
                                            "--timeout", "600"])  # fmt: skip
            self.assertEqual(command[8], mode)
            self.assertEqual(command[-1] == "--retry-start", retry)
        self.assertEqual(proxy_install.self_test.call_count, 2)  # 9 and 10
        self.assertEqual(proxy_install.refresh_group.call_count, 1)  # 10

    def test_prepare_and_install(self):
        (self.state / "options.json").write_text(json.dumps(dict(release="26.10.0", source="", timeout=900,
                                                                 decision="e" * 32)))  # fmt: skip
        # The gate is bound as a default argument at definition time, so it is replaced there.
        with patch.object(webbridge.prepare_and_install, "__defaults__", (lambda tag: True,)):
            self.assertEqual(self.run_job("13")["result"], "Action completed")
        self.assertEqual([c.args[0] for c in self.action.call_args_list], ["prepare-host", "host"])
        proxy_install.refresh_group.assert_called_once()

    def test_failures_end_with_a_status_not_an_exception(self):
        self.action.side_effect = subprocess.CalledProcessError(4, ["fleet.py"])
        self.assertEqual(self.run_job("5")["result"],
                         "Action stopped (exit 4). See the cause in the job output.")  # fmt: skip
        self.qdir.mkdir()
        self.action.side_effect = OSError("disk")
        self.assertEqual(self.run_job("8")["result"], "Action failed: disk")
        self.qdir.mkdir()
        self.action.side_effect = KeyboardInterrupt()
        self.assertEqual(self.run_job("8")["result"], "Action failed: ")
        self.qdir.mkdir()
        self.action.side_effect = webbridge.Stopped("Prepare & install stopped during the preparation: exit 3")
        self.assertEqual(self.run_job("8")["result"], "Prepare & install stopped during the preparation: exit 3")
        self.qdir.mkdir()
        self.action.side_effect = None
        self.patch(overview, "ACTIONS", {"14": ("x", MagicMock(side_effect=ValueError("other")))})
        self.patch(webbridge, "VALID", webbridge.VALID | {"14"})
        self.assertEqual(self.run_job("14")["result"], "Action failed: other")


if __name__ == "__main__":
    unittest.main()
