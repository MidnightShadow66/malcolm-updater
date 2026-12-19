#!/usr/bin/env python3
"""Package an explicitly inherited binary with a new reviewed source tree.

This command does not compile Rust, build a container or prove source-to-binary
reproducibility. The separate source-build wrapper remains the release route for
a fresh binary. Compatibility reuse requires the exact recorded 0.5.7 baseline.
"""

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BASELINE_VERSION = '0.5.7'
BASELINE_SHA256 = '31ecb935f92063c6dd51c96886033b3da66ffcd61ec1314eae60d260f874de6d'
BINARY_SHA256 = '52e1bcd02ae23e4aa72f61509aa71ca0310efeff335b32452f5ae4151028cf76'
CONFIG_SHA256 = '3090439996ba5d738b0a7fed6f10df9d6578187ae423fe0a5d6c291348fb0afc'
LAYER_SHA256 = '5bfd95da439237adffdde63c0ac4d89e2feaec0d88de816b01a1541fbabe222f'
EXCLUDED_DIRECTORIES = {
    '__pycache__',
    '.pytest_cache',
    '.mypy_cache',
    '.ruff_cache',
    '.git',
    'target',
    'dist',
    '.venv',
    'venv',
}
EXCLUDED_FILES = {'SOURCE-SHA256SUMS', '.coverage', '.DS_Store'}
GENERATED_NAMES = {'updater.tar', 'IMAGE-ID', 'LAYER-ID', 'SHA256SUMS', 'BUILD-PROVENANCE.json'}
MAX_MEMBER = 64 * 1024 * 1024
MAX_TOTAL = 128 * 1024 * 1024


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def file_sha256(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def canonical_json(value):
    return (json.dumps(value, indent=2, sort_keys=True) + '\n').encode('utf-8')


def safe_name(name):
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or path.as_posix() != name or name in ('', '.'):
        raise ValueError('Unsafe archive member name')
    return name


def read_tar(data):
    """Read bounded regular members without extracting a potentially unsafe tar."""
    files = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:*') as archive:
        for member in archive:
            name = safe_name(member.name)
            if member.isdir():
                continue
            if not member.isfile() or name in files or member.size > MAX_MEMBER:
                raise ValueError('Unsupported, duplicated or oversized archive member')
            total += member.size
            if total > MAX_TOTAL:
                raise ValueError('Archive contents exceed their bound')
            value = archive.extractfile(member).read(MAX_MEMBER + 1)
            if len(value) != member.size:
                raise ValueError('Incomplete archive member')
            files[name] = value
    return files


def verify_checksums(files, name='SHA256SUMS'):
    if name not in files:
        raise ValueError('Missing internal checksum inventory')
    inventory = {}
    for line in files[name].decode('utf-8').splitlines():
        match = re.fullmatch(r'([a-f0-9]{64})  (.+)', line)
        if match is None:
            raise ValueError('Malformed checksum inventory')
        digest, member = match.groups()
        safe_name(member)
        if member in inventory or member == name:
            raise ValueError('Duplicate or self-referencing checksum entry')
        inventory[member] = digest
    if set(inventory) != set(files) - {name}:
        raise ValueError('Checksum inventory does not cover the complete package')
    for member, expected in inventory.items():
        if sha256(files[member]) != expected:
            raise ValueError('Internal checksum mismatch: ' + member)


def verified_image(data):
    files = read_tar(data)
    manifest = json.loads(files.get('manifest.json', b'null'))
    if not isinstance(manifest, list) or len(manifest) != 1 or not isinstance(manifest[0], dict):
        raise ValueError('Expected exactly one inherited image')
    image = manifest[0]
    config_name = CONFIG_SHA256 + '.json'
    layer_name = LAYER_SHA256 + '/layer.tar'
    if image != {
        'Config': config_name,
        'Layers': [layer_name],
        'RepoTags': [f'malcolm-updater:{BASELINE_VERSION}-local'],
    } or set(files) != {'manifest.json', config_name, layer_name}:
        raise ValueError('Inherited image layout does not match the reviewed baseline')
    config, layer = files[config_name], files[layer_name]
    if sha256(config) != CONFIG_SHA256 or sha256(layer) != LAYER_SHA256:
        raise ValueError('Inherited image digest mismatch')
    config_object = json.loads(config)
    if (
        config_object.get('architecture') != 'amd64'
        or config_object.get('os') != 'linux'
        or config_object.get('config', {}).get('User') != '10001:10001'
        or config_object.get('rootfs', {}).get('diff_ids') != ['sha256:' + LAYER_SHA256]
    ):
        raise ValueError('Inherited image configuration is unexpected')
    layer_files = read_tar(layer)
    if set(layer_files) != {'usr/local/bin/malcolm-updater'}:
        raise ValueError('Inherited layer contains unexpected files')
    binary = layer_files['usr/local/bin/malcolm-updater']
    if sha256(binary) != BINARY_SHA256:
        raise ValueError('Inherited executable digest mismatch')
    return config, layer


def verified_baseline(path, expected):
    if expected != BASELINE_SHA256:
        raise ValueError('This compatibility builder only accepts the reviewed 0.5.7 baseline digest')
    if Path(path).is_symlink() or file_sha256(path) != expected:
        raise ValueError('Baseline archive SHA-256 mismatch')
    if Path(path).stat().st_size > MAX_TOTAL:
        raise ValueError('Baseline archive exceeds its bound')
    files = read_tar(Path(path).read_bytes())
    verify_checksums(files)
    if files.get('VERSION', b'').strip() != BASELINE_VERSION.encode():
        raise ValueError('Baseline product version mismatch')
    provenance = json.loads(files['BUILD-PROVENANCE.json'])
    if (
        provenance.get('binary_sha256') != BINARY_SHA256
        or provenance.get('image_config_digest') != 'sha256:' + CONFIG_SHA256
        or provenance.get('image_layer_digest') != 'sha256:' + LAYER_SHA256
        or provenance.get('new_rust_compilation') is not False
    ):
        raise ValueError('Baseline provenance disagrees with pinned artifact digests')
    return verified_image(files['updater.tar'])


def add_member(archive, name, data, mode=0o644):
    safe_name(name)
    member = tarfile.TarInfo(name)
    member.size = len(data)
    member.mode = mode
    member.mtime = 0
    member.uid = member.gid = 0
    member.uname = member.gname = 'root'
    archive.addfile(member, io.BytesIO(data))


def add_directory(archive, name):
    """Record public code directories so extraction cannot inherit a private umask."""
    safe_name(name)
    member = tarfile.TarInfo(name)
    member.type = tarfile.DIRTYPE
    member.mode = 0o755
    member.mtime = 0
    member.uid = member.gid = 0
    member.uname = member.gname = 'root'
    archive.addfile(member)


def image_archive(config, layer, version):
    manifest = [
        {
            'Config': CONFIG_SHA256 + '.json',
            'Layers': [LAYER_SHA256 + '/layer.tar'],
            'RepoTags': [f'malcolm-updater:{version}-local'],
        }
    ]
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        add_member(archive, CONFIG_SHA256 + '.json', config)
        add_member(archive, LAYER_SHA256 + '/layer.tar', layer)
        add_member(archive, 'manifest.json', canonical_json(manifest))
    return stream.getvalue()


def source_files(root):
    """Create a complete source inventory, rejecting binaries and link tricks."""
    root = Path(root)
    files = []
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root)
        if set(relative.parts) & EXCLUDED_DIRECTORIES or path.name in EXCLUDED_FILES or path.suffix == '.pyc':
            continue
        if path.is_symlink():
            raise ValueError('Source inventory contains a symlink: ' + str(relative))
        if path.is_dir():
            continue
        if not path.is_file() or path.name in GENERATED_NAMES or path.suffix in ('.tar', '.gz', '.zip', '.exe', '.so'):
            raise ValueError('Generated or irregular artifact in source: ' + str(relative))
        data = path.read_bytes()
        if b'\x00' in data or data.startswith((b'\x7fELF', b'MZ', b'PK\x03\x04')):
            raise ValueError('Binary artifact in source: ' + str(relative))
        files.append(path)
    return files


def checksum_text(root, files):
    return ''.join(f'{file_sha256(path)}  {path.relative_to(root).as_posix()}\n' for path in sorted(files))


def deterministic_tar(root, files, destination):
    files = sorted(files)
    directories = {
        parent.as_posix() for path in files for parent in path.relative_to(root).parents if parent != Path('.')
    }
    with Path(destination).open('xb') as raw:
        with gzip.GzipFile(filename='', fileobj=raw, mode='wb', compresslevel=6, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode='w', format=tarfile.USTAR_FORMAT) as archive:
                for directory in sorted(directories, key=lambda name: (len(PurePosixPath(name).parts), name)):
                    add_directory(archive, directory)
                for path in files:
                    relative = path.relative_to(root).as_posix()
                    mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
                    add_member(archive, relative, path.read_bytes(), mode)


def stage_source(source, destination):
    files = source_files(source)
    for path in files:
        output = destination / path.relative_to(source)
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, output)
        output.chmod(0o755 if path.stat().st_mode & 0o111 else 0o644)
    copied = [destination / path.relative_to(source) for path in files]
    inventory = destination / 'SOURCE-SHA256SUMS'
    inventory.write_text(checksum_text(destination, copied))
    return [*copied, inventory]


def package(baseline, expected, output, root=ROOT):
    root, output = Path(root).resolve(), Path(output).resolve()
    config, layer = verified_baseline(baseline, expected)
    version = (root / 'updater/VERSION').read_text().strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+', version) or version == BASELINE_VERSION:
        raise ValueError('A distinct semantic product version is required')
    output.mkdir(parents=True, exist_ok=True)
    names = [
        f'malcolm-updater-{version}-source-review.tar.gz',
        f'malcolm-updater-{version}-otap-linux-amd64.tar.gz',
    ]
    if any((output / name).exists() or (output / (name + '.sha256')).exists() for name in names):
        raise FileExistsError('Refusing to overwrite an existing release artifact')
    with tempfile.TemporaryDirectory(prefix='malcolm-package-') as scratch:
        work = Path(scratch)
        source = work / 'source'
        source.mkdir()
        source_inventory = stage_source(root, source)
        source_tar = work / names[0]
        deterministic_tar(source, source_inventory, source_tar)
        stage = work / 'release'
        shutil.copytree(source / 'updater', stage)
        shutil.copy2(source / 'Dockerfiles/updater.Dockerfile', stage / 'references/updater.Dockerfile')
        shutil.copytree(source / 'docs/updater', stage / 'references/development')
        for name in ('LICENSE', 'NOTICE'):
            shutil.copy2(source / name, stage / name)
        shutil.copy2(source / 'docs/updater/TEST-REPORT.md', stage / 'TEST-REPORT.md')
        (stage / 'updater.tar').write_bytes(image_archive(config, layer, version))
        (stage / 'IMAGE-ID').write_text('sha256:' + CONFIG_SHA256 + '\n')
        (stage / 'LAYER-ID').write_text('sha256:' + LAYER_SHA256 + '\n')
        provenance = {
            'version': version,
            'mode': 'compatibility-reused-binary',
            'baseline': BASELINE_VERSION,
            'baseline_archive_sha256': expected,
            'source_review_archive_sha256': file_sha256(source_tar),
            'source_inventory_sha256': file_sha256(source / 'SOURCE-SHA256SUMS'),
            'binary_sha256': BINARY_SHA256,
            'rust_component_version': '0.2.0',
            'image_config_digest': 'sha256:' + CONFIG_SHA256,
            'image_layer_digest': 'sha256:' + LAYER_SHA256,
            'new_rust_compilation': False,
            'new_container_build': False,
            'image_change': 'RepoTags only; exact baseline config, layer and executable bytes retained',
            'packaging': 'Parent-first 0755 directories; sorted USTAR files; uid/gid 0; normalized file modes; gzip mtime 0',
            'note': 'Compatibility artifact. Not a signed attestation or source-to-binary reproducibility claim.',
        }
        (stage / 'BUILD-PROVENANCE.json').write_bytes(canonical_json(provenance))
        files = sorted(path for path in stage.rglob('*') if path.is_file())
        (stage / 'SHA256SUMS').write_text(checksum_text(stage, files))
        files.append(stage / 'SHA256SUMS')
        deploy_tar = work / names[1]
        deterministic_tar(stage, files, deploy_tar)
        # Verify the finished package as a consumer would, before installation
        # into the output directory. Neither package is an executed deployment.
        verify_checksums(read_tar(deploy_tar.read_bytes()))
        verify_checksums(read_tar(source_tar.read_bytes()), 'SOURCE-SHA256SUMS')
        for path in (source_tar, deploy_tar):
            (work / (path.name + '.sha256')).write_text(f'{file_sha256(path)}  {path.name}\n')
        for name in names:
            shutil.copyfile(work / name, output / name)
            shutil.copyfile(work / (name + '.sha256'), output / (name + '.sha256'))
        return {
            'version': version,
            'mode': provenance['mode'],
            'artifacts': [{'path': str(output / name), 'sha256': file_sha256(output / name)} for name in names],
            'new_rust_compilation': False,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', required=True, type=Path)
    parser.add_argument('--expected-baseline-sha256', required=True)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--check-baseline', action='store_true', help='Verify inherited input only; create no package')
    args = parser.parse_args()
    if args.check_baseline:
        verified_baseline(args.baseline, args.expected_baseline_sha256)
        print('BASELINE AND INHERITED BINARY/CONFIG/LAYER: VERIFIED')
    else:
        if args.output is None:
            parser.error('--output is required unless --check-baseline is used')
        print(json.dumps(package(args.baseline, args.expected_baseline_sha256, args.output), indent=2))


if __name__ == '__main__':
    main()
