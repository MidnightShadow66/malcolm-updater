import json, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import proxy_install as p

AUTH = 'nginx_auth_basic.conf'
OLD_REF = 'ghcr.io/idaholab/malcolm/nginx-proxy:26.06.1'
OLD_ID = 'sha256:' + '1' * 64
CUR_ID = 'sha256:' + '2' * 64
BASE = (
    'services:\n  nginx-proxy:\n    image: ghcr.io/idaholab/malcolm/nginx-proxy:26.08.0\n    volumes:\n    - '
    + p.OLD
    + '\n    - '
    + p.SOCK
    + '\n'
)
SOURCE = 'http {\n  server {\n    location /upload {\n    }\n  }\n}\n'
OLD_SOURCE = SOURCE + '# old upstream\n'
MOUNTS = [
    {'Type': 'bind', 'Source': str(p.STATE / 'nginx.conf'), 'Destination': '/etc/nginx/nginx.conf', 'RW': False},
    {'Type': 'bind', 'Source': '/run/malcolm-updater-proxy', 'Destination': '/run/malcolm-updater-proxy', 'RW': False},
]


class LegacyTests(unittest.TestCase):
    def exercise(self, running, base=BASE, mounts=None, refs=OLD_REF):
        calls = []

        def capture(*args, **kwargs):
            calls.append(args)
            if args[:2] == ('docker', 'exec'):
                return running.rstrip()
            if args[:2] == ('docker', 'inspect'):
                return json.dumps(MOUNTS if mounts is None else mounts)
            if args[:3] == ('docker', 'image', 'ls'):
                return refs
            if args[:3] == ('docker', 'image', 'inspect'):
                return OLD_ID
            raise AssertionError(args)

        with patch.object(p, 'active', return_value=('a' * 64, CUR_ID, AUTH)), patch.object(
            p, 'capture', side_effect=capture
        ), patch.object(p, 'image_config', side_effect=lambda r, i: SOURCE if i == CUR_ID else OLD_SOURCE):
            return p.check_running_config(p.ROOT, base), calls

    def test_exact_legacy_regenerates_current(self):
        (auth, source), calls = self.exercise(p.config(OLD_SOURCE, AUTH))
        self.assertEqual(source, SOURCE)
        self.assertEqual(auth, AUTH)
        self.assertIn('image', calls[-1])
        self.assertNotIn('old upstream', p.config(source, auth))

    def test_custom_legacy_rejected(self):
        with self.assertRaisesRegex(ValueError, 'unrecognized legacy'):
            self.exercise(p.config(OLD_SOURCE, AUTH) + '# local change\n')

    def test_no_older_image_rejected(self):
        with self.assertRaises(ValueError):
            self.exercise(p.config(OLD_SOURCE, AUTH), refs='ghcr.io/idaholab/malcolm/nginx-proxy:26.10.0')

    def test_writable_or_wrong_mount_rejected(self):
        mounts = [dict(m) for m in MOUNTS]
        mounts[0]['RW'] = True
        with self.assertRaises(ValueError):
            self.exercise(p.config(OLD_SOURCE, AUTH), mounts=mounts)

    def test_current_config_no_scan(self):
        (_, source), calls = self.exercise(p.config(SOURCE, AUTH))
        self.assertEqual(source, SOURCE)
        self.assertEqual(len(calls), 1)

    def test_wrong_auth_rejected(self):
        with self.assertRaises(ValueError):
            self.exercise(p.config(OLD_SOURCE, 'nginx_auth_ldap.conf'))

    def test_new_mount_not_legacy(self):
        with self.assertRaises(ValueError):
            self.exercise(p.config(OLD_SOURCE, AUTH), base=BASE.replace(p.OLD, p.NEW))

    def test_image_read_never_pulls(self):
        with patch.object(p, 'capture', return_value='abc') as c:
            p.image_config(p.ROOT, OLD_ID)
            self.assertIn('--pull', c.call_args.args)
            self.assertIn('never', c.call_args.args)
