"""Package a source-built binary as the self-extracting installer (install.run).

tools/build-release.sh compiles the binary in the digest-pinned Rust image and calls this script. The
payload is the updater tree with LICENSE, NOTICE, the test report, the development references, the
container image archive, BUILD-PROVENANCE.json and SHA256SUMS, as a deterministic tar.gz (the archive
helpers of package-compatibility.py). The header is updater/install-run.sh.in with the version and the
payload's SHA-256 filled in. Output: malcolm-updater-<version>-install.run and its .sha256.
"""

import argparse
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
# Packaged from the repository; the provenance records the commit, so these paths must be committed.
PACKAGED = ['updater', 'docs/updater', 'Dockerfiles/updater.Dockerfile', 'LICENSE', 'NOTICE']
GENERATED = ('updater.tar', 'IMAGE-ID', 'LAYER-ID', 'SHA256SUMS', 'BUILD-PROVENANCE.json', 'TEST-REPORT.md')
MARKER = b'__MALCOLM_UPDATER_ARCHIVE__\n'

spec = importlib.util.spec_from_file_location('package_compatibility', ROOT / 'tools/package-compatibility.py')
archive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive)


def git(*args):
    return subprocess.run(['git', '-C', ROOT, *args], check=True, capture_output=True, text=True).stdout


def rustc(path):
    """Release and commit from `rustc -vV` as run in the build image."""
    fields = dict(line.split(': ', 1) for line in path.read_text().splitlines() if ': ' in line)
    return fields['release'], fields['commit-hash']


def stage_tree(stage):
    shutil.copytree(ROOT / 'updater', stage, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'target'))
    for name in GENERATED:
        if (stage / name).exists():
            raise ValueError(f'Unexpected generated artifact in source: {name}')
    shutil.copy2(ROOT / 'Dockerfiles/updater.Dockerfile', stage / 'references/updater.Dockerfile')
    shutil.copytree(ROOT / 'docs/updater', stage / 'references/development')
    for name in ('LICENSE', 'NOTICE'):
        shutil.copy2(ROOT / name, stage / name)
    shutil.copy2(ROOT / 'docs/updater/TEST-REPORT.md', stage / 'TEST-REPORT.md')


def image_members(path):
    """Config and layer bytes of the single-image archive written by scripts/image.py."""
    with tarfile.open(path) as image:
        manifest = json.load(image.extractfile('manifest.json'))[0]
        config = image.extractfile(manifest['Config']).read()
        layer = image.extractfile(manifest['Layers'][0]).read()
    if json.loads(config)['architecture'] != 'amd64':
        raise ValueError('Only Linux amd64 is supported by this installer')
    return config, layer


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('binary', type=Path, help='static malcolm-updater ELF built from this commit')
    parser.add_argument('--rust-base', required=True, help='the digest-pinned image the binary was built in')
    parser.add_argument('--rustc-version', required=True, type=Path, help='output of rustc -vV in that image')
    parser.add_argument('--build-command', required=True, help='the cargo command that built the binary')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'(?:docker.io/library/)?rust:1\.93\.0-bookworm@sha256:[a-f0-9]{64}', args.rust_base):
        parser.error('A reviewed digest-pinned official Rust image is required')
    if git('status', '--porcelain', '--', *PACKAGED):
        parser.error('Commit the packaged sources first: ' + ' '.join(PACKAGED))
    version = (ROOT / 'updater/VERSION').read_text().strip()
    name = f'malcolm-updater-{version}-install.run'
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if (output / name).exists() or (output / (name + '.sha256')).exists():
        raise FileExistsError(f'Refusing to overwrite {output / name}')
    release, commit = rustc(args.rustc_version)
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        stage = work / 'release'
        stage_tree(stage)
        subprocess.run(
            [sys.executable, stage / 'scripts/image.py', args.binary.resolve(), stage / 'updater.tar'], check=True
        )
        config, layer = image_members(stage / 'updater.tar')
        for label, data in [('IMAGE-ID', config), ('LAYER-ID', layer)]:
            (stage / label).write_text('sha256:' + archive.sha256(data) + '\n')
        provenance = {
            'version': version,
            'mode': 'source-build-pinned-image',
            'source_commit': git('rev-parse', 'HEAD').strip(),
            'rust_base': args.rust_base,
            'pinned_rust_image': True,
            'rustc_release': release,
            'rustc_commit': commit,
            'build_command': args.build_command,
            'rust_component_version': tomllib.loads((ROOT / 'updater/source/Cargo.toml').read_text())['package'][
                'version'
            ],
            'cargo_lock_sha256': archive.file_sha256(ROOT / 'updater/source/Cargo.lock'),
            'binary_sha256': archive.file_sha256(args.binary),
            'image_config_digest': 'sha256:' + archive.sha256(config),
            'image_layer_digest': 'sha256:' + archive.sha256(layer),
            'new_rust_compilation': True,
            'new_container_build': True,
            'packaging': 'Parent-first 0755 directories; sorted USTAR files; uid/gid 0; normalized file modes; gzip mtime 0',
            'note': 'Release candidate built from source_commit in rust_base. Not a signed attestation.',
        }
        (stage / 'BUILD-PROVENANCE.json').write_bytes(archive.canonical_json(provenance))
        # The packaged unit tests and the transfer tests against this binary, before anything is written.
        subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', stage / 'tests'], cwd=stage, check=True)
        subprocess.run(['bash', stage / 'source/tests/run-otap.sh'], cwd=stage, check=True)
        files = sorted(path for path in stage.rglob('*') if path.is_file() and '__pycache__' not in path.parts)
        (stage / 'SHA256SUMS').write_text(archive.checksum_text(stage, files))
        payload = work / 'package.tar.gz'
        archive.deterministic_tar(stage, [*files, stage / 'SHA256SUMS'], payload)
        archive.verify_checksums(archive.read_tar(payload.read_bytes()))
        digest = archive.file_sha256(payload)
        header = (ROOT / 'updater/install-run.sh.in').read_text()
        header = header.replace('@VERSION@', version).replace('@SHA256@', digest).encode()
        if not header.endswith(MARKER):
            raise ValueError('install-run.sh.in must end with the archive marker line')
        target = work / name
        target.write_bytes(header + payload.read_bytes())
        target.chmod(0o644)
        (work / (name + '.sha256')).write_text(f'{archive.file_sha256(target)}  {name}\n')
        for path in (target, work / (name + '.sha256')):
            shutil.copy2(path, output / path.name)
    print(output / name)


if __name__ == '__main__':
    main()
