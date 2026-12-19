"""Exercise the real installer against private, non-operational setup fixtures."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

APP = Path(__file__).resolve().parents[1]
PYTHON = Path('/usr/bin/python3')


@unittest.skipUnless(PYTHON.is_file() and shutil.which('bash'), 'requires the target Linux Python and shell')
class InstallationBytecodeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.scratch = Path(temporary.name)
        self.root = self.scratch / 'installation'
        self.scripts = self.root / 'scripts'
        self.scripts.mkdir(parents=True)
        shutil.copyfile(APP / 'install.sh', self.root / 'install.sh')
        self.environment = {name: value for name, value in os.environ.items() if not name.startswith('PYTHON')}
        self.environment['PYTHONDONTWRITEBYTECODE'] = '1'
        self.marker = self.scripts / 'installation_version_marker.py'
        old_source = b"VERSION = '0.5.1'\n"
        new_source = b"VERSION = '0.5.2'\n"
        self.assertEqual(len(old_source), len(new_source))
        self.marker.write_bytes(old_source)
        os.utime(self.marker, (0, 0))
        subprocess.run(
            [
                str(PYTHON),
                '-I',
                '-c',
                'import py_compile, sys; '
                'py_compile.compile(sys.argv[1], doraise=True, '
                'invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)',
                str(self.marker),
            ],
            check=True,
            capture_output=True,
            env=self.environment,
            timeout=10,
        )
        self.marker.write_bytes(new_source)
        os.utime(self.marker, (0, 0))
        self.cache = next(self.scripts.glob('__pycache__/installation_version_marker.*.pyc'))
        # This setup fixture only records its imported version. It has no Docker,
        # service, network or production path operations.
        (self.scripts / 'setup.py').write_text(
            'from pathlib import Path\n'
            'from installation_version_marker import VERSION\n'
            'Path(__file__).with_name("setup-executed.txt").write_text(VERSION)\n'
            'print(VERSION)\n'
        )
        files = ('install.sh', 'scripts/setup.py', 'scripts/installation_version_marker.py')
        (self.root / 'SHA256SUMS').write_text(
            ''.join(hashlib.sha256((self.root / name).read_bytes()).hexdigest() + '  ' + name + '\n' for name in files)
        )

    def stale_version(self):
        return subprocess.run(
            [str(PYTHON), '-B', '-c', 'from installation_version_marker import VERSION; print(VERSION)'],
            cwd=self.scripts,
            env=self.environment,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()

    def invoke_installer(self):
        return subprocess.run(
            ['bash', str(self.root / 'install.sh')],
            cwd=self.scratch,
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_installer_uses_new_same_sized_source_despite_matching_old_timestamp_cache(self):
        self.assertEqual(self.stale_version(), '0.5.1')
        self.assertIn(b'0.5.2', self.marker.read_bytes())
        outside = self.scratch / 'outside-installation'
        outside.mkdir()
        outside_cache = outside / 'untouched.pyc'
        outside_cache.write_bytes(b'outside cache must remain unchanged')
        (self.scripts / 'outside-cache').symlink_to(outside, target_is_directory=True)
        result = self.invoke_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '0.5.2')
        self.assertEqual((self.scripts / 'setup-executed.txt').read_text(), '0.5.2')
        self.assertEqual(outside_cache.read_bytes(), b'outside cache must remain unchanged')

    def test_failed_checksums_preserve_source_and_cache_and_do_not_execute_setup(self):
        self.assertEqual(self.stale_version(), '0.5.1')
        manifest = self.root / 'SHA256SUMS'
        manifest.write_text(manifest.read_text().replace('  scripts/setup.py', '  scripts/absent-setup.py'))
        before = {path.relative_to(self.root): path.read_bytes() for path in self.root.rglob('*') if path.is_file()}
        result = self.invoke_installer()
        self.assertNotEqual(result.returncode, 0)
        after = {path.relative_to(self.root): path.read_bytes() for path in self.root.rglob('*') if path.is_file()}
        self.assertEqual(before, after)
        self.assertTrue(self.cache.is_file())
        self.assertFalse((self.scripts / 'setup-executed.txt').exists())
        self.assertEqual(self.stale_version(), '0.5.1')
