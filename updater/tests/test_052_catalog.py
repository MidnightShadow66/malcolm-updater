"""Catalog launch must not rely on cwd imports or inherited Python search paths.

CLI tests execute the real release script against an offline filename inventory.
HTTP tests use the actual handler with an in-memory transport, not a live socket.
No test contacts GitHub, starts Docker, or requires administrator privileges.
"""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
SCRIPT = APP / 'scripts/release.py'
sys.path.insert(0, str(APP / 'scripts'))
import webserver


class CatalogCliTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cwd = self.root / 'unrelated-working-directory'
        self.cwd.mkdir()
        self.catalog = self.root / 'offline'
        self.catalog.mkdir()
        for version in ('26.08.0', '26.10.0'):
            folder = self.catalog / version
            folder.mkdir()
            # available() inventories names; preparation validates ZIP contents.
            (folder / f'malcolm-{version}-docker_install.zip').write_bytes(b'filename-inventory-fixture')
        (self.catalog / '26.09.0').mkdir()  # No application file: not a release.
        (self.catalog / 'not-a-release').mkdir()
        self.expected = {
            'versions': ['26.10.0', '26.08.0'],
            'cached': False,
            'stale': False,
            'fetched': None,
            'retry_at': 0,
            'message': '',
        }

    def invoke(self, *, environment=None, action='web-catalog'):
        child_environment = os.environ.copy()
        child_environment.update(environment or {})
        return subprocess.run(
            [sys.executable, '-I', '-B', str(SCRIPT), action],
            cwd=self.cwd,
            env=child_environment,
            input=json.dumps({'source': str(self.catalog)}),
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )

    def assert_catalog(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertEqual(json.loads(result.stdout), self.expected)

    def test_offline_catalog_executes_outside_scripts_working_directory(self):
        self.assertNotEqual(self.cwd.resolve(), SCRIPT.parent.resolve())
        self.assert_catalog(self.invoke())

    def test_python_safe_path_does_not_break_direct_catalog_execution(self):
        self.assert_catalog(self.invoke(environment={'PYTHONSAFEPATH': '1'}))

    def test_isolated_execution_ignores_shadow_release_and_json_modules(self):
        shadow = self.root / 'untrusted-pythonpath'
        shadow.mkdir()
        for directory in (shadow, self.cwd):
            for name in ('release', 'json'):
                (directory / (name + '.py')).write_text(
                    'from pathlib import Path\n'
                    'Path(__file__).with_suffix(".used").write_text("unexpected import")\n'
                    'raise RuntimeError("shadow module executed")\n'
                )
        self.assert_catalog(self.invoke(environment={'PYTHONPATH': str(shadow), 'PYTHONSAFEPATH': '1'}))
        self.assertEqual(list(shadow.glob('*.used')), [])
        self.assertEqual(list(self.cwd.glob('*.used')), [])

    def test_unsupported_cli_action_returns_nonzero(self):
        result = self.invoke(action='unsupported-action')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertIn('usage:', result.stderr)
        self.assertIn('unsupported-action', result.stderr)


class CatalogRouteTests(unittest.TestCase):
    def request(self, *, token='', origin='https://malcolm.test'):
        class Transport:
            def __init__(self, request):
                self.input = io.BytesIO(request)
                self.output = io.BytesIO()

            def settimeout(self, _):
                pass

            def makefile(self, _mode, _buffering=None):
                return self.input

            def sendall(self, data):
                self.output.write(data)

        body = json.dumps({'args': ['releases'], 'input': json.dumps({'source': '/offline-fixture'})}).encode()
        headers = (
            'POST /api HTTP/1.1\r\nHost: malcolm.test\r\n'
            f'Origin: {origin}\r\nX-Updater: 1\r\nX-Updater-Session: {token}\r\n'
            f'Content-Length: {len(body)}\r\nContent-Type: application/json\r\n\r\n'
        ).encode()
        transport = Transport(headers + body)
        webserver.Handler(transport, ('local', 0), None)
        return transport.output.getvalue()

    def test_authenticated_route_drops_privileges_and_executes_absolute_script_isolated(self):
        result = SimpleNamespace(returncode=0, stdout=b'{"versions": []}')
        with patch.object(webserver, 'sessions', {'valid': float('inf')}), patch.object(
            webserver, 'bridge_result', return_value=result
        ) as bridge, patch.object(
            webserver, 'as_user', side_effect=lambda cmd, *a, **k: ['RUN-AS-INSTALLATION-USER', *cmd]
        ):
            response = self.request(token='valid')
        self.assertIn(b'200', response.splitlines()[0])
        self.assertTrue(response.endswith(result.stdout))
        bridge.assert_called_once()
        args, command, payload = bridge.call_args.args
        self.assertEqual(args, ['releases'])
        self.assertEqual(
            command,
            [
                'RUN-AS-INSTALLATION-USER',
                '/usr/bin/python3',
                '-I',
                '-B',
                str(webserver.APP / 'scripts/release.py'),
                'web-catalog',
            ],
        )
        self.assertTrue(Path(command[-2]).is_absolute())
        self.assertNotIn('-c', command)
        self.assertEqual(json.loads(payload), {'source': '/offline-fixture'})

    def test_unauthenticated_request_does_not_launch_catalog_worker(self):
        with patch.object(webserver, 'sessions', {}), patch.object(webserver, 'bridge_result') as bridge:
            response = self.request()
        self.assertIn(b'403', response.splitlines()[0])
        bridge.assert_not_called()

    def test_authenticated_cross_origin_request_does_not_launch_catalog_worker(self):
        with patch.object(webserver, 'sessions', {'valid': float('inf')}), patch.object(
            webserver, 'bridge_result'
        ) as bridge:
            response = self.request(token='valid', origin='https://other.example')
        self.assertIn(b'403', response.splitlines()[0])
        bridge.assert_not_called()
