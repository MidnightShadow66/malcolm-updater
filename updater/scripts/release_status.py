"""Persistent release preparation state, written by the unprivileged update worker."""

import hashlib
import json, re, shutil, sys, time
from pathlib import Path
from storage_config import cache_root
from application import write_state
from release import VERSION, version

FILE = 'release-status.json'
BUSY = {
    'RESOLVING',
    'DOWNLOADING',
    'COMPRESSING',
    'VERIFYING',
    'INSTALLING',
    'STOPPING SERVICES',
    'APPLICATION UPDATED',
    'CONFIGURATION MIGRATED',
    'STARTING SERVICES',
    'VERIFYING SERVICES',
}


def files(directory, v, profile):
    return [
        directory / (f'malcolm-{v}' + ('_hedgehog' if profile == 'hedgehog' else '') + '_images.tar.xz'),
        directory / f'malcolm-{v}-docker_install.zip',
        directory / 'SHA256SUMS',
        directory / 'release-plan.json',
    ]


def file_signature(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('Release file missing: ' + path.name)
    st = path.stat()
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def configuration_signature(directory, target, profile):
    """Bind readiness to the reviewed plan and current source configuration.

    The install worker still performs full checksum/native binding validation.
    This bounded polling check reads small configuration files, never images.
    """
    from audit_review import AUDIT_DIRECTORY, safe_child
    from config_migration import (
        MAX_CONFIG,
        canonical,
        compose_fingerprints,
        inventory,
        read_bytes,
        source_input_fingerprints,
    )

    reference = directory / 'migration-review.json'
    data = json.loads(read_bytes(reference))
    if (
        not isinstance(data, dict)
        or data.get('schema') != 2
        or data.get('target') != target
        or data.get('profile') != profile
        or not isinstance(data.get('root'), str)
        or not Path(data['root']).is_absolute()
    ):
        raise ValueError('Invalid configuration review reference; prepare again')
    audit = safe_child(directory, data.get('audit', ''), is_directory=True)
    backup = safe_child(directory, data.get('backup', ''))
    if not AUDIT_DIRECTORY.fullmatch(audit.name):
        raise ValueError('Invalid configuration review directory')
    private = audit / 'migration-expectations.json'
    raw = read_bytes(private, MAX_CONFIG)
    state = json.loads(raw)
    if (
        not isinstance(state, dict)
        or state.get('schema') != 2
        or state.get('verification_scope') != 'upgrade'
        or state.get('plan_id') != data.get('plan_id')
        or state.get('target_version') != target
        or state.get('profile') != profile
        or state.get('source_version') != data.get('source')
    ):
        raise ValueError('Configuration review does not match the prepared upgrade')
    if hashlib.sha256(canonical({k: v for k, v in state.items() if k != 'plan_id'})).hexdigest() != state['plan_id']:
        raise ValueError('Configuration plan identity changed')
    if read_bytes(audit / 'migration-expectations.sha256').decode().strip() != hashlib.sha256(raw).hexdigest():
        raise ValueError('Configuration plan checksum changed')
    root = Path(data['root'])
    hashes = {n: hashlib.sha256(value).hexdigest() for n, value in inventory(root, state['original']).items()}
    if hashes != state['original_bytes_sha256']:
        raise ValueError('Configuration changed after preparation')
    source = source_input_fingerprints(root)
    if source != state['source_inputs']:
        raise ValueError('Source release changed after preparation')
    protected = [
        reference,
        private,
        audit / 'migration-expectations.sha256',
        audit / 'migration-plan.json',
        audit / 'migration-plan.txt',
        backup,
    ]
    return {
        'plan_id': state['plan_id'],
        'files': {path.relative_to(directory).as_posix(): file_signature(path) for path in protected},
        'source_configuration': hashes,
        'source_release': source,
        'source_compose': compose_fingerprints(root),
    }


def signatures(directory, v, profile):
    result = {p.name: file_signature(p) for p in files(directory, v, profile)}
    if profile == 'malcolm':
        result['configuration_review'] = configuration_signature(directory, v, profile)
    return result


def read(directory):
    p = directory / FILE
    if not p.is_file() or p.is_symlink():
        return {}
    return json.loads(p.read_text())


def update(directory, state, **details):
    old = read(directory)
    now = time.time()
    if details.pop('reset', False):
        old = {'started': now}
    value = {**old, 'state': state, 'updated': now, **details}
    write_state(directory / FILE, value)


def ready(directory, v, profile):
    update(
        directory,
        'READY TO INSTALL',
        verified=True,
        signatures=signatures(directory, v, profile),
        error='',
        archive_bytes=files(directory, v, profile)[0].stat().st_size,
    )


def is_ready(directory, v, profile):
    try:
        data = read(directory)
        return (
            data.get('state') == 'READY TO INSTALL'
            and data.get('verified') is True
            and data.get('signatures') == signatures(directory, v, profile)
        )
    except (OSError, ValueError, TypeError, KeyError):
        return False


# Keys of the runtime reports that the page shows.
REPORT_KEYS = ('phase', 'healthy', 'total', 'elapsed_seconds', 'timeout_seconds', 'probes', 'services')
CHECK_KEYS = (*REPORT_KEYS, 'acceptance')
COMPRESSION_KEYS = ('compression', 'input_bytes', 'input_rate', 'compression_ratio', 'compression_cpu_percent')
RETRY_PHASES = ('CONFIGURATION MIGRATED', 'STARTING SERVICES', 'START FAILED', 'VERIFYING SERVICES', 'STARTUP TIMEOUT')


def pick(item, keys):
    return {k: item[k] for k in keys if k in item}


def check_report(path):
    """A separate runtime or recovery check, as far as the page shows it; {} when there is none."""
    from audit_review import read_text

    if not path.is_file() or path.is_symlink():
        return {}
    return pick(json.loads(read_text(path)), CHECK_KEYS)


def reviewed(d, version, profile, details):
    """(review, configuration, recovery): whether the configuration review belongs to this release,
    and whether it covers the installation, normally or through a configuration recovery."""
    from audit_review import review_directory, read_text, validate_public_plan

    review = False  # kept when a later step fails: the plan and audit can still be viewed
    try:
        audit = review_directory(d)
        public = validate_public_plan(json.loads(read_text(audit / 'migration-plan.json')))
        review = public['target_version'] == version and public['profile'] == profile
        normal = (
            details.get('audit')
            and Path(details['audit']).name == audit.name
            and details.get('plan_id') == public['plan_id']
        )
        recovery = False
        recovery_path = d / 'configuration-recovery.json'
        if recovery_path.exists() or recovery_path.is_symlink():
            meta = json.loads(read_text(recovery_path))
            recovery = bool(
                meta.get('schema') == 2
                and meta.get('target') == version
                and meta.get('profile') == profile
                and Path(meta.get('audit', '')).name == audit.name
                and meta.get('plan_id') == public['plan_id']
            )
        return review, review and bool(normal or recovery), recovery
    except (OSError, ValueError, TypeError, KeyError):
        return review, False, False


def release_row(d, version, profile, active):
    """The page's row for one prepared release of one profile."""
    data = read(d)
    state = data.get('state', 'NOT VERIFIED')
    runtime = d / 'installation-report.json'
    details = {}
    if runtime.is_file() and not runtime.is_symlink():
        details = json.loads(runtime.read_text())
        if state == 'INSTALLING' and details.get('phase') in BUSY:
            state = details['phase']
    review, configuration, recovery = reviewed(d, version, profile, details)
    runtime_check = check_report(d / 'runtime-verification.json')
    recovery_check = check_report(d / 'recovery-verification.json')
    if state in BUSY and not active:
        state = 'INTERRUPTED'
    if state == 'READY TO INSTALL' and not is_ready(d, version, profile):
        state = 'NOT VERIFIED'
    if state == 'COMPRESSING' and active:
        parts = list(d.glob('.ghcr-*.part'))
        if parts:
            data['archive_bytes'] = max(p.stat().st_size for p in parts)
    return dict(
        version=version,
        profile=profile,
        state=state,
        ready=state == 'READY TO INSTALL',
        review=review,
        configuration=configuration,
        runtime_check=runtime_check,
        recovery=recovery,
        recovery_check=recovery_check,
        done=data.get('done'),
        total=data.get('total'),
        archive_bytes=data.get('archive_bytes'),
        rate=data.get('rate') if state == 'COMPRESSING' else None,
        compression=pick(data, COMPRESSION_KEYS) if state == 'COMPRESSING' else {},
        elapsed=max(0, (time.time() if state in BUSY and active else data.get('updated', 0)) - data.get('started', 0)),
        free=shutil.disk_usage(d).free,
        error=data.get('error', ''),
        verified=state in ('READY TO INSTALL', 'INSTALLED'),
        runtime=pick(details, REPORT_KEYS),
        # A failed start after a verified migration can be retried, not after a configuration recovery.
        retry=bool(
            configuration
            and not recovery
            and details.get('migration_verified')
            and details.get('phase') in RETRY_PHASES
        ),
    )


def inventory(active=False):
    """One row per prepared release and profile in the cache, newest first; ``active`` while a job runs."""
    root = cache_root()
    rows = []
    if not root.exists():
        return rows
    for folder in sorted(root.iterdir(), reverse=True):
        if folder.is_symlink() or not folder.is_dir() or not re.fullmatch(VERSION, folder.name):
            continue
        for profile in ('malcolm', 'hedgehog'):
            d = folder / profile
            if not d.is_dir() or d.is_symlink():
                continue
            try:
                rows.append(release_row(d, folder.name, profile, active))
            except (OSError, ValueError, TypeError):
                rows.append(dict(version=folder.name, profile=profile, state='NOT VERIFIED', ready=False))
    return rows


if __name__ == '__main__':
    if sys.argv[1] == 'list':
        print(json.dumps(inventory(len(sys.argv) > 2 and sys.argv[2] == 'active')))
    elif sys.argv[1] == 'ready':
        v = version(sys.argv[2])
        sys.exit(0 if is_ready(cache_root() / v / 'malcolm', v, 'malcolm') else 1)
