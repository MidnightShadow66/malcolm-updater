#!/usr/bin/env python3
"""Rebuild configuration evidence from an original backup without changing Malcolm.

This command never stops/starts services, restores ENV values, or declares an
installation successful. Historical data relocation and lifecycle evidence that
was not recorded by older updater versions cannot be recreated after the fact.
"""

import argparse
import datetime as dt
import fcntl
import json
from pathlib import Path
import re
import shutil
import tarfile
import tempfile

import application as app
import config_migration as migration
from release import version


def historical_compose(backup, baseline, target, scratch):
    """Use the original Compose snapshot, never the current config as a baseline."""
    original = scratch / 'original'
    original.mkdir(mode=0o700)
    names = set()
    with tarfile.open(backup, 'r:*') as archive:
        for member in archive:
            name = migration.relative_name(member.name)
            if '/' in name or not re.fullmatch(r'.*compose.*\.ya?ml', name):
                continue
            if name in names or not member.isfile() or member.size > migration.MAX_FILE:
                raise migration.MigrationError('Invalid historical Compose snapshot.')
            names.add(name)
            migration.write_private(original / name, archive.extractfile(member).read())
    if 'docker-compose.yml' not in names:
        raise migration.MigrationError('Original docker-compose.yml is missing from the backup.')
    base = target.parent.parent / 'baseline'
    base.mkdir(exist_ok=True)
    for path in baseline.glob('*compose*.y*ml'):
        migration.read_bytes(migration.safe_path(baseline, path.name))
        shutil.copyfile(path, base / path.name)
    app.check_compose_upgrade(original, target, '')
    # rsync preserves local auxiliary Compose files that the release does not ship.
    for name in names:
        if not (target / name).exists():
            shutil.copyfile(original / name, target / name)


def recover(root, packages, backup, source, target):
    root, packages, backup = Path(root).absolute(), Path(packages).absolute(), Path(backup).absolute()
    if root.is_symlink() or packages.is_symlink() or backup.is_symlink():
        raise migration.MigrationError('Recovery paths must not be symlinks.')
    source, target = version(source), version(target)
    if app.version_key(source) >= app.version_key(target):
        raise migration.MigrationError('Recovery requires the original older release and current target release.')
    if backup.parent != packages or not re.fullmatch(r'pre-upgrade-config-[A-Za-z0-9._-]+\.tar\.gz', backup.name):
        raise migration.MigrationError('Select the original pre-upgrade backup in the release directory.')
    profile = app.detect_profile(root)
    current, _ = app.detect_current_version(root)
    if current != target:
        raise migration.MigrationError('Running release differs from the requested recovery target.')
    app.verify_manifest(packages, [packages / f'malcolm-{v}-docker_install.zip' for v in (source, target)])
    migration.backup_env_bytes(backup)  # Validate inventory before extracting source evidence.
    with tempfile.TemporaryDirectory(prefix='configuration-recovery-', dir=packages) as name:
        scratch = Path(name)
        scratch.chmod(0o700)
        release_root = app.extract_application(packages, target, scratch)
        baseline = app.extract_application(packages, source, scratch)
        historical_compose(backup, baseline, release_root, scratch)
        audit = packages / f"config-audit-recovery-{dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
        state = migration.prepare(
            backup,
            release_root,
            audit,
            root=root,
            source_version=source,
            target_version=target,
            profile=profile,
            recovery=True,
        )
        # Audit both original values plus official rules and reconstructed Compose.
        # A current non-default PIN is not automatically accepted as generated.
        migration.verify(root, audit, audit / 'env-verification-recovery.txt')
    reference = dict(
        schema=2,
        audit=audit.name,
        backup=backup.name,
        target=target,
        source=source,
        profile=profile,
        root=str(root.resolve()),
        plan_id=state['plan_id'],
    )
    migration.write_private(packages / 'configuration-recovery.json', json.dumps(reference, indent=2) + '\n')
    print('CONFIGURATION RECOVERY AUDIT: PASSED', flush=True)
    print('ENV values and Compose match the original backup plus verified target rules.', flush=True)
    print(
        'Historical filesystem migration and updater lifecycle are not verified; installation acceptance is unchanged.',
        flush=True,
    )
    print(f'Report: {audit / "env-verification-recovery.txt"}', flush=True)
    return audit


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/home/malcolm/Malcolm'))
    parser.add_argument('--packages-dir', type=Path, required=True)
    parser.add_argument('--backup', type=Path, required=True)
    parser.add_argument('--source-release', required=True)
    parser.add_argument('--release', required=True)
    args = parser.parse_args(argv)
    root = args.root.absolute()
    with (root.parent / ('.' + root.name + '-upgrade.lock')).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        recover(root, args.packages_dir, args.backup, args.source_release, args.release)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, RuntimeError, tarfile.TarError) as exc:
        raise SystemExit(str(exc)) from None
