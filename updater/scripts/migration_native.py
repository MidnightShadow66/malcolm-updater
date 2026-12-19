"""Run Malcolm's migration entry point against a private configuration copy.

Known functions use the existing bounded oracle. Changed functions and helpers
require a network-isolated Bubblewrap namespace with only a private writable
copy and read-only Python runtime files.
"""

import ast
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


class NativeMigrationError(ValueError):
    """The native simulation cannot establish an expected configuration."""


CONTROL_SEMANTICS = {
    '9acec021735473c76b0036c5643f6f56eb64b07f160b87f16a51ee5e5cb984d2': '26.06-26.09',
    '0f21d10a087c9347debecb96faa4d8f17c1ad47cbdc4f620e4f832c9ee11b948': '26.10',
}
REVIEWED_HELPERS = {
    'UpdateEnvFiles': '67b14b848b80e343047ae34cc46bfa726662620c4ea49e5f3a75666599dd0a2d',
    'EnvValue': '11afa4844a33fb1e2bead09f1d7d8cdd3ee080711b3140c2b545a070157d5e67',
    'get_iterable': 'a0725f56e844ef231e8a34e3b03c5f0e7c745329a97554a6a22d9c7b16b64959',
    'touch': '895e00ce3c216d71a1f94aa78fc10f5b7e0993fb00025ff7a6dd6b89f6acde65',
}
SOURCE_FUNCTIONS = {
    'control.py': ('checkEnvFilesAndValues',),
    'malcolm_common.py': ('EnvValue', 'UpdateEnvFiles'),
    'malcolm_utils.py': ('get_iterable', 'touch'),
}
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_CONFIG_BYTES = 16 * 1024 * 1024
MAX_FILE_BYTES = 1024 * 1024
MAX_FILES = 512
MAX_PASSES = 8
CONFIG_NAME = re.compile(r'config/[A-Za-z0-9][A-Za-z0-9_.-]*\.env\Z')


def _read_regular(root, path, limit=MAX_FILE_BYTES):
    root = Path(root)
    if root.is_symlink():
        raise NativeMigrationError('Symlink in migration source root is not supported')
    root = root.resolve()
    path = Path(path)
    try:
        relative = path.relative_to(root)
    except ValueError:
        raise NativeMigrationError('Migration source path is outside the release') from None
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise NativeMigrationError('Symlink in migration source is not supported')
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise NativeMigrationError('Migration source is irregular or too large')
            data = handle.read(limit + 1)
            if len(data) > limit:
                raise NativeMigrationError('Migration source exceeds its size limit')
            return data
    except OSError:
        raise NativeMigrationError('Migration source cannot be read safely') from None


def _extract_sources(new_root):
    root = Path(new_root).resolve()
    segments, file_hashes, function_hashes = {}, {}, {}
    for filename, names in SOURCE_FUNCTIONS.items():
        candidates = [root / 'scripts' / filename, root / filename]
        path = next((p for p in candidates if p.exists() or p.is_symlink()), candidates[0])
        data = _read_regular(root, path, MAX_SOURCE_BYTES)
        try:
            source = data.decode('utf-8')
            module = ast.parse(source)
        except (UnicodeError, SyntaxError):
            raise NativeMigrationError('Cannot parse the official migration source') from None
        file_hashes[path.relative_to(root).as_posix()] = hashlib.sha256(data).hexdigest()
        for name in names:
            found = []
            for node in module.body:
                if isinstance(node, ast.FunctionDef) and node.name == name:
                    if node.decorator_list:
                        raise NativeMigrationError('Decorated migration functions require review')
                    found.append(node)
                elif isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == name for t in node.targets
                ):
                    found.append(node)
            if len(found) != 1:
                raise NativeMigrationError('Missing or ambiguous native migration function')
            # Reparse only this source segment in the child. Never compile an
            # AST node retaining decorators or neighbouring top-level code.
            segment = ast.get_source_segment(source, found[0])
            digest = hashlib.sha256(segment.encode('utf-8')).hexdigest()
            segments[name] = segment
            function_hashes[name] = digest
    known_helpers = all(function_hashes[name] == value for name, value in REVIEWED_HELPERS.items())
    semantics = CONTROL_SEMANTICS.get(function_hashes['checkEnvFilesAndValues']) if known_helpers else None
    bindings = {
        'schema': 1,
        'native_semantics': semantics or 'isolated',
        'files': file_hashes,
        'functions': function_hashes,
    }
    return bindings, segments


def source_bindings(new_root):
    """Fingerprint the expected native entry points without executing release code."""
    bindings, _ = _extract_sources(new_root)
    return bindings


def verify_bindings(new_root, expected):
    """Reject modified source files, including changes outside extracted code."""
    actual = source_bindings(new_root)
    if actual != expected:
        raise NativeMigrationError('Official migration sources changed after planning')
    return actual


def _isolated_command(work):
    sandbox = Path('/usr/bin/bwrap')
    python = Path('/usr/bin/python3')
    if not sandbox.is_file() or not python.is_file():
        raise NativeMigrationError('Changed migration code requires Debian bubblewrap and system Python 3.')
    command = [
        str(sandbox),
        '--unshare-all',
        '--unshare-user',
        '--disable-userns',
        '--die-with-parent',
        '--new-session',
        '--cap-drop',
        'ALL',
        '--clearenv',
        '--setenv',
        'LANG',
        'C.UTF-8',
        '--setenv',
        'TMPDIR',
        '/work/tmp',
        '--ro-bind',
        '/usr/lib',
        '/usr/lib',
        '--ro-bind',
        str(python.resolve()),
        str(python),
        '--ro-bind',
        str(Path(__file__).resolve()),
        '/oracle.py',
        '--ro-bind',
        str(work / 'config'),
        '/input',
        '--size',
        str(4 * MAX_CONFIG_BYTES),
        '--tmpfs',
        '/work',
        '--chdir',
        '/work',
    ]
    if Path('/usr/lib64').is_dir():
        command += ['--ro-bind', '/usr/lib64', '/usr/lib64']
    for path in ('/lib', '/lib64'):
        if Path(path).exists():
            if Path(path).is_symlink():
                command += ['--symlink', os.readlink(path), path]
            else:
                command += ['--ro-bind', path, path]
    return [*command, '--remount-ro', '/', '--', str(python), '-I', '-B', '/oracle.py', '--isolated-child', '/work']


def simulate_native(new_root, original, *, passes=2, profile="malcolm"):
    """Return normalized ENV maps after each isolated native migration pass.

    ``original`` maps ``config/name.env`` to the original bytes. No secrets are
    logged. Returned snapshots contain values for in-memory comparison and must
    never be included in a public audit report.
    """
    if type(passes) is not int or not 1 <= passes <= MAX_PASSES:
        raise NativeMigrationError('Native simulation pass count is outside its bound')
    if not isinstance(original, dict) or len(original) > MAX_FILES:
        raise NativeMigrationError('Invalid native simulation input inventory')
    root = Path(new_root).resolve()
    bindings, segments = _extract_sources(root)
    inputs = {}
    for name, value in original.items():
        if not isinstance(name, str) or not CONFIG_NAME.fullmatch(name) or not isinstance(value, bytes):
            raise NativeMigrationError('Invalid configuration file in native simulation')
        if len(value) > MAX_FILE_BYTES:
            raise NativeMigrationError('Configuration file exceeds simulation size limit')
        inputs[name] = value
    config_dir = root / 'config'
    if not config_dir.is_dir() or config_dir.is_symlink():
        raise NativeMigrationError('Missing or unsafe target configuration templates')
    templates = sorted(config_dir.glob('*.env.example'))
    if len(templates) > MAX_FILES:
        raise NativeMigrationError('Too many target configuration templates')
    for path in templates:
        name = path.relative_to(root).as_posix()
        if not CONFIG_NAME.fullmatch(name[: -len('.example')]):
            raise NativeMigrationError('Invalid target configuration template name')
        inputs[name] = _read_regular(root, path)
    rules = config_dir / 'env-var-actions.yml'
    if rules.exists() or rules.is_symlink():
        inputs['config/env-var-actions.yml'] = _read_regular(root, rules)
    if sum(map(len, inputs.values())) > MAX_CONFIG_BYTES:
        raise NativeMigrationError('Configuration inventory exceeds simulation size limit')
    with tempfile.TemporaryDirectory(prefix='malcolm-migration-') as name:
        work = Path(name)
        os.chmod(work, 0o700)
        (work / 'config').mkdir(mode=0o700)
        (work / 'tmp').mkdir(mode=0o700)
        for relative, data in inputs.items():
            path = work / relative
            with path.open('xb') as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(data)
        payload = {'segments': segments, 'passes': passes, 'profile': profile or 'malcolm'}
        encoded = json.dumps(payload).encode('utf-8')
        if len(encoded) > MAX_SOURCE_BYTES:
            raise NativeMigrationError('Native migration payload exceeds its size limit')
        env = {'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8', 'PATH': os.defpath, 'TMPDIR': str(work / 'tmp')}
        isolated = bindings['native_semantics'] == 'isolated'
        command = (
            _isolated_command(work)
            if isolated
            else [sys.executable, '-I', '-B', str(Path(__file__).resolve()), '--native-child', str(work)]
        )
        with tempfile.TemporaryFile() as output:
            try:
                result = subprocess.run(
                    command,
                    input=encoded,
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    cwd=work,
                    env=env,
                    timeout=25,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                raise NativeMigrationError('Official migration simulation could not finish within its limits') from None
            if result.returncode:
                if isolated:
                    raise NativeMigrationError(
                        'Isolated migration failed. Verify Bubblewrap namespaces, system Python dependencies and release migration compatibility.'
                    )
                raise NativeMigrationError(
                    'Official migration simulation failed; verify Python dependencies and supported configuration syntax'
                )
            output.seek(0)
            limit = MAX_CONFIG_BYTES
            raw = output.read(limit + 1)
        if len(raw) > limit:
            raise NativeMigrationError('Native simulation result exceeds its bound')
        try:
            snapshots = json.loads(raw)
        except (ValueError, UnicodeError):
            raise NativeMigrationError('Invalid native simulation result') from None
        if not isinstance(snapshots, list) or len(snapshots) != passes:
            raise NativeMigrationError('Incomplete native simulation result')
        return {'snapshots': snapshots, 'bindings': bindings, 'passes': passes}


def _native_child(work, *, isolated=False):
    # Imports precede the filesystem guard. Release files are never imported.
    import collections
    from collections.abc import Iterable
    import datetime
    import enum
    import glob
    import logging
    import resource
    import shutil
    import types

    import dotenv
    import ruamel.yaml

    # ruamel imports its safe loader lazily. Load trusted dependencies before
    # the guard, then permit only configuration-copy reads during migration.
    native_yaml = ruamel.yaml.YAML(typ='safe', pure=True)
    native_yaml.load('warmup: {value: "ready"}\n')
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_CONFIG_BYTES, MAX_CONFIG_BYTES))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    os.umask(0o077)
    payload = json.loads(sys.stdin.buffer.read(MAX_SOURCE_BYTES))
    if type(payload.get('passes')) is not int or not 1 <= payload['passes'] <= MAX_PASSES:
        raise NativeMigrationError('Invalid child pass count')
    segments = payload.get('segments', {})
    expected_names = set(REVIEWED_HELPERS) | {'checkEnvFilesAndValues'}
    if set(segments) != expected_names:
        raise NativeMigrationError('Invalid child function inventory')
    for key, segment in segments.items():
        digest = hashlib.sha256(segment.encode('utf-8')).hexdigest()
        if key == 'checkEnvFilesAndValues':
            valid = digest in CONTROL_SEMANTICS
        else:
            valid = digest == REVIEWED_HELPERS[key]
        if not (valid or isolated):
            raise NativeMigrationError('Unreviewed child function')
    profile = payload.get('profile', 'malcolm')
    if profile not in ('malcolm', 'hedgehog'):
        raise NativeMigrationError('Invalid migration profile')
    work = Path(work).resolve()
    if isolated:
        shutil.copytree('/input', work / 'config')
        (work / 'tmp').mkdir()
    tempfile.tempdir = str(work / 'tmp')
    os.chdir(work)
    logging.disable(logging.CRITICAL)

    def contained(path):
        if isinstance(path, int):
            return  # descriptors can only originate in allowed opens
        try:
            candidate = Path(os.fsdecode(path))
            if not candidate.is_absolute():
                candidate = work / candidate
            candidate.resolve().relative_to(work)
        except (TypeError, ValueError):
            raise NativeMigrationError('Native simulation attempted a path outside its private copy') from None

    def audit(event, arguments):
        if event == 'open':
            contained(arguments[0])
        elif event in ('os.rename', 'os.link'):
            contained(arguments[0])
            contained(arguments[1])
        elif event in (
            'os.listdir',
            'os.scandir',
            'os.remove',
            'os.rmdir',
            'os.mkdir',
            'os.chmod',
            'os.utime',
            'os.chdir',
        ):
            if arguments[0] is not None:
                contained(arguments[0])
        elif event.startswith(('subprocess.', 'socket.', 'ctypes.')) or event in (
            'os.system',
            'os.fork',
            'os.forkpty',
            'os.posix_spawn',
            'os.symlink',
            'os.exec',
        ):
            raise NativeMigrationError('Native simulation attempted an external operation')

    class OrchestrationFramework(enum.Enum):
        DOCKER_COMPOSE = 1

    def failed_update(*args, **kwargs):
        raise NativeMigrationError('Native environment update failed')

    compose_bin = ('docker', 'compose')
    compose_file = str(work / 'docker-compose.yml')

    def offline_process(command, **kwargs):
        if command != [compose_bin, '--profile', profile, '-f', compose_file, 'ps', '--services', '--status=running']:
            raise NativeMigrationError('Native migration requested an unsupported external command')
        return 0, []

    scope = {
        'os': os,
        'shutil': shutil,
        'logging': logging,
        're': re,
        'glob': glob,
        'datetime': datetime,
        'stat': stat,
        'Iterable': Iterable,
        'namedtuple': collections.namedtuple,
        'args': types.SimpleNamespace(
            configDir=str(work / 'config'),
            noTmpDirOverride=True,
            composeProfile=profile,
            composeFile=compose_file,
            verbose=0,
        ),
        'dockerComposeBin': compose_bin,
        'orchMode': OrchestrationFramework.DOCKER_COMPOSE,
        'OrchestrationFramework': OrchestrationFramework,
        'dotenvImported': dotenv,
        # The reviewed function only requests YAML(typ='safe', pure=True).
        # Reuse that loader to avoid its constructor scanning installed package
        # directories after the private-copy filesystem guard is installed.
        'yamlImported': types.SimpleNamespace(YAML=lambda **kwargs: native_yaml),
        'GetMalcolmPath': lambda: str(work),
        'MalcolmTmpPath': str(work / 'tmp'),
        'DotEnvDynamic': lambda: dotenv,
        'log_level_is_debug': lambda value: False,
        'run_process': offline_process,
        'eprint': failed_update,
    }
    sys.addaudithook(audit)
    for key in ('EnvValue', 'get_iterable', 'touch', 'UpdateEnvFiles', 'checkEnvFilesAndValues'):
        exec(compile(segments[key], '<reviewed-malcolm-migration>', 'exec'), scope)
    snapshots = []
    for _ in range(payload['passes']):
        scope['checkEnvFilesAndValues']()
        snapshot = {}
        for path in sorted((work / 'config').glob('*.env')):
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
                raise NativeMigrationError('Invalid native simulation output file')
            snapshot[path.relative_to(work).as_posix()] = dict(dotenv.dotenv_values(path, interpolate=False))
        snapshots.append(snapshot)
    sys.stdout.write(json.dumps(snapshots, sort_keys=True))


if __name__ == '__main__':
    try:
        if len(sys.argv) != 3 or sys.argv[1] not in ('--native-child', '--isolated-child'):
            raise NativeMigrationError('This module is not a standalone migration command')
        _native_child(sys.argv[2], isolated=sys.argv[1] == '--isolated-child')
    except Exception:
        # Deliberately omit exception details: parsers may echo secret values.
        sys.stderr.write('Native migration simulation failed.\n')
        sys.exit(1)
