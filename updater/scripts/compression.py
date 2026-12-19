"""Bounded, configurable XZ compression for locally generated release archives."""

import json
import os
from pathlib import Path
import selectors
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager

# Owned by the installation user, like the rest of the backend's state. 0.6.x kept a root-owned
# copy in /etc/malcolm-updater; it is still read until the first save.
CONFIG = Path('/var/lib/malcolm-updater/web/compression.json')
LEGACY = Path('/etc/malcolm-updater/compression.json')
DEFAULT = dict(profile='fast', level=3, threads=0, memory_mib=0)
PRESETS = {'fast': (3, 75), 'balanced': (6, 50), 'maximum': (9, 75)}
MIB = 1024**2


def validate(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULT):
        raise ValueError('Invalid compression settings')
    profile = value['profile']
    if profile not in (*PRESETS, 'custom'):
        raise ValueError('Unknown compression profile')
    for key, low, high in [('level', 0, 9), ('threads', 0, 256), ('memory_mib', 0, 65536)]:
        n = value[key]
        if type(n) is not int or not low <= n <= high:
            raise ValueError(f'Invalid compression {key}')
    if value['memory_mib'] and value['memory_mib'] < 64:
        raise ValueError('Memory limit must be at least 64 MiB or 0 for automatic')
    if profile != 'custom':
        return dict(DEFAULT, profile=profile, level=PRESETS[profile][0])
    return dict(value)


def settings():
    path = CONFIG if CONFIG.exists() or CONFIG.is_symlink() else LEGACY
    if path.is_symlink():
        raise ValueError('Unsafe compression configuration')
    try:
        st = path.stat()
    except FileNotFoundError:
        return dict(DEFAULT)
    if st.st_uid not in (0, os.geteuid()) or st.st_mode & 0o022 or not path.is_file():
        raise ValueError('Compression settings must belong to the updater and not be writable by others')
    return validate(json.loads(path.read_text()))


def save_settings(value):
    value = validate(value)
    parent = CONFIG.parent
    if (
        parent.is_symlink()
        or not parent.is_dir()
        or parent.stat().st_uid != os.geteuid()
        or parent.stat().st_mode & 0o022
    ):
        raise ValueError('Unsafe compression configuration directory')
    if CONFIG.exists() or CONFIG.is_symlink():
        settings()
    with tempfile.NamedTemporaryFile(dir=parent, delete=False, mode='w') as f:
        tmp = Path(f.name)
        try:
            json.dump(value, f)
            f.write('\n')
            f.flush()
            os.fchmod(f.fileno(), 0o644)
            os.fsync(f.fileno())
            tmp.replace(CONFIG)
        finally:
            tmp.unlink(missing_ok=True)
    return value


def cgroups():
    try:
        path = next(
            x.split(':', 2)[2] for x in Path('/proc/self/cgroup').read_text().splitlines() if x.startswith('0::')
        )
        root = Path('/sys/fs/cgroup')
        folder = root / path.lstrip('/')
        return [p for p in (folder, *folder.parents) if p.is_relative_to(root)]
    except (OSError, StopIteration):
        return []


def resources():
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 1)
    available = (
        int(
            next(
                line.split()[1]
                for line in Path('/proc/meminfo').read_text().splitlines()
                if line.startswith('MemAvailable:')
            )
        )
        * 1024
    )
    for folder in cgroups():
        try:
            quota, period = (folder / 'cpu.max').read_text().split()
            if quota != 'max':
                cpus = min(cpus, max(1, (int(quota) + int(period) - 1) // int(period)))
        except (OSError, ValueError):
            pass
        try:
            limit = (folder / 'memory.max').read_text().strip()
            if limit != 'max':
                available = min(available, max(0, int(limit) - int((folder / 'memory.current').read_text())))
        except (OSError, ValueError):
            pass
    return max(1, cpus), max(0, available // MIB)


def effective(value=None):
    value = validate(settings() if value is None else value)
    cpus, available = resources()
    percent = PRESETS.get(value['profile'], (0, 75))[1]
    threads = min(256, cpus, value['threads'] or max(1, cpus * percent // 100))
    # Use at most a quarter of currently available memory, and at most 4 GiB, by default. Custom
    # limits are additionally clamped to half of available memory.
    memory = min(value['memory_mib'] or min(4096, available // 4), available // 2)
    return dict(
        profile=value['profile'],
        level=value['level'],
        threads=threads,
        memory_mib=memory,
        available_cpus=cpus,
        available_memory_mib=available,
    )


def command(cfg):
    if cfg['memory_mib'] < 64:
        raise ValueError('Insufficient available memory for XZ compression')
    return [
        'nice',
        '-n',
        '10',
        'xz',
        f"-T{cfg['threads']}",
        f"-{cfg['level']}",
        f"--memlimit-compress={cfg['memory_mib']}MiB",
        '-c',
    ]


def clean_env():
    return {k: v for k, v in os.environ.items() if k not in ('XZ_DEFAULTS', 'XZ_OPT')}


def decode_args(path, test=False):
    cfg = effective()
    # Only cap parallel decoder buffering; older high-preset archives remain readable.
    return [
        'nice',
        '-n',
        '10',
        'xz',
        f"-T{cfg['threads']}",
        f"--memlimit-mt-decompress={max(64,cfg['memory_mib'])}MiB",
        '-t' if test else '-dc',
        str(path),
    ]


@contextmanager
def decoded(path):
    with subprocess.Popen(decode_args(path), stdout=subprocess.PIPE, env=clean_env()) as proc:
        try:
            yield proc.stdout
            while proc.stdout.read(1024**2):
                pass
            if proc.wait():
                raise ValueError('XZ archive decoding failed')
        except BaseException:
            proc.kill()
            raise


def cpu_seconds(pid):
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK')
    except (OSError, ValueError, IndexError):
        return None


def stream(source, output, cfg, progress, check_space):
    """Stream producer -> XZ -> file, with byte counters and no intermediate tar."""
    started = time.monotonic()
    last = started
    written = 0
    received = 0
    errors = []
    with subprocess.Popen(source, stdout=subprocess.PIPE) as producer:
        try:
            with subprocess.Popen(
                command(cfg), stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=clean_env()
            ) as compressor:

                def feed():
                    nonlocal received
                    try:
                        with compressor.stdin:
                            while block := producer.stdout.read1(MIB):
                                compressor.stdin.write(block)
                                received += len(block)
                    except BaseException as exc:
                        errors.append(exc)
                        producer.kill()

                worker = threading.Thread(target=feed, daemon=True)
                worker.start()

                def report():
                    elapsed = max(time.monotonic() - started, 0.001)
                    cpu = cpu_seconds(compressor.pid)
                    progress(
                        dict(
                            archive_bytes=written,
                            input_bytes=received,
                            rate=written / elapsed,
                            input_rate=received / elapsed,
                            compression_ratio=(written / received if received else None),
                            compression_cpu_percent=(100 * cpu / elapsed if cpu is not None else None),
                            compression=cfg,
                        )
                    )

                try:
                    with selectors.DefaultSelector() as selector:
                        selector.register(compressor.stdout, selectors.EVENT_READ)
                        while True:
                            if selector.select(timeout=1):
                                block = os.read(compressor.stdout.fileno(), MIB)
                                if not block:
                                    break
                                check_space(len(block))
                                output.write(block)
                                written += len(block)
                            now = time.monotonic()
                            if now - last >= 3:
                                report()
                                last = now
                    if compressor.wait():
                        raise ValueError('XZ compression failed')
                    worker.join()
                    if producer.wait() or errors:
                        raise ValueError('Docker save / XZ input failed')
                    report()
                except BaseException:
                    compressor.kill()
                    producer.kill()
                    worker.join()
                    raise
        except BaseException:
            producer.kill()
            raise
