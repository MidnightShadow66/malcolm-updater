import errno, http.client, json, hashlib, socket, sys, tempfile, threading, unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'scripts'))
import application as app, compose_merge as cm, lifecycle, webserver
from transfer_guard import hold, busy


class SemanticTests(unittest.TestCase):
    def test_api_command_and_local_restart(self):
        base = 'services:\n  api:\n    image: ghcr.io/idaholab/malcolm/api:26.08.0\n    command: gunicorn --bind 0:5000 manage:app\n    restart: "no"\n'
        local = base.replace('"no"', '"always"')
        target = base.replace('26.08.0', '26.10.0').replace(
            '0:5000 manage:app', '0:5000 --workers 2 --threads 4 manage:app'
        )
        r = cm.load(cm.combine(base, local, target))['services']['api']
        self.assertEqual(r['restart'], 'always')
        self.assertEqual(r['command'], 'gunicorn --bind 0:5000 --workers 2 --threads 4 manage:app')
        self.assertTrue(r['image'].endswith(':26.10.0'))

    def test_keyed_ports_and_mounts(self):
        b = 'services:\n  api:\n    ports: ["127.0.0.1:5000:5000"]\n    volumes: ["/a:/a:ro"]\n'
        l = b.replace('127.0.0.1', '0.0.0.0').replace('/a:/a:ro', '/custom:/a:ro')
        t = b.replace('5000:5000"]', '5000:5000", "6000:6000"]').replace('/a:/a:ro"]', '/a:/a:ro", "/b:/b:ro"]')
        r = cm.load(cm.combine(b, l, t))['services']['api']
        self.assertEqual(r['ports'], ['0.0.0.0:5000:5000', '6000:6000'])
        self.assertEqual(r['volumes'], ['/custom:/a:ro', '/b:/b:ro'])

    def test_both_edit_same_mount_blocked(self):
        b = 'services:\n  api:\n    volumes: ["/a:/dest"]\n'
        with self.assertRaisesRegex(cm.Conflict, 'services.api.volumes./dest'):
            cm.combine(b, b.replace('/a:', '/local:'), b.replace('/a:', '/target:'))

    def test_secret_values_redacted(self):
        b = 'services:\n  api:\n    environment: {TOKEN: baseSecret}\n'
        with self.assertRaises(cm.Conflict) as e:
            cm.combine(b, b.replace('baseSecret', 'localSecret'), b.replace('baseSecret', 'targetSecret'))
        self.assertNotIn('Secret', str(e.exception))
        self.assertIn('services.api.environment.TOKEN', str(e.exception))

    def test_removed_changed_service_blocked(self):
        b = 'services: {api: {restart: "no"}}\n'
        l = b.replace('"no"', '"always"')
        t = 'services: {}\n'
        with self.assertRaises(cm.Conflict):
            cm.combine(b, l, t)

    def test_duplicate_key_rejected(self):
        with self.assertRaises(Exception):
            cm.combine('services: {}\nservices: {}\n', 'services: {}\n', 'services: {}\n')

    def test_compose_post_migration_check(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'live'
            target = Path(d) / 'target'
            root.mkdir()
            target.mkdir()
            (target / 'docker-compose.yml').write_text('services: {api: {restart: "always"}}\n')
            (root / 'docker-compose.yml').write_text('services:\n  api:\n    restart: always\n')
            app.verify_compose_values(root, target)
            (root / 'docker-compose.yml').write_text('services: {api: {restart: "no"}}\n')
            with self.assertRaises(app.Abort):
                app.verify_compose_values(root, target)

    def test_staged_validation_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'docker-compose.yml').write_text('services: {}')
            with patch.object(app.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stderr='secret')):
                with self.assertRaises(app.Abort) as e:
                    app.validate_staged_compose(root, root, 'malcolm')
                self.assertNotIn('secret', str(e.exception))


class GuardTests(unittest.TestCase):
    def test_cross_fd_transfer_lock(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'locks').mkdir()
            mid = 'a' * 64
            with hold(root, mid):
                self.assertTrue(busy(root, mid))
                with self.assertRaises(BlockingIOError):
                    with hold(root, mid, exclusive=True, nonblocking=True):
                        pass
            self.assertFalse(busy(root, mid))

    def test_symlink_lock_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'locks').mkdir()
            (root / 'locks' / ('a' * 64)).symlink_to('/etc/passwd')
            with self.assertRaises(OSError):
                busy(root, 'a' * 64)

    def test_lifecycle_rejects_restarted_updater(self):
        with patch.object(lifecycle, 'inspect', return_value=('id', 'different', 1)):
            with self.assertRaises(ValueError):
                lifecycle.verify(Path('/tmp'), 'malcolm', ('id', 'original', 0))

    def test_lifecycle_project_isolation(self):
        c = {
            'Id': 'abcd',
            'Config': {'Labels': {'com.docker.compose.project': 'malcolm', 'com.docker.compose.service': 'updater'}},
            'State': {'Running': True, 'StartedAt': 'time'},
        }
        with patch.object(
            lifecycle.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=json.dumps([c]))
        ):
            with self.assertRaises(ValueError):
                lifecycle.inspect(Path('/tmp'), 'malcolm')


class ManagementTests(unittest.TestCase):
    def test_content_removed(self):
        self.assertFalse((APP / 'scripts/content.py').exists())
        self.assertNotIn('Detection Content', (APP / 'web/index.html').read_text())
        self.assertFalse(any('content' in c or 'zeek-' in c for c in webserver.READ | webserver.WRITE))

    def test_unix_socket_and_authentication(self):
        class UnixHTTP(http.client.HTTPConnection):
            def connect(self):
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.settimeout(self.timeout)
                self.sock.connect(str(path))

        with tempfile.TemporaryDirectory() as d:
            state = Path(d)
            path = state / 'web.sock'
            # Test the operating-system capability separately; server failures still fail the test.
            probe_path = state / 'probe.sock'
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.bind(str(probe_path))
            except OSError as exc:
                if exc.errno in (errno.EPERM, errno.EACCES, errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
                    self.skipTest('runtime does not permit local Unix socket transport: ' + errno.errorcode[exc.errno])
                raise
            finally:
                probe_path.unlink(missing_ok=True)
            pw = 'local-test-password'
            salt = b'abcdefghijklmnop'
            (state / 'account.json').write_text(
                json.dumps(
                    {'salt': salt.hex(), 'hash': hashlib.scrypt(pw.encode(), salt=salt, n=16384, r=8, p=1).hex()}
                )
            )
            server = webserver.Server(str(path), webserver.Handler)
            self.assertEqual(server.socket.family, socket.AF_UNIX)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(webserver, 'STATE', state), patch.object(webserver, 'sessions', {}), patch.object(
                    webserver, 'attempts', []
                ):

                    def request(args, input=None, session='', origin='https://malcolm.test'):
                        conn = UnixHTTP('malcolm.test', timeout=5)
                        body = json.dumps({'args': args, 'input': input})
                        conn.request(
                            'POST',
                            '/api',
                            body,
                            {
                                'Content-Type': 'application/json',
                                'Origin': origin,
                                'X-Updater': '1',
                                'X-Updater-Session': session,
                            },
                        )
                        resp = conn.getresponse()
                        data = resp.read()
                        code = resp.status
                        conn.close()
                        return code, data

                    self.assertEqual(request(['storage'])[0], 403)
                    self.assertFalse(json.loads(request(['status'])[1])['admin'])
                    self.assertEqual(
                        request(['login'], {'user': 'updater-admin', 'password': pw}, origin='https://invalid.example')[
                            0
                        ],
                        403,
                    )
                    status, token = request(['login'], {'user': 'updater-admin', 'password': pw})
                    self.assertEqual(status, 200)
                    self.assertEqual(request(['content-status'], session=token.decode())[0], 403)
                    self.assertEqual(request(['logout'], session=token.decode())[0], 200)
                    self.assertEqual(request(['storage'], session=token.decode())[0], 403)
                    conn = UnixHTTP('malcolm.test', timeout=5)
                    conn.request('HEAD', '/')
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read(), b'')
                    self.assertGreater(int(resp.getheader('Content-Length')), 0)
                    conn.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


class EnvPreservation(unittest.TestCase):
    def test_legacy_plan_cannot_restore_assignments(self):
        import tarfile, io

        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'live'
            new = Path(d) / 'target'
            plan = Path(d) / 'audit'
            plan.mkdir()
            for x in (root, new):
                (x / 'config').mkdir(parents=True)
            name = 'config/example.env'
            data = b'PRESERVE="a b"\nRETIRED=old\nMAPPED=old\n'
            archive = Path(d) / 'backup.tar.gz'
            with tarfile.open(archive, 'w:gz') as f:
                m = tarfile.TarInfo(name)
                m.size = len(data)
                f.addfile(m, io.BytesIO(data))
            (new / (name + '.example')).write_text('PRESERVE=default\nMAPPED=new\n')
            (root / name).write_text('PRESERVE=default\nMAPPED=new\nNEW=kept\n')
            app.write_state(
                plan / 'migration-expectations.json',
                dict(
                    schema=1,
                    original={name: {'PRESERVE': 'a b', 'RETIRED': 'old', 'MAPPED': 'old'}},
                    expected={name: {'PRESERVE': 'a b', 'MAPPED': 'new'}},
                ),
            )
            with self.assertRaises((app.Abort, ValueError)):
                app.restore_supported_env(root, new, archive, plan)
            self.assertEqual((root / name).read_text(), 'PRESERVE=default\nMAPPED=new\nNEW=kept\n')
