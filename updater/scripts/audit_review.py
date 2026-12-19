"""Read and export only the updater's value-free configuration review reports.

This worker runs as the Malcolm account. It never follows a browser-supplied
path and never exports backups, raw ENV files, private plans or process logs.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

from release import version
from storage_config import cache_root

MAX_REPORT_BYTES = 262144
MAX_BUNDLE_BYTES = 1048576
AUDIT_DIRECTORY = re.compile(r'config-(?:audit|plan)-[A-Za-z0-9._-]+')
REPORT_NAME = re.compile(r'(?:env|relocation)-verification(?:-[A-Za-z0-9_-]+)?\.txt')
PUBLIC_KEYS = {
    'schema',
    'plan_id',
    'source_version',
    'target_version',
    'profile',
    'status',
    'native_validation',
    'summary',
    'actions',
    'relocations',
}


def validate_public_plan(item):
    """Reject private data accidentally placed in the public plan file."""
    if not isinstance(item, dict) or set(item) != PUBLIC_KEYS or item.get('schema') != 2:
        raise ValueError('Legacy, private or unknown plan; rebuild a version 2 public plan before review')
    if not re.fullmatch(r'[a-f0-9]{64}', str(item['plan_id'])):
        raise ValueError('Invalid public plan identity')
    if any(not isinstance(item[k], str) for k in ('source_version', 'target_version', 'profile', 'status')):
        raise ValueError('Invalid public plan metadata')
    native = item['native_validation']
    if (
        not isinstance(native, dict)
        or set(native) != {'status', 'passes'}
        or native['status'] != 'MATCHED'
        or type(native['passes']) is not int
        or native['passes'] < 1
    ):
        raise ValueError('Public plan has no validated native migration evidence')
    if not isinstance(item['summary'], dict) or any(
        not isinstance(k, str) or type(v) is not int or v < 0 for k, v in item['summary'].items()
    ):
        raise ValueError('Invalid public plan summary')
    for field, keys in (
        ('actions', {'action', 'file', 'key', 'source_file', 'source_key', 'reason'}),
        ('relocations', {'source', 'target', 'action', 'reason'}),
    ):
        rows = item[field]
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or set(row) - keys or any(not isinstance(v, str) for v in row.values())
            for row in rows
        ):
            raise ValueError('Invalid public plan entries')
    return item


def read_text(path, limit=MAX_REPORT_BYTES):
    """Bounded no-follow read; reject non-regular files, including FIFOs."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError('Unsafe or oversized review report: ' + path.name)
        with os.fdopen(descriptor, 'rb', closefd=False) as handle:
            data = handle.read(limit + 1)
        if len(data) > limit:
            raise ValueError('Review report exceeds the size limit')
        return data.decode('utf-8')
    finally:
        os.close(descriptor)


def safe_child(directory, value, *, is_directory=False):
    """Resolve one immediate child without accepting a traversal or symlink."""
    directory = Path(directory)
    if not isinstance(value, (str, Path)):
        raise ValueError('Invalid review path')
    path = Path(value)
    if path.is_absolute():
        if path.parent != directory:
            raise ValueError('Review path is outside the selected release')
    elif len(path.parts) == 1 and path.name not in ('', '.', '..'):
        path = directory / path
    else:
        raise ValueError('Invalid review path')
    if path.is_symlink() or (is_directory and not path.is_dir()):
        raise ValueError('Unsafe or missing review path')
    return path


def release_directory(tag, profile='malcolm'):
    if profile not in ('malcolm', 'hedgehog'):
        raise ValueError('Invalid profile')
    root = cache_root()
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Release storage is unavailable')
    folder = safe_child(root, version(tag), is_directory=True)
    return safe_child(folder, profile, is_directory=True)


def review_directory(directory):
    """Prefer current evidence; allow explicit, value-free legacy recovery."""
    legacy = None
    for metadata in ('installation-report.json', 'migration-review.json', 'configuration-recovery.json'):
        path = directory / metadata
        if not path.exists() and not path.is_symlink():
            continue
        item = json.loads(read_text(path))
        if not isinstance(item, dict):
            raise ValueError('Invalid review metadata')
        if item.get('audit'):
            result = safe_child(directory, item['audit'], is_directory=True)
            if not AUDIT_DIRECTORY.fullmatch(result.name):
                raise ValueError('Unexpected review directory name')
            public = result / 'migration-plan.json'
            if public.exists() or public.is_symlink():
                return result
            legacy = result
    if legacy is not None:
        return legacy
    candidates = [p for p in directory.iterdir() if AUDIT_DIRECTORY.fullmatch(p.name)]
    if not candidates:
        raise ValueError('No configuration plan is available; prepare this release first')
    # Timestamped directories are lexically ordered. Do not select by an
    # operator-controlled filesystem modification time.
    return safe_child(directory, sorted(candidates)[-1].name, is_directory=True)


def bundle(tag, kind='audit', profile='malcolm'):
    if kind not in ('plan', 'audit'):
        raise ValueError('Invalid review kind')
    tag = version(tag)
    directory = release_directory(tag, profile)
    audit = review_directory(directory)
    # The public plan is intentionally separate from migration-expectations.json.
    # Never load the latter in this web-facing worker.
    if not (audit / 'migration-plan.json').exists():
        raise ValueError('Legacy or missing public plan; rebuild a version 2 plan before review')
    public = validate_public_plan(json.loads(read_text(audit / 'migration-plan.json')))
    if public['target_version'] != tag:
        raise ValueError('Plan target does not match the selected release')
    if public['profile'] != profile:
        raise ValueError('Plan profile does not match the selected profile')
    names = ['migration-plan.txt', 'migration-plan.json']
    if kind == 'audit':
        names.extend(sorted(p.name for p in audit.iterdir() if REPORT_NAME.fullmatch(p.name)))
        if (audit / 'supported-env-restoration.txt').exists():
            names.append('supported-env-restoration.txt')
    files = []
    total = 0
    for name in names:
        text = read_text(audit / name)
        data = text.encode('utf-8')
        total += len(data)
        if total > MAX_BUNDLE_BYTES:
            raise ValueError('Review bundle exceeds the size limit; inspect reports locally')
        files.append({'name': name, 'sha256': hashlib.sha256(data).hexdigest(), 'text': text})
    return {
        'schema': 1,
        'release': tag,
        'profile': profile,
        'kind': kind,
        'audit': audit.name,
        'scope': 'Value-free plan and configuration audit reports only',
        'files': files,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release')
    parser.add_argument('--profile', choices=('malcolm', 'hedgehog'), default='malcolm')
    parser.add_argument('--kind', choices=('plan', 'audit'), default='audit')
    parser.add_argument('--web', action='store_true')
    args = parser.parse_args(argv)
    if args.web:
        item = json.loads(sys.stdin.read(4097))
        if not isinstance(item, dict) or set(item) != {'release', 'kind'}:
            raise ValueError('Invalid review request')
        print(json.dumps(bundle(item['release'], item['kind'])))
    elif args.release:
        print(json.dumps(bundle(args.release, args.kind, args.profile), indent=2))
    else:
        parser.error('--release is required')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise SystemExit(str(exc))
