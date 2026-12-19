"""Build a locally verified amd64 release archive from public GHCR manifests.
No running containers are stopped. Docker retains completed layers between retries.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tarfile
import urllib.parse
import urllib.request

GIB = 1024**3
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
REF = re.compile(r'ghcr\.io/((?:idaholab|cisagov)/malcolm/[a-z0-9._/-]+):([0-9]{2}\.[0-9]{2}\.[0-9]+)')
ACCEPT = ', '.join(
    (
        'application/vnd.oci.image.index.v1+json',
        'application/vnd.docker.distribution.manifest.list.v2+json',
        'application/vnd.oci.image.manifest.v1+json',
        'application/vnd.docker.distribution.manifest.v2+json',
    )
)


def digest(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def json_response(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=60) as r:
        raw = r.read(16 * 1024**2 + 1)
        if len(raw) > 16 * 1024**2:
            raise ValueError('Registry metadata too large')
        return json.loads(raw), raw, r.headers


def resolve_image(ref, version):
    match = REF.fullmatch(ref)
    if not match or match[2] != version:
        raise ValueError(f'Unexpected container image: {ref}')
    repo, tag = match.groups()
    query = urllib.parse.urlencode(dict(service='ghcr.io', scope=f'repository:{repo}:pull'))
    token, _, _ = json_response('https://ghcr.io/token?' + query)
    headers = {'Authorization': 'Bearer ' + token['token'], 'Accept': ACCEPT, 'User-Agent': 'malcolm-updater/0.9.0'}
    base = 'https://ghcr.io/v2/' + repo

    def get_manifest(selector):
        obj, raw, h = json_response(base + '/manifests/' + selector, headers)
        actual = digest(raw)
        declared = h.get('Docker-Content-Digest')
        if declared and declared != actual:
            raise ValueError('Registry manifest digest mismatch')
        if DIGEST.fullmatch(selector) and actual != selector:
            raise ValueError('Pinned manifest digest mismatch')
        return obj, actual

    obj, index = get_manifest(tag)
    if 'manifests' in obj:
        matches = [
            x
            for x in obj['manifests']
            if x.get('platform', {}).get('os') == 'linux' and x.get('platform', {}).get('architecture') == 'amd64'
        ]
        if len(matches) != 1 or not DIGEST.fullmatch(matches[0].get('digest', '')):
            raise ValueError(f'No unique linux/amd64 manifest: {ref}')
        obj, pinned = get_manifest(matches[0]['digest'])
    else:
        pinned = index
    cfg = obj['config']['digest']
    if not DIGEST.fullmatch(cfg):
        raise ValueError('Invalid config digest')
    config, raw, _ = json_response(base + '/blobs/' + cfg, {'Authorization': headers['Authorization']})
    if digest(raw) != cfg or config.get('os') != 'linux' or config.get('architecture') != 'amd64':
        raise ValueError(f'Invalid image configuration: {ref}')
    layers = {}
    for layer in obj['layers']:
        d, n = layer['digest'], layer['size']
        if not DIGEST.fullmatch(d) or type(n) is not int or n < 0:
            raise ValueError('Invalid registry layer')
        layers[d] = n
    return dict(
        ref=ref, pinned='ghcr.io/' + repo + '@' + pinned, manifest=pinned, index=index, config=cfg, layers=layers
    )


def compose_images(directory, version, profile):
    import application as app

    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        root = app.extract_application(directory, version, Path(tmp))
        for template in root.rglob('*.env.example'):
            target = template.with_suffix('')
            if not target.exists():
                shutil.copyfile(template, target)
        if (root / '.env.example').is_file() and not (root / '.env').exists():
            shutil.copyfile(root / '.env.example', root / '.env')
        env = {k: v for k, v in os.environ.items() if not k.startswith('COMPOSE_')}
        env['MALCOLM_PROFILE'] = profile
        result = subprocess.run(
            [*app.compose(profile), 'config', '--images'],
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
        )
        if result.returncode:
            raise ValueError('Cannot read target release Compose configuration: ' + result.stderr[-2000:])
        refs = sorted(set(result.stdout.split()))
        if not refs or any(not REF.fullmatch(r) or REF.fullmatch(r)[2] != version for r in refs):
            raise ValueError('Target release contains missing or unexpected image references: ' + ', '.join(refs))
        return refs


def inspect(ref):
    r = subprocess.run(['docker', 'image', 'inspect', ref], capture_output=True, text=True)
    if r.returncode:
        return None
    return json.loads(r.stdout)[0]


def valid(info, item):
    if not info or info.get('Os') != 'linux' or info.get('Architecture') != 'amd64':
        return False
    image_id = info.get('Id')
    # Classic image stores expose the config digest as the image ID.
    if image_id == item['config']:
        return True
    # Containerd image stores may expose the platform manifest digest instead.
    # Require the exact repository reference AND descriptor, not an index digest.
    descriptor = info.get('Descriptor') or {}
    return bool(
        image_id == item['manifest']
        and descriptor.get('digest') == item['manifest']
        and descriptor.get('mediaType')
        in (
            'application/vnd.docker.distribution.manifest.v2+json',
            'application/vnd.oci.image.manifest.v1+json',
        )
        and item['pinned'] in (info.get('RepoDigests') or [])
    )


def runtime_locations():
    root = Path(subprocess.check_output(['docker', 'info', '--format', '{{.DockerRootDir}}'], text=True).strip())
    if not root.is_absolute() or not root.is_dir():
        raise ValueError('Docker runtime path unavailable')
    paths = [root]
    if Path('/var/lib/containerd').is_dir():
        paths.append(Path('/var/lib/containerd'))
    return paths


def require_space(paths, minimum):
    for path in paths:
        free = shutil.disk_usage(path).free
        if free < minimum:
            raise ValueError(f'Insufficient storage at {path}: {free/GIB:.1f} GiB free, {minimum/GIB:.1f} GiB required')


def verify_saved_archive(path, plan):
    expected = {item['ref']: item['config'] for item in plan}
    configs = {}
    manifest = None
    from compression import decoded

    with decoded(path) as raw_stream, tarfile.open(fileobj=raw_stream, mode='r|', bufsize=1024**2) as tar:
        for member in tar:
            name = member.name.removeprefix('./')
            if not member.isfile():
                continue
            if name == 'manifest.json':
                if manifest is not None or member.size > 16 * 1024**2:
                    raise ValueError('Invalid archive manifest')
                manifest = json.load(tar.extractfile(member))
            elif member.size <= 16 * 1024**2 and re.fullmatch(r'(?:blobs/sha256/)?[0-9a-f]{64}(?:\.json)?', name):
                raw = tar.extractfile(member).read()
                if digest(raw) in expected.values():
                    configs[name] = digest(raw)
    if not isinstance(manifest, list):
        raise ValueError('Docker save manifest missing')
    actual = {}
    for item in manifest:
        for ref in item.get('RepoTags') or []:
            if ref in actual:
                raise ValueError('Duplicate image in archive')
            actual[ref] = configs.get(item['Config'].removeprefix('./'))
    if actual != expected:
        raise ValueError('Docker save archive differs from pinned images')


def build(directory, version, profile, assets):
    import application as app
    import release_status as rs
    from storage_config import cache_root

    name = f'{profile}_{version}_images.tar.xz'
    archive = directory / name
    canonical = directory / (f'malcolm-{version}' + ('_hedgehog' if profile == 'hedgehog' else '') + '_images.tar.xz')
    record = directory / 'registry-build.json'
    # Local provenance is not an upstream signature. Reuse only a matching, verified archive.
    if record.is_file() and archive.is_file():
        saved = json.loads(record.read_text())
        entry = saved['archive']
        if (
            saved['version'] == version
            and saved['profile'] == profile
            and saved['zip_sha256'] == assets[f'malcolm-{version}-docker_install.zip']['sha256']
            and entry['size'] == archive.stat().st_size
            and entry['sha256'] == app.sha256(archive)
        ):
            if canonical.exists() and not canonical.samefile(archive):
                raise ValueError('Conflicting local archive')
            if not canonical.exists():
                os.link(archive, canonical)
            print('Reusing verified local GHCR archive', flush=True)
            return name, entry
    if archive.exists() or canonical.exists():
        raise ValueError('Existing archive lacks valid GHCR provenance; remove it through Storage')
    rs.update(directory, "RESOLVING")
    refs = compose_images(directory, version, profile)
    plan = []
    for i, ref in enumerate(refs, 1):
        print(f'Resolving GHCR image {i}/{len(refs)}: {ref}', flush=True)
        plan.append(resolve_image(ref, version))
        rs.update(directory, "RESOLVING", done=i, total=len(refs))
    layers = {d: n for item in plan for d, n in item['layers'].items()}
    total = sum(layers.values())
    missing = {
        d: n
        for item in plan
        if not valid(inspect(item['pinned']), item) and not valid(inspect(item['ref']), item)
        for d, n in item['layers'].items()
    }
    paths = runtime_locations()
    reserve = 20 * GIB
    # Compressed layers plus conservative unpack allowance. Not a hard upper bound.
    shared = any(q.stat().st_dev == directory.stat().st_dev for q in paths)
    require_space(paths, reserve + 5 * sum(missing.values()) + (10 * GIB + 2 * total if shared else 0))
    require_space([directory], 10 * GIB + 2 * total)
    for item in plan:
        prior = inspect(item["ref"])
        if prior and not valid(prior, item):
            raise ValueError("Local tag differs from GHCR digest; refusing overwrite: " + item["ref"])
    for i, item in enumerate(plan, 1):
        if directory.is_relative_to(cache_root()):
            cache_root()  # validate external mount again
        prior = inspect(item['ref'])
        if prior and not valid(prior, item):
            raise ValueError('Local tag differs from GHCR digest; refusing overwrite: ' + item['ref'])
        rs.update(directory, "DOWNLOADING", done=i - 1, total=len(plan))
        print(f'GHCR image {i}/{len(plan)}: {item["ref"]}', flush=True)
        if not valid(prior, item):
            require_space(paths, reserve + 5 * sum(item['layers'].values()) + (10 * GIB + 2 * total if shared else 0))
            subprocess.run(['docker', 'pull', '--platform', 'linux/amd64', item['pinned']], check=True)
            if not valid(inspect(item['pinned']), item):
                raise ValueError('Pulled image digest/platform mismatch')
            subprocess.run(['docker', 'tag', item['pinned'], item['ref']], check=True)
        require_space(paths, reserve)
        rs.update(directory, "DOWNLOADING", done=i, total=len(plan))
    tmp = None
    try:
        rs.update(directory, "COMPRESSING", done=len(plan), total=len(plan), archive_bytes=0)
        import compression

        cfg = compression.effective()
        rs.update(
            directory,
            "COMPRESSING",
            compression=cfg,
            input_bytes=0,
            input_rate=0,
            rate=0,
            compression_ratio=None,
            compression_cpu_percent=None,
        )
        print(
            f"Building and compressing GHCR archive: {cfg['profile']}, XZ level {cfg['level']}, up to {cfg['threads']} workers, {cfg['memory_mib']} MiB memory limit",
            flush=True,
        )
        with tempfile.NamedTemporaryFile(dir=directory, prefix='.ghcr-', suffix='.part', delete=False) as f:
            tmp = Path(f.name)
            compression.stream(
                ['docker', 'image', 'save', *refs],
                f,
                cfg,
                lambda metrics: rs.update(directory, "COMPRESSING", **metrics),
                lambda size: require_space([directory], (30 if shared else 10) * GIB + size),
            )
            f.flush()
            os.fsync(f.fileno())
        # Validate image archive layout using the same updater validator, which expects .tar.xz.
        checked = tmp.with_suffix('.tar.xz')
        tmp.rename(checked)
        tmp = checked
        rs.update(directory, "VERIFYING", archive_bytes=tmp.stat().st_size, rate=None)
        app.validate_image_archive(tmp)
        verify_saved_archive(tmp, plan)
        entry = dict(size=tmp.stat().st_size, sha256=app.sha256(tmp), source='ghcr-local')
        provenance = dict(
            version=version,
            profile=profile,
            zip_sha256=assets[f'malcolm-{version}-docker_install.zip']['sha256'],
            archive=entry,
            images=plan,
            compression=cfg,
        )
        tmp.replace(archive)
        app.write_state(record, provenance)
        os.link(archive, canonical)
        return name, entry
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)
