"""Keep the independent transfer container outside the upstream Compose lifecycle."""

import json
import os
import subprocess
import socket

from application import compose

NAME = 'malcolm-updater-1'


def transfer_endpoints(container):
    """Addresses to probe for the sender on TCP 8448.

    Since 0.7.0 the sender uses the host network (``network_mode: host``) and listens on
    ``UPDATER_LISTEN`` from its environment; Docker then reports no port bindings. Older releases
    published 8448 through Docker. A wildcard listen/bind address is probed on loopback.
    """
    wildcard = {'0.0.0.0': '127.0.0.1', '::': '::1', '': '127.0.0.1'}
    if container.get('HostConfig', {}).get('NetworkMode') == 'host':
        env = dict(e.split('=', 1) for e in container['Config'].get('Env') or [] if '=' in e)
        address, _, port = env.get('UPDATER_LISTEN', '').rpartition(':')
        return [(wildcard.get(address.strip('[]'), address.strip('[]')), port)] if port else []
    bindings = container.get('NetworkSettings', {}).get('Ports', {}).get('8448/tcp') or []
    return [(wildcard.get(b.get('HostIp') or '', b.get('HostIp')), b.get('HostPort')) for b in bindings]


def transfer_reachable(container):
    for address, port in transfer_endpoints(container):
        try:
            with socket.create_connection((address, int(port)), timeout=3):
                return True
        except (OSError, ValueError, TypeError):
            pass
    return False


def inspect(root, profile):
    p = subprocess.run(['docker', 'inspect', NAME], capture_output=True, text=True, timeout=15)
    if p.returncode:
        if os.environ.get('MALCOLM_UPDATER_WEB') == '1':
            raise ValueError('Independent updater container missing')
        return None  # standalone CLI without an updater installation
    rows = json.loads(p.stdout)
    if len(rows) != 1:
        raise ValueError('Unexpected updater container count')
    c = rows[0]
    labels = c['Config']['Labels'] or {}
    state = c['State']
    if (
        labels.get('com.docker.compose.project') != 'updater-' + profile
        or labels.get('com.docker.compose.service') != 'updater'
    ):
        raise ValueError('Updater is not in its independent Compose project')
    if (
        not state.get('Running')
        or state.get('Restarting')
        or state.get('Paused')
        or state.get('Health', {}).get('Status') == 'unhealthy'
    ):
        raise ValueError('Independent updater is not running normally')
    ids = subprocess.check_output(
        [*compose(profile), 'ps', '--all', '--quiet'], cwd=root, text=True, timeout=20
    ).split()
    if any(c['Id'].startswith(i) for i in ids):
        raise ValueError('Updater belongs to Malcolm lifecycle')
    if profile == 'malcolm' and not transfer_reachable(c):
        raise ValueError('Independent updater transfer port is not reachable')
    return (c['Id'], state['StartedAt'], c.get('RestartCount', 0))


def verify(root, profile, baseline):
    current = inspect(root, profile)
    if current != baseline:
        raise ValueError('Independent updater container changed or restarted during Malcolm operation')
    if current:
        print('Independent updater lifecycle: PASS', flush=True)
