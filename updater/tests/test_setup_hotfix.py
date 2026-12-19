"""Exercise bootstrap to the first PKI operation without Docker or host changes."""

from contextlib import redirect_stderr, redirect_stdout
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import setup


class StopAtKey(Exception):
    pass


class SetupBootstrapTests(unittest.TestCase):
    def test_both_profiles_reach_key_creation(self):
        for profile, role, leaf in [('malcolm', 'host', 'server'), ('hedgehog', 'client', 'sensor')]:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                root = base / 'Malcolm'
                (root / 'config').mkdir(parents=True)
                (root / 'config/process.env').write_text('MALCOLM_PROFILE=' + profile + '\n')
                state = base / 'state'
                with patch.object(setup, 'STATE', state), patch.object(
                    sys, 'argv', ['setup.py', '--root', str(root)]
                ), patch.object(setup.os, 'geteuid', return_value=0), patch.object(
                    setup.os, 'uname', return_value=SimpleNamespace(machine='x86_64', nodename='test-host')
                ), patch.object(
                    setup.os, 'umask'
                ), patch(
                    'privileges.installation_user',
                    return_value=SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_name='malcolm'),
                ), patch.object(
                    setup, 'key', side_effect=StopAtKey
                ) as key:
                    with self.assertRaises(StopAtKey):
                        setup.main()
                    key.assert_called_once_with(state / role / 'tls' / (leaf + '.key'), 'EC')

    def test_missing_feed_timer_is_skipped_and_existing_service_is_stopped(self):
        with patch.object(setup.subprocess, 'run') as run:
            run.side_effect = [SimpleNamespace(stdout='not-found\n'), SimpleNamespace(stdout='loaded\n'), None]
            setup.stop_legacy_units("feeds")
        self.assertEqual(
            [call.args[0] for call in run.call_args_list],
            [
                ['systemctl', 'show', '--property=LoadState', '--value', 'malcolm-updater-feeds.timer'],
                ['systemctl', 'show', '--property=LoadState', '--value', 'malcolm-updater-feeds.service'],
                ['systemctl', 'stop', 'malcolm-updater-feeds.service'],
            ],
        )

    def test_missing_activation_units_are_skipped(self):
        with patch.object(setup.subprocess, 'run', return_value=SimpleNamespace(stdout='not-found\n')) as run:
            setup.stop_legacy_units("activate")
        self.assertEqual(
            [call.args[0][-1] for call in run.call_args_list],
            [
                'malcolm-updater-activate.timer',
                'malcolm-updater-activate.service',
            ],
        )

    def test_sensor_startup_is_quiet_on_success_and_shows_failure(self):
        for status in (0, 1):
            with self.subTest(status=status), redirect_stdout(io.StringIO()) as out, redirect_stderr(
                io.StringIO()
            ) as err:
                result = subprocess.CompletedProcess(['docker'], status, 'startup output', 'startup diagnostics')
                with patch.object(setup.subprocess, 'run', return_value=result):
                    if status:
                        with self.assertRaises(subprocess.CalledProcessError):
                            setup.start_updater(['docker', 'compose'], {}, host=False)
                    else:
                        setup.start_updater(['docker', 'compose'], {}, host=False)
                self.assertEqual(out.getvalue(), result.stdout if status else '')
                self.assertEqual(err.getvalue(), result.stderr if status else '')

    def test_hostname_validation(self):
        self.assertEqual(setup.name('test-host.example'), 'test-host.example')
        with self.assertRaises(ValueError):
            setup.name('bad/name')
