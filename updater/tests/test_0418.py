import sys, tempfile, unittest, json, socket
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'scripts'))
import proxy_install as p, webserver as w
from compose_merge import load, equal

BASE = 'services:\n  nginx-proxy:\n    image: ghcr.io/idaholab/malcolm/nginx-proxy:26.10.0\n    volumes:\n    - /a:/b:ro\n    restart: always\n'
SOURCE = 'http {\n  server {\n    location /upload {\n    }\n  }\n}\n'


class ProxyTests(unittest.TestCase):
    def test_single_route_retains_auth_and_uses_unix(self):
        for auth in p.AUTH:
            result = p.config(SOURCE, auth)
            self.assertIn('include /etc/nginx/' + auth, result)
            self.assertIn('proxy_pass http://unix:/run/malcolm-updater-proxy/web.sock:/;', result)
            self.assertIn('proxy_set_header Host $http_host', result)
            self.assertNotIn('8449', result)
            self.assertEqual(result.count('location ^~ /updater/'), 1)

    def test_unknown_nginx_template_or_auth_blocks(self):
        for source, auth in [
            (SOURCE, 'invalid'),
            ('http {}', 'nginx_auth_basic.conf'),
            (SOURCE + SOURCE, 'nginx_auth_basic.conf'),
        ]:
            with self.assertRaises(ValueError):
                p.config(source, auth)

    def test_mounts_idempotent_and_preserve_local(self):
        managed = p.with_managed(BASE)
        self.assertTrue(p.managed_mounts(managed))
        self.assertEqual(p.with_managed(managed), managed)
        self.assertTrue(equal(load(p.without_managed(managed)), load(BASE)))

    def test_custom_nginx_mount_blocks(self):
        with self.assertRaises(ValueError):
            p.with_managed(BASE.replace('/a:/b:ro', '/custom:/etc/nginx/nginx.conf:ro'))

    def test_partial_managed_mount_blocks(self):
        with self.assertRaises(ValueError):
            p.managed_mounts(BASE.replace('/a:/b:ro', p.SOCK))

    def test_prepare_reads_target_image_without_live_changes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'live'
            root.mkdir()
            new = Path(d) / 'staged'
            new.mkdir()
            (root / 'docker-compose.yml').write_text(p.with_managed(BASE.replace('26.10.0', '26.08.0')))
            (new / 'docker-compose.yml').write_text(p.with_managed(BASE))
            old = p.config(SOURCE, 'nginx_auth_basic.conf')
            (root / p.CONF).write_text(old)
            with patch.object(p, 'check_running_config', return_value=('nginx_auth_basic.conf', SOURCE)), patch.object(
                p, 'capture', return_value='sha256:target'
            ) as capture, patch.object(p, 'image_config', return_value=SOURCE + '# new version\n') as image:
                rendered = p.prepare_upgrade(root, new)
                self.assertIn('# new version', rendered)
                self.assertIn('/updater/', rendered)
                self.assertIn('ghcr.io/idaholab/malcolm/nginx-proxy:26.10.0', capture.call_args_list[0].args)
                image.assert_called_once_with(root, 'sha256:target')
            self.assertEqual((root / p.CONF).read_text(), old)

    def test_no_route_for_standalone(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'docker-compose.yml').write_text(BASE)
            with patch.object(p, 'active') as active:
                self.assertIsNone(p.prepare_upgrade(root, root))
                active.assert_not_called()

    def test_live_config_is_atomic_and_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p.write_live(root, SOURCE)
            self.assertEqual((root / p.CONF).read_text(), SOURCE)
            (root / p.CONF).unlink()
            (root / p.CONF).symlink_to(root / 'other')
            with self.assertRaises(ValueError):
                p.write_live(root, SOURCE)

    def test_no_tcp_listener_in_service(self):
        self.assertFalse(hasattr(w, 'HTTPSServer'))
        self.assertEqual(w.Server.address_family, socket.AF_UNIX)
        self.assertNotIn('management_tls', (APP / 'scripts/webserver.py').read_text())


class CacheTests(unittest.TestCase):
    def setUp(self):
        w.invalidate()

    def tearDown(self):
        w.invalidate()

    def test_idle_active_ttl(self):
        now = [100.0]
        results = [
            SimpleNamespace(returncode=0, stdout=b'{"active":false}', stderr=b''),
            SimpleNamespace(returncode=0, stdout=b'{"active":true}', stderr=b''),
            SimpleNamespace(returncode=0, stdout=b'{"active":true}', stderr=b''),
        ]
        with patch.object(w.time, 'monotonic', side_effect=lambda: now[0]), patch.object(
            w.subprocess, 'run', side_effect=results
        ) as run:
            w.bridge_result(['status'], ['cmd'], '')
            now[0] += 19
            w.bridge_result(['status'], ['cmd'], '')
            self.assertEqual(run.call_count, 1)
            now[0] += 2
            w.bridge_result(['status'], ['cmd'], '')
            now[0] += 2
            w.bridge_result(['status'], ['cmd'], '')
            self.assertEqual(run.call_count, 2)
            now[0] += 2
            w.bridge_result(['status'], ['cmd'], '')
            self.assertEqual(run.call_count, 3)

    def test_mutation_invalidates_even_on_error(self):
        good = SimpleNamespace(returncode=0, stdout=b'{"active":false}', stderr=b'')
        bad = SimpleNamespace(returncode=1, stdout=b'', stderr=b'')
        with patch.object(w.subprocess, 'run', side_effect=[good, bad, good]) as run:
            w.bridge_result(['status'], ['cmd'], '')
            w.bridge_result(['start', '5'], ['cmd'], '{}')
            w.bridge_result(['status'], ['cmd'], '')
            self.assertEqual(run.call_count, 3)

    def test_failed_reads_not_cached(self):
        with patch.object(
            w.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stdout=b'', stderr=b'')
        ) as run:
            w.bridge_result(['targets'], ['cmd'], '')
            w.bridge_result(['targets'], ['cmd'], '')
            self.assertEqual(run.call_count, 2)

    def test_targets_cached_and_input_not_cached(self):
        with patch.object(
            w.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=b'{}', stderr=b'')
        ) as run:
            w.bridge_result(['targets'], ['cmd'], '')
            w.bridge_result(['targets'], ['cmd'], '')
            self.assertEqual(run.call_count, 1)
            w.bridge_result(['targets'], ['cmd'], '{}')
            self.assertEqual(run.call_count, 2)


class RealNginxTests(unittest.TestCase):
    def test_https_reverse_proxy_over_unix_with_both_auth_layers(self):
        import shutil, subprocess, threading, ssl, http.client, hashlib, base64, time, os

        nginx = shutil.which('nginx')
        openssl = shutil.which('openssl')
        if not nginx or not openssl:
            self.skipTest('nginx or openssl unavailable')
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            root.chmod(0o755)
            path = root / 'web.sock'
            state = root / 'state'
            state.mkdir()
            salt = b'abcdefghijklmnop'
            password = 'test-updater-password'
            (state / 'account.json').write_text(
                json.dumps(
                    {'salt': salt.hex(), 'hash': hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1).hex()}
                )
            )
            with socket.socket() as test:
                test.bind(('127.0.0.1', 0))
                port = test.getsockname()[1]
            subprocess.run(
                [
                    openssl,
                    'req',
                    '-x509',
                    '-newkey',
                    'ec',
                    '-pkeyopt',
                    'ec_paramgen_curve:prime256v1',
                    '-nodes',
                    '-days',
                    '1',
                    '-subj',
                    '/CN=localhost',
                    '-addext',
                    'subjectAltName=IP:127.0.0.1',
                    '-keyout',
                    str(root / 'key.pem'),
                    '-out',
                    str(root / 'cert.pem'),
                ],
                check=True,
                capture_output=True,
            )
            digest = base64.b64encode(hashlib.sha1(b'outer-test-password').digest()).decode()
            (root / 'htpasswd').write_text('outer:{SHA}' + digest + '\n')
            (root / 'auth.conf').write_text(f'auth_basic "Malcolm test";\nauth_basic_user_file {root}/htpasswd;\n')
            # Run nginx on loopback only with an ephemeral certificate and test auth file.
            # The generated route is unchanged except for test-only filesystem paths.
            source = f'''worker_processes 1;
pid {root}/nginx.pid;
error_log {root}/error.log;
events {{ worker_connections 32; }}
http {{
  access_log off;
  client_body_temp_path {root}/body;
  proxy_temp_path {root}/proxy;
  fastcgi_temp_path {root}/fastcgi;
  uwsgi_temp_path {root}/uwsgi;
  scgi_temp_path {root}/scgi;
  server {{
    listen 127.0.0.1:{port} ssl;
    ssl_certificate {root}/cert.pem;
    ssl_certificate_key {root}/key.pem;
    location /upload {{ return 200; }}
  }}
}}
'''
            rendered = (
                p.config(source, 'nginx_auth_basic.conf')
                .replace('/etc/nginx/nginx_auth_basic.conf', str(root / 'auth.conf'))
                .replace('/run/malcolm-updater-proxy/web.sock', str(path))
            )
            cfg = root / 'nginx.conf'
            cfg.write_text(rendered)
            server = w.Server(str(path), w.Handler)
            # Use the actual nginx worker's default group when running as root.
            if os.geteuid() == 0:
                import grp

                gid = grp.getgrnam('nogroup').gr_gid
                os.chown(path, 0, gid)
                path.chmod(0o660)
                cfg.write_text('user nobody nogroup;\n' + rendered)
            else:
                path.chmod(0o660)
            th = threading.Thread(target=server.serve_forever, daemon=True)
            th.start()
            process = None
            try:
                subprocess.run([nginx, '-t', '-c', str(cfg), '-p', str(root)], check=True, capture_output=True)
                process = subprocess.Popen(
                    [nginx, '-c', str(cfg), '-p', str(root), '-g', 'daemon off;'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                ctx = ssl.create_default_context(cafile=str(root / 'cert.pem'))
                auth = 'Basic ' + base64.b64encode(b'outer:outer-test-password').decode()

                def request(method, url, outer=True, args=None, data=None, token='', origin=None):
                    conn = http.client.HTTPSConnection('127.0.0.1', port, context=ctx, timeout=4)
                    headers = {
                        'X-Updater': '1',
                        'X-Updater-Session': token,
                        'Origin': origin or f'https://127.0.0.1:{port}',
                    }
                    if outer:
                        headers['Authorization'] = auth
                    body = json.dumps({'args': args, 'input': data}) if args else None
                    if body:
                        headers['Content-Type'] = 'application/json'
                    conn.request(method, url, body, headers)
                    res = conn.getresponse()
                    code = res.status
                    raw = res.read()
                    conn.close()
                    return code, raw

                with patch.object(w, 'STATE', state), patch.object(w, 'sessions', {}), patch.object(w, 'attempts', []):
                    for i in range(40):
                        try:
                            code, _ = request('GET', '/updater/', outer=False)
                            break
                        except OSError:
                            if process.poll() is not None:
                                raise AssertionError((root / 'error.log').read_text())
                            time.sleep(0.05)
                    else:
                        self.fail('nginx listener did not start')
                    self.assertEqual(code, 401)
                    self.assertEqual(request('GET', '/updater/')[0], 200)
                    self.assertEqual(request('HEAD', '/updater/'), (200, b''))
                    self.assertEqual(request('GET', '/updater/app.js')[0], 200)
                    self.assertEqual(request('POST', '/updater/api', args=['storage'])[0], 403)
                    code, token = request(
                        'POST', '/updater/api', args=['login'], data={'user': 'updater-admin', 'password': password}
                    )
                    self.assertEqual(code, 200)
                    self.assertEqual(
                        request(
                            'POST',
                            '/updater/api',
                            args=['status'],
                            token=token.decode(),
                            origin='https://invalid.example',
                        )[0],
                        403,
                    )
                    self.assertEqual(request('POST', '/updater/api', args=['logout'], token=token.decode())[0], 200)
                    self.assertEqual(request('POST', '/updater/api', args=['storage'], token=token.decode())[0], 403)
            finally:
                if process:
                    process.terminate()
                    process.wait(timeout=10)
                server.shutdown()
                server.server_close()
                th.join()


class MountMigrationTests(unittest.TestCase):
    def test_long_form_bindings_migrate(self):
        text = BASE.replace(
            '    - /a:/b:ro',
            '''    - /a:/b:ro
    - type: bind
      source: ./.updater-nginx.conf
      target: /etc/nginx/nginx.conf
      read_only: true
    - type: bind
      source: /run/malcolm-updater-proxy
      target: /run/malcolm-updater-proxy
      read_only: true''',
        )
        self.assertTrue(p.managed_mounts(text))
        self.assertTrue(equal(load(p.without_managed(text)), load(BASE)))
        self.assertIn(p.NEW, p.with_managed(text))
        with self.assertRaises(ValueError):
            p.managed_mounts(text.replace('read_only: true', 'read_only: false', 1))

    def test_probe_uses_worker_group(self):
        with patch.object(p, 'worker_gid', return_value=1234), patch.object(
            p.subprocess, 'run', return_value=SimpleNamespace(returncode=0)
        ) as run:
            p.probe_from_nginx(Path('/tmp'))
            args = run.call_args_list[-1].args[0]
            self.assertIn('10001:1234', args)
            self.assertIn(str(p.SOCKET), args)
