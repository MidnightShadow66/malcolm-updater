"""Manage a version-specific Malcolm nginx route over a local Unix socket."""

import io
import json
from collections.abc import Mapping
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import time
from application import compose
from compose_merge import load, parser, list_identity
from setup import write

ROOT = Path('/home/malcolm/Malcolm')
STATE = Path('/var/lib/malcolm-updater/web')
SOCKET = Path('/run/malcolm-updater-proxy/web.sock')
COMPOSE = compose('malcolm')
CONF = '.updater-nginx.conf'
OLD = '/var/lib/malcolm-updater/web/nginx.conf:/etc/nginx/nginx.conf:ro'
NEW = './' + CONF + ':/etc/nginx/nginx.conf:ro'
SOCK = '/run/malcolm-updater-proxy:/run/malcolm-updater-proxy:ro'
AUTH = {'nginx_auth_basic.conf', 'nginx_auth_ldap.conf', 'nginx_auth_keycloak.conf'}


def capture(*cmd, root=ROOT):
    return subprocess.check_output(cmd, cwd=root, text=True, timeout=60).strip()


def config(source, auth):
    anchor = '    location /upload {'
    if source.count(anchor) != 1 or 'location ^~ /updater/' in source:
        raise ValueError('Unknown nginx layout')
    if auth not in AUTH:
        raise ValueError('Malcolm authentication required')
    route = '''    location = /updater { return 301 /updater/; }
    location ^~ /updater/ {
      if ($scheme != https) { return 403; }
      include /etc/nginx/AUTH;
      proxy_set_header Host $http_host;
      proxy_set_header Authorization "";
      proxy_pass http://unix:/run/malcolm-updater-proxy/web.sock:/;
    }
'''
    return source.replace(anchor, route.replace('AUTH', auth) + anchor)


def render_yaml(data):
    stream = io.StringIO()
    parser().dump(data, stream)
    return stream.getvalue()


def service(text):
    data = load(text)
    return data, data.get('services', {}).get('nginx-proxy')


def mount_kind(m):
    """Recognize only updater-managed sources/targets with read-only binding."""
    if isinstance(m, str):
        parts = m.split(':')
        if len(parts) not in (2, 3):
            return None
        src, target = parts[:2]
        readonly = len(parts) == 3 and parts[2] == 'ro'
    elif isinstance(m, Mapping):
        src, target = m.get('source'), m.get('target')
        readonly = m.get('read_only') is True and m.get('type') == 'bind'
    else:
        return None
    known_config = ('/var/lib/malcolm-updater/web/nginx.conf', './' + CONF, str(ROOT / CONF))
    if src in known_config or src == '/run/malcolm-updater-proxy' or target == '/run/malcolm-updater-proxy':
        if readonly and src in known_config and target == '/etc/nginx/nginx.conf':
            return 'config'
        if readonly and src == target == '/run/malcolm-updater-proxy':
            return 'socket'
        raise ValueError('Unsafe updater nginx mount')
    return None


def managed_mounts(text):
    _, svc = service(text)
    if svc is None:
        return False
    mounts = svc.get('volumes', [])
    kinds = [mount_kind(m) for m in mounts]
    if not any(kinds):
        return False
    if kinds.count('config') != 1 or kinds.count('socket') != 1:
        raise ValueError('Incomplete or ambiguous updater nginx mounts')
    if sum(list_identity('volumes', m) == '/etc/nginx/nginx.conf' for m in mounts) != 1:
        raise ValueError('Duplicate nginx configuration mount')
    return True


def without_managed(text):
    if not managed_mounts(text):
        return text
    data, svc = service(text)
    svc['volumes'] = [m for m in svc['volumes'] if mount_kind(m) is None]
    return render_yaml(data)


def with_managed(text):
    data, svc = service(without_managed(text))
    if svc is None or not isinstance(svc.get('volumes'), list):
        raise ValueError('Unknown nginx-proxy volume layout')
    if any(
        list_identity('volumes', m) in ('/etc/nginx/nginx.conf', '/run/malcolm-updater-proxy') for m in svc['volumes']
    ):
        raise ValueError('Custom nginx mount conflicts with updater route')
    svc['volumes'].extend([NEW, SOCK])
    return render_yaml(data)


def active(root):
    cid = capture(*COMPOSE, 'ps', '-q', 'nginx-proxy', root=root)
    if not re.fullmatch('[a-f0-9]{12,64}', cid):
        raise ValueError('Expected one running nginx-proxy container')
    image = capture('docker', 'inspect', '-f', '{{.Image}}', cid, root=root)
    auth = Path(capture('docker', 'exec', cid, 'readlink', '-f', '/etc/nginx/nginx_auth_rt.conf', root=root)).name
    if auth not in AUTH:
        raise ValueError('Unknown Malcolm nginx authentication mode')
    return cid, image, auth


def image_config(root, image):
    return (
        capture(
            'docker',
            'run',
            '--rm',
            '--pull',
            'never',
            '--network',
            'none',
            '--entrypoint',
            'cat',
            image,
            '/etc/nginx/nginx.conf',
            root=root,
        )
        + '\n'
    )


NGINX_REF = re.compile(r'ghcr\.io/(?:idaholab|cisagov)/malcolm/nginx-proxy:([0-9]+\.[0-9]+\.[0-9]+)')


def legacy_config_match(root, text, cid, running, auth):
    """Only recognize the exact old updater template from a locally retained older image.

    Never accept a configuration merely because it has an updater route or mount.
    No image downloads, no arbitrary custom configuration replacement.
    """
    if not managed_mounts(text):
        return None
    _, svc = service(text)
    current = NGINX_REF.fullmatch(svc.get('image', ''))
    if not current:
        return None
    version = lambda s: tuple(map(int, s.split('.')))

    # The migration exception applies only to the original updater-managed bind.
    def old_bind(m):
        if mount_kind(m) != 'config':
            return False
        return (m.split(':')[0] if isinstance(m, str) else m.get('source')) == str(STATE / 'nginx.conf')

    if not any(old_bind(m) for m in svc['volumes']):
        return None
    mounts = json.loads(capture('docker', 'inspect', '-f', '{{json .Mounts}}', cid, root=root))
    for src, dst in (
        (str(STATE / 'nginx.conf'), '/etc/nginx/nginx.conf'),
        ('/run/malcolm-updater-proxy', '/run/malcolm-updater-proxy'),
    ):
        found = [m for m in mounts if m.get('Destination') == dst]
        if (
            len(found) != 1
            or found[0].get('Type') != 'bind'
            or found[0].get('Source') != src
            or found[0].get('RW') is not False
        ):
            return None
    refs = capture('docker', 'image', 'ls', '--format', '{{.Repository}}:{{.Tag}}', root=root).splitlines()
    candidates = []
    for ref in set(refs):
        match = NGINX_REF.fullmatch(ref)
        if match and version(match[1]) < version(current[1]):
            candidates.append((version(match[1]), ref))
    for _, ref in sorted(candidates, reverse=True):
        try:
            image = capture('docker', 'image', 'inspect', '-f', '{{.Id}}', ref, root=root)
            if not re.fullmatch(r'sha256:[a-f0-9]{64}', image):
                continue
            original = image_config(root, image)
            if running == config(original, auth):
                return ref
        except (ValueError, subprocess.SubprocessError):
            continue
    return None


def check_running_config(root, text):
    cid, image, auth = active(root)
    source = image_config(root, image)
    running = capture('docker', 'exec', cid, 'cat', '/etc/nginx/nginx.conf', root=root) + '\n'
    expected = config(source, auth) if managed_mounts(text) else source
    if running != expected:
        legacy = legacy_config_match(root, text, cid, running, auth)
        if not legacy:
            raise ValueError(
                'Custom or unrecognized legacy nginx.conf detected; automatic replacement stopped. Retain the original nginx image for comparison.'
            )
        print('Recognized exact legacy updater nginx template from ' + legacy + '; regenerating from current image.')
    return auth, source


def prepare_upgrade(root, staged):
    """Render from the new local image BEFORE stopping Malcolm. No live writes."""
    target = (staged / 'docker-compose.yml').read_text()
    if not managed_mounts(target):
        return None
    auth, _ = check_running_config(root, (root / 'docker-compose.yml').read_text())
    _, svc = service(target)
    ref = svc.get('image', '')
    if not re.fullmatch(r'ghcr\.io/(?:idaholab|cisagov)/malcolm/nginx-proxy:[0-9.]+', ref):
        raise ValueError('Unsupported target nginx image')
    image = capture('docker', 'image', 'inspect', '-f', '{{.Id}}', ref, root=root)
    source = image_config(root, image)
    # Refuse to silently change authentication mode or use a missing include.
    capture(
        'docker',
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--entrypoint',
        'cat',
        image,
        '/etc/nginx/' + auth,
        root=root,
    )
    return config(source, auth)


def write_live(root, rendered):
    path = root / CONF
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError('Unsafe managed nginx config')
    write(path, rendered.encode(), 0o644)
    if os.geteuid() == 0:
        owner = root.stat()
        os.chown(path, owner.st_uid, owner.st_gid)


def worker_gid(root=ROOT):
    script = 'for f in /proc/[0-9]*/cmdline; do if tr "\\000" " " < "$f" 2>/dev/null | grep -Eq "^(nginx|openresty): worker process"; then awk "/^Gid:/{print \\$3}" "${f%cmdline}status"; exit; fi; done; exit 1'
    value = capture(*COMPOSE, 'exec', '-T', 'nginx-proxy', 'sh', '-c', script, root=root)
    if not re.fullmatch('[0-9]+', value):
        raise ValueError('Cannot identify nginx worker GID')
    return int(value)


def refresh_group(root=ROOT):
    gid = worker_gid(root)
    write(STATE / 'proxy-gid', str(gid).encode(), 0o600)
    if SOCKET.exists():
        if not stat.S_ISSOCK(SOCKET.lstat().st_mode):
            raise ValueError('Invalid updater socket')
        if os.geteuid() != 0 and gid not in os.getgroups():
            # The nginx worker group changed (e.g. after a Malcolm upgrade); the web unit must be
            # re-rendered with the new supplementary group, which needs root once.
            raise ValueError(f"nginx worker group is now {gid}: run /opt/malcolm-updater/install-web.sh as root")
        os.chown(SOCKET, -1, gid)
        SOCKET.chmod(0o660)


def self_test():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(5)
        s.connect(str(SOCKET))
        s.sendall(b'GET / HTTP/1.0\r\nHost: localhost\r\n\r\n')
        with s.makefile('rb') as response:
            if not response.readline().startswith(b'HTTP/1.0 200 '):
                raise ValueError('Updater Unix socket self-test failed')
    print('Management Unix socket: PASS')


def probe_from_nginx(root=ROOT):
    # Exercise the actual bind mount with the nginx worker's group, without
    # disclosing credentials or disabling TLS verification on the public URL.
    available = subprocess.run(
        [*COMPOSE, 'exec', '-T', 'nginx-proxy', 'sh', '-c', 'command -v curl >/dev/null'],
        cwd=root,
        capture_output=True,
        timeout=15,
    )
    if available.returncode:
        print('Management worker socket probe: NOT VERIFIED (curl unavailable)')
        return
    gid = worker_gid(root)
    subprocess.run(
        [
            *COMPOSE,
            'exec',
            '-T',
            '--user',
            '10001:' + str(gid),
            'nginx-proxy',
            'curl',
            '-q',
            '-fsS',
            '--noproxy',
            '*',
            '--max-time',
            '10',
            '--unix-socket',
            str(SOCKET),
            '-o',
            '/dev/null',
            'http://localhost/',
        ],
        cwd=root,
        check=True,
        timeout=20,
    )
    print('Management nginx worker socket: PASS')


def install(root=ROOT):
    path = root / 'docker-compose.yml'
    old = path.read_text()
    auth, source = check_running_config(root, old)
    rendered = config(source, auth)
    new = with_managed(old)
    dest = root / CONF
    if dest.is_symlink() or (dest.exists() and not dest.is_file()):
        raise ValueError('Unsafe managed nginx config')
    previous = dest.read_bytes() if dest.exists() else None
    backup = STATE / 'docker-compose.before-updater.yml'
    if new != old:
        if not backup.exists():
            write(backup, old.encode(), 0o600)
        write(STATE / ('docker-compose.before-updater-' + str(time.time_ns()) + '.yml'), old.encode(), 0o600)

    def recreate():
        subprocess.run(
            [*COMPOSE, 'up', '-d', '--no-deps', '--force-recreate', '--pull', 'never', 'nginx-proxy'],
            cwd=root,
            check=True,
            timeout=120,
        )

    # Preserve the owner/mode of the actual Compose file (write in place).
    try:
        write_live(root, rendered)
        if new != old:
            path.write_text(new)
        capture(*COMPOSE, 'config', '--quiet', root=root)
        recreate()
        for attempt in range(46):
            check = subprocess.run(
                [*COMPOSE, 'exec', '-T', 'nginx-proxy', 'nginx', '-t'],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if not check.returncode:
                break
            if attempt == 45:
                raise RuntimeError('nginx configuration test failed')
            time.sleep(2)
        refresh_group(root)
        self_test()
        probe_from_nginx(root)
    except BaseException:
        if new != old:
            path.write_text(old)
        if previous is not None:
            write_live(root, previous.decode())
        elif dest.exists():
            dest.unlink()
        recreate()
        raise
    print('Management URL: https://<Malcolm-host>/updater/')


def uninstall(root=ROOT):
    """Take the updater route out of Malcolm's nginx: drop the two managed mounts and the config file."""
    path = root / 'docker-compose.yml'
    old = path.read_text()
    new = without_managed(old)
    if new != old:
        path.write_text(new)
    (root / CONF).unlink(missing_ok=True)
    capture(*COMPOSE, 'config', '--quiet', root=root)
    subprocess.run(
        [*COMPOSE, 'up', '-d', '--no-deps', '--force-recreate', '--pull', 'never', 'nginx-proxy'],
        cwd=root,
        check=True,
        timeout=120,
    )
    print('Updater route removed from nginx-proxy')


if __name__ == '__main__':
    import sys

    if sys.argv[1:] == ['--group']:
        refresh_group()
    elif sys.argv[1:] == ['--self-test']:
        self_test()
    elif sys.argv[1:] == ['--check']:
        check_running_config(ROOT, (ROOT / 'docker-compose.yml').read_text())
        print('Existing nginx configuration: PASS')
    elif sys.argv[1:] == ['--remove']:
        uninstall()
    elif not sys.argv[1:]:
        install()
    else:
        raise SystemExit('Unknown option')
