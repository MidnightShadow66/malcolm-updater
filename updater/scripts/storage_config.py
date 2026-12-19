"""Root-managed release cache location; fail closed on absent external mounts."""

import json
import subprocess
from pathlib import Path

CONFIG = Path('/etc/malcolm-updater/storage.json')
DEFAULT = Path('/home/malcolm/.local/share/malcolm-updater/releases')


def settings():
    cfg = {'cache_root': str(DEFAULT), 'required_mount': None, 'retain_updates': 3}
    try:
        st = CONFIG.stat()
    except FileNotFoundError:
        st = None
    except PermissionError as exc:
        raise ValueError("Cannot read storage configuration") from exc
    if st is not None:
        if CONFIG.is_symlink() or st.st_uid != 0 or st.st_mode & 0o022:
            raise ValueError('Storage configuration must be root-owned and not writable by others')
        cfg.update(json.loads(CONFIG.read_text()))
    path = Path(cfg['cache_root'])
    if not path.is_absolute() or path == Path('/') or '..' in path.parts:
        raise ValueError('Invalid release storage path')
    if type(cfg['retain_updates']) is not int or not 1 <= cfg['retain_updates'] <= 100:
        raise ValueError('Retention must be 1–100 releases')
    mount = cfg['required_mount']
    if path != DEFAULT and not mount:
        raise ValueError('Non-default cache requires an explicit mount')
    if mount:
        mount = Path(mount)
        if not mount.is_absolute() or mount == Path('/') or mount not in (path, *path.parents):
            raise ValueError('Invalid required mount')
        if not mount.is_mount():
            # findmnt also recognises bind mounts on the same filesystem
            result = subprocess.run(['findmnt', '-n', '--mountpoint', str(mount)], capture_output=True)
            if result.returncode:
                raise ValueError(f'STORAGE_UNAVAILABLE: {mount}')
        if not path.is_dir() or path.resolve() != path:
            raise ValueError('External cache directory missing or symlinked')
        expected = cfg.get('mount_uuid')
        if expected:
            actual = subprocess.check_output(
                ['findmnt', '-n', '-o', 'UUID', '--mountpoint', str(mount)], text=True
            ).strip()
            if actual != expected:
                raise ValueError('External mount UUID mismatch')
    return cfg


def cache_root():
    return Path(settings()['cache_root'])
