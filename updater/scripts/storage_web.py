"""Inspect storage and remove explicitly selected, unprotected cached image archives.
Cache manipulation runs as the Malcolm user, not as root. Backups/reports remain.
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import release
from storage_config import settings, cache_root
from transfer_guard import hold, busy

HOST = Path('/var/lib/malcolm-updater/host')
ROOT = Path('/home/malcolm/Malcolm')
AUDIT = Path('/home/.malcolm-updater-state/storage-audit.jsonl')


def key(v):
    return tuple(map(int, v.split('.')))


def cache_files(version, profile):
    release.version(version)
    if profile not in ('malcolm', 'hedgehog'):
        raise ValueError('Invalid profile')
    base = cache_root()
    directory = base / version / profile
    if not directory.is_dir() or directory.resolve() != directory.absolute():
        return []
    files = []
    for f in directory.iterdir():
        if f.is_symlink() or not f.is_file():
            continue
        name = f.name
        if (
            release.is_image(name, profile)
            or re.fullmatch(rf'{profile}_[0-9.]+_images\.tar\.xz', name)
            or name == f'malcolm-{version}_hedgehog_images.tar.xz'
            and profile == 'hedgehog'
        ):
            files.append(f)
    return files


def remove_cache_files(version, profile):
    files = cache_files(version, profile)
    for f in files:
        f.unlink()
    return [f.name for f in files]


def local_inventory():
    base = cache_root()
    rows = []
    if not base.exists():
        return rows
    for directory in sorted(base.iterdir()):
        if not directory.is_dir() or directory.is_symlink() or not re.fullmatch(release.VERSION, directory.name):
            continue
        for profile in ('malcolm', 'hedgehog'):
            files = cache_files(directory.name, profile)
            if not files:
                continue
            stats = {(f.stat().st_dev, f.stat().st_ino): f.stat().st_blocks * 512 for f in files}
            rows.append(
                dict(
                    kind="cache",
                    version=directory.name,
                    profile=profile,
                    bytes=sum(stats.values()),
                    source="GHCR local" if (directory / profile / "registry-build.json").is_file() else "Archive",
                )
            )
    return rows


def local_call(*args):
    """Run the cache part as the installation user (the backend already is; from root, runuser)."""
    from privileges import as_user

    return json.loads(subprocess.check_output(as_user([sys.executable, '-B', __file__, *args], ROOT), text=True))


def runtime_inventory():
    import application as app

    current = app.detect_current_version(ROOT)[0]
    raw = subprocess.check_output(
        ['docker', 'image', 'ls', '--no-trunc', '--format', '{{.Repository}}:{{.Tag}}\t{{.ID}}'], text=True
    )
    images = {}
    for line in raw.splitlines():
        ref, imageid = line.split('\t', 1)
        m = re.fullmatch(r'(?:ghcr\.io/)?(?:idaholab|cisagov)/malcolm/[^:]+:(\d{2}\.\d{2}\.\d+)', ref)
        if m:
            images.setdefault(m[1], []).append((ref, imageid))
    ids = subprocess.check_output(['docker', 'ps', '-aq'], text=True).split()
    containers = json.loads(subprocess.check_output(['docker', 'inspect', *ids], text=True)) if ids else []
    used = {c['Image'] for c in containers}
    older_images = [v for v in images if key(v) < key(current)]
    protected = {current: 'Active version'}
    if older_images:
        protected[max(older_images, key=key)] = 'Rollback-images'
    for version, refs in images.items():
        if any(imageid in used for _, imageid in refs):
            protected[version] = 'Images used by a container'
    return current, images, protected


def catalog_inventory():
    import overview

    root = HOST / 'catalog'
    # Fail closed on malformed decision/approval files rather than risk deleting a transfer.
    referenced = set()
    for sub in ('approvals', 'installation-decisions'):
        for f in (root / sub).glob('*.json'):
            item = json.loads(f.read_text())
            if item.get('manifest'):
                referenced.add(item['manifest'])
            else:
                raise ValueError('Invalid catalogue record')
    for f in (HOST / 'receipts').glob('*.json'):
        # Includes active progress and completed receipts; do not remove history.
        m = re.search(r'-([0-9a-f]{64})(?:\.progress)?\.json$', f.name)
        if m:
            referenced.add(m[1])
    rows = []
    for mid, m in overview.menu.releases():
        release.version(m['version'])
        if not re.fullmatch('[0-9a-f]{64}', mid):
            raise ValueError('Invalid catalogue ID')
        reason = 'Approval, receipt or installation history' if mid in referenced else ''
        if busy(HOST / 'receipts', mid):
            reason = 'Active transfer/request'
        rows.append(
            dict(
                kind='catalog',
                version=m['version'],
                profile='hedgehog catalogue',
                manifest=mid,
                bytes=m['size'],
                protected=reason,
            )
        )
    return rows


def archive_protection(rows):
    import application as app

    current = app.detect_current_version(ROOT)[0]
    older = [r['version'] for r in rows if r['profile'] == 'malcolm' and key(r['version']) < key(current)]
    reasons = {(max(older, key=key), 'malcolm'): 'Rollback package'} if older else {}
    for row in catalog_inventory():
        reasons[row['version'], 'hedgehog'] = 'Published sensor release'
    return reasons


def image_rows():
    _, images, reasons = runtime_inventory()
    return [
        dict(kind='images', version=v, profile=f'Docker-images ({len(refs)})', bytes=None, protected=reasons.get(v, ''))
        for v, refs in images.items()
    ]


def inventory():
    cfg = settings()
    base = cache_root()
    rows = local_call('list')
    try:
        reasons = archive_protection(rows)
    except Exception as exc:  # any failure protects every row (fail closed); the cause goes to the journal
        print(f"archive protection not verifiable: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        reasons = {(r['version'], r['profile']): 'Version/protection cannot be verified' for r in rows}
    for r in rows:
        r['protected'] = reasons.get((r['version'], r['profile']), '')
    inventory_error = ""
    try:
        rows.extend(catalog_inventory() + image_rows())
    except Exception as exc:
        inventory_error = f"Runtime/catalogue not fully verifiable: {exc}"
    locations = []
    for label, path in [
        ('System', '/'),
        ('Docker/containerd', '/var/lib/containerd'),
        ('Docker', '/var/lib/docker'),
        ('Releases', str(base)),
        ('Catalogue', str(HOST / 'catalog')),
        ('Logs', '/var/log'),
    ]:
        q = Path(path)
        while not q.exists():
            q = q.parent
        d = shutil.disk_usage(q)
        locations.append(dict(label=label, path=path, total=d.total, free=d.free))
    return dict(
        locations=locations,
        releases=rows,
        retain_updates=cfg['retain_updates'],
        cache_root=str(base),
        warning=inventory_error,
    )


def audit(event):
    event['time'] = int(time.time())
    with AUDIT.open('a') as f:
        f.write(json.dumps(event) + '\n')
        f.flush()
        os.fsync(f.fileno())
    return event


def delete(item):
    version = release.version(item['version'])
    kind = item.get('kind', 'cache')
    if kind == 'cache':
        rows = local_call('list')
        profile = item['profile']
        reasons = archive_protection(rows)
        if (version, profile) in reasons:
            raise ValueError('Deletion blocked: ' + reasons[version, profile])
        before = shutil.disk_usage(cache_root()).free
        audit(dict(kind=kind, version=version, profile=profile, status='requested'))
        result = local_call('delete', version, profile)
        after = shutil.disk_usage(cache_root()).free
        return audit(
            dict(kind=kind, version=version, profile=profile, files=result, freed_bytes=max(0, after - before))
        )
    if kind == 'catalog':
        mid = item.get('manifest', '')
        if not re.fullmatch(r'[a-f0-9]{64}', mid):
            raise ValueError('Invalid catalogue manifest')
        try:
            with hold(HOST / 'receipts', mid, exclusive=True, nonblocking=True):
                return delete_catalogue(version, mid)
        except BlockingIOError:
            raise ValueError('Deletion blocked: active transfer/request') from None
    if kind == 'images':
        current, images, reasons = runtime_inventory()
        if version not in images or version in reasons:
            raise ValueError('Runtime version is active, protected or missing')
        path = Path('/var/lib/containerd') if Path('/var/lib/containerd').exists() else Path('/var/lib/docker')
        before = shutil.disk_usage(path).free
        removed = []
        for ref, _ in images[version]:
            # Recheck the current and protected versions immediately before each non-forced removal.
            now, _, protection = runtime_inventory()
            if now != current or version in protection:
                raise ValueError('Runtime protection changed')
            audit(dict(kind=kind, version=version, ref=ref, status='requested'))
            subprocess.run(['docker', 'image', 'rm', ref], check=True, capture_output=True)
            removed.append(ref)
            audit(dict(kind=kind, version=version, ref=ref, status='deleted'))
        return audit(
            dict(kind=kind, version=version, files=removed, freed_bytes=max(0, shutil.disk_usage(path).free - before))
        )
    raise ValueError('Invalid deletion type')


def delete_catalogue(version, mid):
    # Already exclusively locked: recheck grants/history without re-locking this manifest.
    root = HOST / 'catalog'
    for sub in ('approvals', 'installation-decisions'):
        for f in (root / sub).glob('*.json'):
            item = json.loads(f.read_text())
            if not item.get('manifest') or item['manifest'] == mid:
                raise ValueError('Catalogue release protected by approval or decision')
    if any((HOST / 'receipts').glob('*-' + mid + '.json')) or any(
        (HOST / 'receipts').glob('*-' + mid + '.progress.json')
    ):
        raise ValueError('Catalogue release protected by receipt or checkpoint')
    import overview

    m = dict(overview.menu.releases()).get(mid)
    if not m or m['version'] != version:
        raise ValueError('Catalogue release missing')
    folder = root / 'releases' / mid
    if not folder.is_dir() or folder.resolve() != folder or folder.stat().st_uid != 0:
        raise ValueError('Unsafe catalogue directory')
    archive = folder / 'envelope.json'
    if archive.is_symlink() or not archive.is_file():
        raise ValueError('Invalid catalogue manifest')
    record = AUDIT.parent / 'deleted-manifests'
    record.mkdir(mode=0o700, exist_ok=True)
    if record.is_symlink() or record.stat().st_uid != 0:
        raise ValueError('Invalid audit directory')
    from catalog import publish

    publish(record / (mid + '.json'), archive.read_bytes())
    before = shutil.disk_usage(folder.parent).free
    audit(dict(kind='catalog', version=version, manifest=mid, status='requested'))
    shutil.rmtree(folder)
    return audit(
        dict(
            kind='catalog',
            version=version,
            manifest=mid,
            status='deleted',
            freed_bytes=max(0, shutil.disk_usage(folder.parent).free - before),
        )
    )


if __name__ == '__main__':
    if os.geteuid() == 0:
        raise SystemExit('Cache action must not run as root')
    if sys.argv[1:] == ['list']:
        print(json.dumps(local_inventory()))
    elif len(sys.argv) == 4 and sys.argv[1] == 'delete':
        print(json.dumps(remove_cache_files(sys.argv[2], sys.argv[3])))
    else:
        raise SystemExit('Invalid action')
