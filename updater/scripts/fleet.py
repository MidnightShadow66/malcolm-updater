"""Prepare and install a selected Malcolm application release on amd64."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
import tempfile
import urllib.request

import application as app
import release
import release_status as rs

HERE = Path(__file__).resolve().parent
ASSETS = {}
TARGET = ""
HOST = Path("/var/lib/malcolm-updater/host")
ROOT = Path("/home/malcolm/Malcolm")


def parts(profile):
    return sorted(
        (n for n in ASSETS if release.is_image(n, profile)),
        key=lambda n: int(n.rsplit(".", 1)[1]) if n.rsplit(".", 1)[1].isdigit() else 0,
    )


def meter(label, total, done=0):
    last = 0

    def show(value):
        nonlocal last
        now = time.monotonic()
        if value in (0, total) or now - last >= 3:
            print(f"{label}: {100*value/total:.1f}% ({value/1e6:.1f} / {total/1e6:.1f} MB)", flush=True)
            last = now

    show(done)
    return show


def verify_joined(stream, output, names, report=None, offset=0):
    whole = hashlib.sha256()
    for name in names:
        remaining = ASSETS[name]["size"]
        part = hashlib.sha256()
        while remaining:
            block = stream.read(min(remaining, 4 * 1024**2))
            if not block:
                raise ValueError(f"Incomplete release part: {name}")
            remaining -= len(block)
            offset += len(block)
            if report:
                report(offset)
            part.update(block)
            whole.update(block)
            if output:
                output.write(block)
        if part.hexdigest() != ASSETS[name]["sha256"]:
            raise ValueError(f"SHA-256 mismatch: {name}")
    if stream.read(1):
        raise ValueError("Unexpected trailing data after image archive")
    return whole.hexdigest()


def source(name, offline):
    if offline:
        return (offline / name).open("rb")
    return urllib.request.urlopen(ASSETS[name]["url"], timeout=120)


def prepare_application_files(directory, offline):
    for name in (n for n in ASSETS if n.endswith(".zip")):
        dest = directory / name
        if dest.exists() and app.sha256(dest) == ASSETS[name]["sha256"]:
            continue
        with source(name, offline) as src, tempfile.NamedTemporaryFile(dir=directory, delete=False) as out:
            tmp = Path(out.name)
            try:
                size = 0
                report = meter("Application file " + name, ASSETS[name]["size"])
                while block := src.read(1024**2):
                    out.write(block)
                    size += len(block)
                    report(size)
                out.flush()
                if app.sha256(tmp) != ASSETS[name]["sha256"]:
                    raise ValueError(f"SHA-256 mismatch: {name}")
                tmp.replace(dest)
            finally:
                tmp.unlink(missing_ok=True)


def prepare(directory, profile, offline):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    prepare_application_files(directory, offline)
    return prepare_images(directory, profile, offline)


def prepare_images(directory, profile, offline):
    if shutil.disk_usage(directory).free < 10 * 1024**3:
        raise ValueError("Insufficient release storage: at least 10 GiB reserve required")
    names = parts(profile)
    if not names:
        if offline:
            raise ValueError("Offline image archive missing; GHCR requires online mode")
        from registry_builder import build

        name, entry = build(directory, TARGET, profile, ASSETS)
        ASSETS[name] = entry
        canonical = f"malcolm-{TARGET}" + ("_hedgehog" if profile == "hedgehog" else "") + "_images.tar.xz"
        write_manifest(directory, canonical, entry["sha256"])
        return directory / name, entry["sha256"]
    original = release.original(names)
    joined = directory / original
    total = sum(ASSETS[n]["size"] for n in names)
    if joined.exists():
        with joined.open("rb") as f:
            digest = verify_joined(f, None, names, meter("Verifying cache", total))
    else:
        if shutil.disk_usage(directory).free < total + 10 * 1024**3:
            raise ValueError("Insufficient storage to stage the image archive")
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as out:
            tmp = Path(out.name)
            try:
                if offline and (offline / original).is_file():
                    with (offline / original).open("rb") as src:
                        digest = verify_joined(src, out, names, meter("Importing local archive", total))
                else:
                    done = 0
                    report = meter("Importing archive" if offline else "Downloading image archive", total)
                    for name in names:
                        with source(name, offline) as src:
                            verify_joined(src, out, [name], report, done)
                        done += ASSETS[name]["size"]
                    out.flush()
                    with tmp.open("rb") as verify:
                        digest = verify_joined(verify, None, names, meter("Verifying SHA-256", total))
                tmp.replace(joined)
            finally:
                tmp.unlink(missing_ok=True)
    canonical = directory / (f"malcolm-{TARGET}" + ("_hedgehog" if profile == "hedgehog" else "") + "_images.tar.xz")
    if canonical.exists() and not canonical.samefile(joined):
        raise ValueError(f"Conflicting archive: {canonical}")
    if not canonical.exists():
        os.link(joined, canonical)
    write_manifest(directory, canonical.name, digest)
    return joined, digest


def preflight_host_compose(directory, root, current, target, *, reuse_review=False, release_assets=None):
    """Read-only for the running application; extract both verified ZIPs into staging."""
    zips = [directory / f"malcolm-{v}-docker_install.zip" for v in (current, target)]
    if release_assets is None:
        app.verify_manifest(directory, zips)
    else:
        for path in zips:
            if app.sha256(path) != release_assets[path.name]["sha256"]:
                raise ValueError(f"Application ZIP SHA-256 mismatch: {path.name}")
    with tempfile.TemporaryDirectory(prefix="compose-preflight-", dir=directory) as tmp:
        work = Path(tmp)
        new_root = app.extract_application(directory, target, work)
        baseline = app.extract_application(directory, current, work)
        base = work / "baseline"
        base.mkdir()
        for item in baseline.glob("*compose*.y*ml"):
            shutil.copyfile(item, base / item.name)
        app.report_override_files(root)
        app.check_compose_upgrade(root, new_root, target)
        try:
            app.validate_staged_compose(root, new_root, "malcolm")
        except subprocess.TimeoutExpired:
            raise app.Abort(
                "Docker Compose validation timed out. Check Docker and prepare the release again."
            ) from None
        if reuse_review:
            if not (directory / 'migration-review.json').is_file():
                raise ValueError('A reviewed configuration plan is required; prepare this release first')
            app.prepared_configuration_review(root, new_root, directory, current, target, 'malcolm')
        else:
            app.prepare_configuration_review(root, new_root, directory, current, target, 'malcolm')
    print("Pre-installation Compose merge check passed.", flush=True)


def write_manifest(directory, archive, digest):
    lines = [f"{digest}  {archive}\n"]
    lines.extend(f"{v['sha256']}  {n}\n" for n, v in ASSETS.items() if n.endswith(".zip"))
    with tempfile.NamedTemporaryFile(dir=directory, mode="w", delete=False) as out:
        out.writelines(lines)
    Path(out.name).replace(directory / "SHA256SUMS")


def local(directory, root, profile):
    subprocess.run(
        [
            sys.executable,
            HERE / "application.py",
            "--target",
            "local",
            "--mode",
            "offline",
            "--profile",
            profile,
            "--malcolm-dir",
            root,
            "--version",
            TARGET,
            "--integrity",
            "full",
            "--packages-dir",
            directory,
        ]
        + (["--approved"] if os.environ.get("MALCOLM_UPDATER_APPROVED") == "1" else []),
        check=True,
        umask=0o022,
    )


def support_files():
    """Ship the complete reviewed Python support set; never omit new imports."""
    files = sorted(HERE.glob('*.py'))
    if not files or any(path.is_symlink() or not path.is_file() for path in files):
        raise ValueError('Unsafe or missing remote support scripts')
    return files


def dispatch(args, directory, plan):
    # Host-owned receipt and decision bind the installation to an already staged release.
    for sensor in args.sensors:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,99}", sensor):
            raise ValueError("Invalid Hedgehog name")
        cert = HOST / "sensors" / (sensor + ".pem")
        der = subprocess.check_output(["openssl", "x509", "-in", cert, "-outform", "DER"])
        fp = hashlib.sha256(der).hexdigest()
        grant = json.loads((HOST / "catalog/approvals" / (fp + ".json")).read_text())
        mid = grant["manifest"]
        if not re.fullmatch("[0-9a-f]{64}", mid):
            raise ValueError("Invalid manifest")
        record = json.loads((HOST / "receipts" / f"{fp}-{mid}.json").read_text())
        decision = json.loads((HOST / "catalog/installation-decisions" / f"{fp}-{mid}.json").read_text())
        if any(
            record.get(k) != v or decision.get(k) != v
            for k, v in (("sensor", sensor), ("manifest", mid), ("fingerprint", fp))
        ):
            raise ValueError("Receipt or installation approval belongs to a different target")
        envelope = json.loads((HOST / "catalog/releases" / mid / "envelope.json").read_text())
        raw = bytes.fromhex(envelope["manifest_hex"])
        manifest = json.loads(raw)
        expected = release.distribution_name(release.original(parts("hedgehog")))
        digest = manifest["sha256"]
        if (
            hashlib.sha256(raw).hexdigest() != mid
            or manifest["version"] != TARGET
            or manifest["filename"] != expected
            or manifest["product"] != "hedgehog"
            or digest != decision["sha256"]
            or digest != record["sha256"]
        ):
            raise ValueError("Target release differs from verified staging")
        for name, v in ASSETS.items():
            if name.endswith(".zip") and app.sha256(directory / name) != v["sha256"]:
                raise ValueError("Application ZIP does not match")
        from web_questions import web_mode, ask

        endpoint = (
            ask('endpoint', 'SSH endpoint', f'Enter the trusted SSH address for {sensor}.', default=sensor)
            if web_mode()
            else input(f"SSH address for {sensor} [{sensor}]: ").strip() or sensor
        )
        settings = dict(
            host=endpoint, user="sensor", port=22, root="/home/sensor/Malcolm", packages="/home/sensor/Downloads"
        )
        with app.SSHSession(settings, argparse.Namespace(ssh_auth="ask", ssh_key=None)) as session:
            if session.command("hostname", capture=True).stdout.strip() != sensor:
                raise ValueError("SSH hostname does not match the approved Hedgehog")
            pem = session.command("cat /var/lib/malcolm-updater/client/tls/sensor.pem", capture=True).stdout
            peer = subprocess.check_output(["openssl", "x509", "-outform", "DER"], input=pem.encode())
            if hashlib.sha256(peer).hexdigest() != fp:
                raise ValueError("Certificate on SSH target does not match")
            wd = session.command(
                "umask 077 && mktemp -d /home/sensor/.malcolm-install-XXXXXXXX", capture=True
            ).stdout.strip()
            if not re.fullmatch(r"/home/sensor/\.malcolm-install-[A-Za-z0-9]+", wd):
                raise ValueError("Invalid working directory")
            images = session.command(
                "cd /home/sensor/Malcolm && docker compose --profile hedgehog -f docker-compose.yml"
                " ps --status running --format '{{.Image}}'",
                capture=True,
            ).stdout
            current = app.from_images(images)
            if app.version_key(current) >= app.version_key(TARGET):
                raise ValueError("The Hedgehog already runs this version or a newer release")
            offline_dir = plan.get("offline")
            _, base = release.metadata(current, Path(offline_dir) if offline_dir else None)
            base_assets = release.zip_asset(current, base)
            base_file = next(iter(base_assets))
            with tempfile.TemporaryDirectory(dir=directory) as session_dir:
                scratch = Path(session_dir)
                meta = {**ASSETS, **base_assets}
                src = (
                    (Path(offline_dir) / base_file).open("rb")
                    if offline_dir
                    else urllib.request.urlopen(meta[base_file]["url"], timeout=120)
                )
                with src, (scratch / base_file).open("wb") as out:
                    shutil.copyfileobj(src, out)
                if app.sha256(scratch / base_file) != meta[base_file]["sha256"]:
                    raise ValueError("Hedgehog baseline does not match")
                (scratch / "release-plan.json").write_text(json.dumps({"version": TARGET, "assets": meta}))
                session.copy(
                    [
                        *support_files(),
                        scratch / "release-plan.json",
                        scratch / base_file,
                        directory / f"malcolm-{TARGET}-docker_install.zip",
                    ],
                    wd,
                )
            # Keep the large verified archive on the sensor. The sensor operator grants local read access.
            staged = Path("/var/lib/malcolm-updater/client/state") / mid / expected
            dest = wd + f"/malcolm-{TARGET}_hedgehog_images.tar.xz"
            session.command(
                "umask 077 && sudo "
                + ("-n " if web_mode() else "")
                + "-u '#10001' cat "
                + shlex.quote(str(staged))
                + " > "
                + shlex.quote(dest),
                tty=not web_mode(),
            )
            remote = ["python3", wd + "/fleet.py", "apply-staged", "--cache", wd]
            if os.environ.get("MALCOLM_UPDATER_APPROVED") == "1":
                remote = [
                    "env",
                    "MALCOLM_UPDATER_APPROVED=1",
                    "MALCOLM_UPDATER_WEB=" + ("1" if web_mode() else "0"),
                    *remote,
                ]
            session.command(shlex.join(remote), tty=not web_mode())


def install_prepared_host(directory, root, target):
    """Consume the reviewed cache; installation never resolves or replans it."""
    global ASSETS
    from config_migration import read_bytes

    if directory.is_symlink() or directory.parent.is_symlink() or not directory.is_dir():
        raise ValueError('Prepared release directory not found')
    if not rs.is_ready(directory, target, 'malcolm'):
        raise ValueError('Release or configuration plan changed; prepare and review this release again')
    plan = json.loads(read_bytes(directory / 'release-plan.json'))
    if not isinstance(plan, dict) or plan.get('version') != target or not isinstance(plan.get('assets'), dict):
        raise ValueError('Cached release plan does not match the selected release')
    ASSETS = plan['assets']
    current = app.detect_current_version(root)[0]
    if app.version_key(target) <= app.version_key(current):
        raise ValueError(f'No newer release: running {current}, selected {target}')
    try:
        preflight_host_compose(directory, root, current, target, reuse_review=True)
    except (app.Abort, OSError, ValueError) as exc:
        rs.update(directory, 'BLOCKED', error='Configuration preflight: ' + str(exc), verified=False)
        raise
    rs.update(directory, 'INSTALLING', verified=False, error='')
    try:
        local(directory, root, 'malcolm')
    except BaseException as exc:
        report = directory / 'installation-report.json'
        phase = json.loads(read_bytes(report)).get('phase') if report.exists() else None
        rs.update(
            directory,
            phase if phase in ('START FAILED', 'STARTUP TIMEOUT') else 'FAILED',
            error=str(exc),
            verified=False,
        )
        raise
    rs.update(directory, 'INSTALLED', verified=True, error='')


def main():
    global TARGET, ASSETS
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["host", "prepare-host", "prepare-sensors", "install-sensors", "apply-staged"])
    p.add_argument("--release", default="latest")
    p.add_argument("--offline", type=Path, help="Directory containing official release files")
    p.add_argument("--cache", type=Path, default=Path.home() / ".local/share/malcolm-updater/releases")
    p.add_argument("sensors", nargs="*")
    a = p.parse_intermixed_args()
    if os.uname().machine != "x86_64":
        p.error("This release profile requires Linux amd64")
    if os.geteuid() == 0:
        p.error("Run as the Malcolm or sensor user with Docker access")
    os.umask(0o077)
    if a.action == "apply-staged":
        root = Path("/home/sensor/Malcolm")
        if app.detect_profile(root) != "hedgehog":
            raise ValueError("Not a Hedgehog profile")
        plan = json.loads((a.cache / "release-plan.json").read_text())
        TARGET = release.version(plan["version"])
        ASSETS = plan["assets"]
        archive = a.cache / f"malcolm-{TARGET}_hedgehog_images.tar.xz"
        with archive.open("rb") as src:
            digest = verify_joined(src, None, parts("hedgehog"))
        for n, v in ASSETS.items():
            if n.endswith(".zip") and app.sha256(a.cache / n) != v["sha256"]:
                raise ValueError("Application ZIP does not match")
        write_manifest(a.cache, archive.name, digest)
        local(a.cache, root, "hedgehog")
        return
    if app.detect_profile(ROOT) != "malcolm":
        raise ValueError("This action requires the Malcolm profile")
    from storage_config import cache_root

    if a.cache == Path.home() / ".local/share/malcolm-updater/releases":
        a.cache = cache_root()
    if a.action == 'host':
        if a.release == 'latest':
            raise ValueError('Select an explicitly prepared release before installation')
        TARGET = release.version(a.release)
        install_prepared_host(a.cache / TARGET / 'malcolm', ROOT, TARGET)
        return
    profile = "malcolm" if a.action == "prepare-host" else "hedgehog"
    if a.action == "install-sensors":
        TARGET = release.version(a.release)
        directory = a.cache / TARGET / profile
        plan = json.loads((directory / "release-plan.json").read_text())
        ASSETS = plan["assets"]
    else:
        current = app.detect_current_version(ROOT)[0] if a.action in ("host", "prepare-host") else None
        TARGET, ASSETS = release.resolve(a.release, profile, a.offline, current, allow_registry=True)
        if current and app.version_key(TARGET) <= app.version_key(current):
            raise ValueError(f"No newer release: running {current}, selected {TARGET}")
        directory = a.cache / TARGET / profile
    if a.action == "install-sensors":
        if not a.sensors:
            p.error("Specify at least one enrolled sensor name")
        dispatch(a, directory, plan)
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    rs.update(directory, 'DOWNLOADING', reset=True, verified=False)
    if profile == "malcolm":
        try:
            prepare_application_files(directory, a.offline)
        except (app.Abort, OSError, ValueError) as exc:
            rs.update(directory, 'FAILED', error="Application files: " + str(exc), verified=False)
            raise
        rs.update(directory, 'VERIFYING')
        try:
            preflight_host_compose(directory, ROOT, current, TARGET, release_assets=ASSETS)
        except (app.Abort, OSError, ValueError) as exc:
            message = "Configuration and Compose preflight: " + str(exc)
            rs.update(directory, 'BLOCKED', error=message, verified=False)
            raise app.Abort(message) from None
        rs.update(directory, 'DOWNLOADING')
    try:
        downloader = prepare_images if profile == "malcolm" else prepare
        archive, digest = downloader(directory, profile, a.offline)
        rs.update(directory, 'VERIFYING')
        canonical = rs.files(directory, TARGET, profile)[0]
        app.verify_manifest(directory, [canonical, directory / f"malcolm-{TARGET}-docker_install.zip"])
        if not ASSETS.get(archive.name, {}).get('source') == 'ghcr-local':
            app.validate_image_archive(canonical)
    except BaseException as exc:
        rs.update(
            directory,
            'BLOCKED' if 'ruimte' in str(exc).lower() or 'storage' in str(exc).lower() else 'FAILED',
            error=str(exc),
            verified=False,
        )
        raise
    try:
        if a.cache == cache_root() and not directory.is_dir():
            raise ValueError("Release storage no longer available")
        app.write_state(
            directory / "release-plan.json",
            dict(version=TARGET, assets=ASSETS, offline=str(a.offline.resolve()) if a.offline else None),
        )
        if profile == "malcolm":
            try:
                preflight_host_compose(directory, ROOT, current, TARGET, reuse_review=True)
            except (app.Abort, OSError, ValueError) as exc:
                rs.update(directory, 'BLOCKED', error="Configuration review recheck: " + str(exc), verified=False)
                raise
        rs.ready(directory, TARGET, profile)
    except BaseException as exc:
        if rs.read(directory).get('state') != 'BLOCKED':
            rs.update(directory, 'FAILED', error=str(exc), verified=False)
        raise
    print("Release archive verified:", archive, TARGET, digest, sep="\n")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        sys.exit(f"Stopped: A required command failed (exit {e.returncode}). See the preceding output.")
    except (OSError, ValueError, KeyError, app.Abort) as e:
        sys.exit(f"Stopped: {e}")
