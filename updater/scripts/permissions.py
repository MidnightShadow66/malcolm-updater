"""Repair only updater-owned ENV files; never recursively change Malcolm data."""

import os
import stat
from pathlib import Path


def repair_updater_env(root):
    root = Path(root)
    owner = root.stat()
    if owner.st_uid == 0:
        raise ValueError('Malcolm installation must not be root-owned')
    fd = os.open(root / 'config', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_uid != owner.st_uid:
            raise ValueError('Unexpected config directory owner')
        for name in ('updater-host.env', 'updater-client.env'):
            try:
                item = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            except FileNotFoundError:
                continue
            try:
                info = os.fstat(item)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid not in (0, owner.st_uid):
                    raise ValueError('Unsafe updater ENV file: ' + name)
                if os.geteuid() == 0:
                    os.fchown(item, owner.st_uid, owner.st_gid)
                elif info.st_uid != owner.st_uid:
                    raise ValueError('Run updater setup as root to repair ' + name)
                os.fchmod(item, 0o600)
            finally:
                os.close(item)
    finally:
        os.close(fd)


def preflight(root):
    """The upstream start script chmods every top-level .env file."""
    for path in sorted((Path(root) / 'config').glob('*.env')):
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or not os.access(path, os.R_OK | os.W_OK):
            raise ValueError('ENV permission preflight failed: ' + path.name + '; no upgrade started')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fchmod(fd, stat.S_IMODE(os.fstat(fd).st_mode))
        finally:
            os.close(fd)
    print('ENV permission preflight: PASS', flush=True)
