from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_053_preflight import FIXTURES, cm
from test_051_migration import archive_env
import migration_native as native


class IsolatedMigrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.target = self.work / 'release'
        fixture = FIXTURES / 'v26.08.0'
        shutil.copytree(fixture, self.target)
        control = self.target / 'scripts/control.py'
        control.write_text(
            control.read_text().replace(
                'def checkEnvFilesAndValues():', '# updated\ndef checkEnvFilesAndValues():\n    pass', 1
            )
        )
        self.raw = {'config/' + path.stem: path.read_bytes() for path in (fixture / 'config').glob('*.env.example')}

    def test_unknown_function_uses_isolation_and_fails_closed(self):
        self.assertEqual(native.source_bindings(self.target)['native_semantics'], 'isolated')
        with (
            patch.object(native, '_isolated_command', return_value=['sandbox']) as launcher,
            patch.object(native.subprocess, 'run', return_value=subprocess.CompletedProcess(['sandbox'], 1)) as run,
            self.assertRaisesRegex(native.NativeMigrationError, 'Isolated migration failed'),
        ):
            native.simulate_native(self.target, self.raw)
        launcher.assert_called_once()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ['sandbox'])

    def test_unknown_function_requires_results_matching_model(self):
        backup = self.work / 'backup.tar.gz'
        archive_env(backup, self.raw)
        bindings = native.source_bindings(self.target)
        audit = self.work / 'audit'
        with patch.object(native, 'simulate_native', return_value={'bindings': bindings, 'snapshots': [{}]}):
            with self.assertRaisesRegex(cm.MigrationError, 'differs from the migration model'):
                cm.prepare(backup, self.target, audit)
        self.assertFalse(audit.exists())

    def test_unknown_function_can_prepare_on_matching_result(self):
        backup = self.work / 'backup.tar.gz'
        archive_env(backup, self.raw)
        fixture = FIXTURES / 'v26.08.0'
        live = self.work / 'live'
        shutil.copytree(fixture, live)
        for name, value in self.raw.items():
            (live / name).write_bytes(value)
        oracle = native.simulate_native(fixture, self.raw, passes=2)
        sandbox_result = {
            'snapshots': oracle['snapshots'][:1],
            'bindings': native.source_bindings(self.target),
        }
        audit = self.work / 'audit'
        with patch.object(native, 'simulate_native', side_effect=[sandbox_result, oracle]) as simulate:
            state = cm.prepare(backup, self.target, audit, root=live, profile='hedgehog')
        self.assertEqual(state['native_validation']['native_semantics'], 'isolated')
        self.assertEqual(simulate.call_args_list[0].kwargs['profile'], 'hedgehog')
        self.assertTrue(audit.is_dir())

    def test_unknown_upstream_function_in_real_namespace(self):
        if not Path('/usr/bin/bwrap').is_file():
            self.skipTest('Bubblewrap unavailable')
        probe = subprocess.run(
            [
                '/usr/bin/bwrap',
                '--unshare-all',
                '--unshare-user',
                '--disable-userns',
                '--ro-bind',
                '/',
                '/',
                '--',
                '/usr/bin/python3',
                '-I',
                '-c',
                'import dotenv, ruamel.yaml',
            ],
            capture_output=True,
            timeout=10,
        )
        if probe.returncode:
            self.skipTest('Bubblewrap namespaces or Debian Python dependencies unavailable')
        staged = self.work / 'probe'
        (staged / 'config').mkdir(parents=True)
        command = native._isolated_command(staged)
        check = subprocess.run(
            [
                *command[:-5],
                '-I',
                '-c',
                'import os; assert not os.path.exists("/etc/passwd"); open("/work/check", "w").close()',
            ],
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(check.returncode, 0, check.stderr.decode())
        self.assertEqual(native.simulate_native(self.target, self.raw)['bindings']['native_semantics'], 'isolated')
