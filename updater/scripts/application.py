#!/usr/bin/env python3
"""Local interactive Malcolm application migration and operator SSH session helpers."""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import difflib
import getpass
import ipaddress
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

IMAGE_PART_RE = re.compile(r"malcolm-(\d{2}\.\d{2}(?:\.\d+)?)_images\.tar\.xz\.(\d+)$")
IMAGE_ARCHIVE_RE = re.compile(r"malcolm-(\d{2}\.\d{2}(?:\.\d+)?)(_hedgehog)?_images" r"\.tar(?:\.(gz|bz2|xz|zst))?$")
INSTALL_RE = re.compile(r"malcolm-(\d{2}\.\d{2}(?:\.\d+)?)-docker_install\.zip$")
SENSITIVE_RE = re.compile(r"(?i)(pass|secret|token|credential|private|api[_-]?key|cookie|salt)")


class Abort(RuntimeError):
    pass


def heading(text: str) -> None:
    print(f"\n\n=== {text} ===\n")


def confirm(question: str, default: bool = False) -> bool:
    from web_questions import web_mode

    if web_mode():
        raise Abort(
            "Unexpected interactive confirmation; web installation stopped safely. Review the report in the local CLI."
        )
    suffix = "[Y/n]" if default else "[y/N]"
    while True:
        answer = input(f"\n{question}\n{suffix} ").strip().lower()
        if not answer:
            return default
        if answer in {"y", "yes"}:
            return True
        if answer in {"n", "no"}:
            return False
        print("Answer yes or no.")


def choose(question: str, values: list[str], default: int = 0) -> str:
    if not values:
        raise Abort("No choices available.")
    print(question)
    for i, value in enumerate(values, 1):
        marker = " (default)" if i - 1 == default else ""
        print(f"  {i}. {value}{marker}")
    while True:
        raw = input(f"Choice [{default + 1}]: ").strip()
        if not raw:
            return values[default]
        if raw.isdigit() and 1 <= int(raw) <= len(values):
            return values[int(raw) - 1]
        print("Invalid selection.")


def run(
    cmd: list[str], *, cwd: Path | None = None, check: bool = True, capture: bool = False
) -> subprocess.CompletedProcess[str]:
    shown = " ".join(cmd)
    print(f"\n$ {shown}")
    return subprocess.run(
        cmd,
        cwd=cwd,
        check=check,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
    )


def compose(profile: str) -> list[str]:
    """Compose as Malcolm's own scripts call it, from the Malcolm root: they always pass -f docker-compose.yml,
    so an override file such as docker-compose.override.yml is never read. The updater must see the same."""
    return ["docker", "compose", "--profile", profile, "-f", "docker-compose.yml"]


# The files Compose merges by default when no -f is given.
OVERRIDE_FILES = (
    "compose.override.yml",
    "compose.override.yaml",
    "docker-compose.override.yml",
    "docker-compose.override.yaml",
)


def report_override_files(root: Path) -> None:
    """Name override files in the Malcolm root: Malcolm ignores them, so settings in them have no effect."""
    for name in OVERRIDE_FILES:
        if (root / name).is_file():
            print(
                f"Note: {name} is not read: Malcolm's scripts pass -f docker-compose.yml. "
                "Settings in it, such as a pinned image, have no effect.",
                flush=True,
            )


def output(cmd: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run(cmd, cwd=cwd, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
    return result.stdout.strip()


def version_key(value: str) -> tuple[int, ...]:
    return tuple(int(x) for x in value.split("."))


def from_images(images):
    versions = {
        m[1]
        for line in images.splitlines()
        if (m := re.fullmatch(r"(?:ghcr.io/)?(?:idaholab|cisagov)/malcolm/[^:]+:(\d{2}\.\d{2}\.\d+)", line.strip()))
    }
    if len(versions) != 1:
        raise Abort("Cannot determine a single running Malcolm version; check the Compose services.")
    return versions.pop()


def detect_current_version(root: Path):
    profile = detect_profile(root)
    return (
        from_images(output([*compose(profile), "ps", "--status", "running", "--format", "{{.Image}}"], root)),
        "running Compose containers",
    )


def configured_version(root: Path) -> str:
    """The release the Compose file is set up for, also when no container runs (a freshly configured
    Hedgehog joins before its stack is started for the first time)."""
    return from_images(output([*compose(detect_profile(root)), "config", "--images"], root))


def detect_profile(root: Path) -> str:
    profile_file = root / "config/process.env"
    values = re.findall(r"^MALCOLM_PROFILE=(.*)$", profile_file.read_text(), re.M)
    if values not in (["malcolm"], ["hedgehog"]):
        raise Abort(f"Invalid MALCOLM_PROFILE in {profile_file}")
    return values[0]


def ensure_compose_v2() -> None:
    result = subprocess.run(
        ["docker", "compose", "version"], text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    if result.returncode:
        raise Abort(
            "Docker Compose v2 is missing. On Ubuntu 24.04 install "
            "'docker-compose-v2' and check with 'docker compose version'."
        )
    access = subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if access.returncode:
        raise Abort(
            "Cannot access the Docker daemon. Run the wizard as a user with "
            "Docker access or use a controlled sudo configuration. Error: " + access.stderr.strip()
        )


def scan_offline(package_root: Path, profile: str = "malcolm") -> dict[str, Path]:
    versions: dict[str, set[Path]] = {}
    for path in package_root.rglob("*"):
        if not path.is_file():
            continue
        match = (
            INSTALL_RE.fullmatch(path.name)
            or IMAGE_ARCHIVE_RE.fullmatch(path.name)
            or IMAGE_PART_RE.fullmatch(path.name)
        )
        if match:
            versions.setdefault(match.group(1), set()).add(path.parent)
    usable = {}
    for version, directories in versions.items():
        for directory in sorted(directories):
            install = directory / f"malcolm-{version}-docker_install.zip"
            archive_prefix = (
                f"malcolm-{version}_hedgehog_images.tar" if profile == "hedgehog" else f"malcolm-{version}_images.tar"
            )
            archives = list(directory.glob(f"{archive_prefix}*"))
            archives = [p for p in archives if IMAGE_ARCHIVE_RE.fullmatch(p.name)]
            parts = list(directory.glob(f"malcolm-{version}_images.tar.xz.[0-9]*")) if profile == "malcolm" else []
            if install.is_file() and (archives or parts):
                if version in usable:
                    raise Abort(
                        f"Multiple bundle directories for {version}; specify the exact directory with --packages-dir."
                    )
                usable[version] = directory
    return usable


def acquire_offline(
    package_root: Path, current: str, profile: str = "malcolm", version: str | None = None
) -> tuple[str, Path]:
    found = scan_offline(package_root, profile)
    if not found:
        raise Abort(f"No complete Malcolm release bundle found under {package_root}.")
    versions = sorted(found, key=version_key, reverse=True)
    selected = version or choose("Gevonden offline releasebundels:", versions)
    if selected not in found:
        raise Abort(f"Selected release is missing: {selected}")
    if current != "unknown" and version_key(selected) <= version_key(current):
        if not confirm(f"Target version {selected} is not newer than {current}. Continue anyway?", False):
            raise Abort("Release selection cancelled.")
    return selected, found[selected]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_manifest(directory: Path, required: list[Path] | None = None) -> None:
    candidates = [
        directory / "SHA256SUMS",
        directory / "SHA256SUMS.wizard",
        directory / "SHA256SUMS-final.txt",
        directory / "SHA256SUMS-transfer.txt",
    ]
    manifest = next((p for p in candidates if p.is_file()), None)
    if not manifest:
        raise Abort("Source manifest missing. Generating a checksum afterwards does not prove correct transfer.")
    entries = {}
    for line in manifest.read_text().splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *]([^/\\]+)", line)
        if not match or match[2] in entries:
            raise Abort("Invalid or duplicate checksum record in manifest.")
        entries[match[2]] = match[1].lower()
    if required is not None:
        for path in required:
            if path.name not in entries or not path.is_file() or sha256(path) != entries[path.name]:
                raise Abort(f"Source checksum missing or mismatched: {path.name}")
        print(f"Source checksums valid for {len(required)} used files.")
        return
    failures = []
    checked = 0
    for line in manifest.read_text(errors="replace").splitlines():
        match = re.match(r"^([0-9a-fA-F]{64})\s+[ *]?(.+)$", line.strip())
        if not match:
            continue
        path = directory / Path(match.group(2)).name
        if not path.is_file() or sha256(path).lower() != match.group(1).lower():
            failures.append(path.name)
        checked += 1
    if not checked:
        raise Abort(f"Checksum manifest {manifest} contains no usable SHA-256 records.")
    if failures:
        raise Abort("Checksum verification failed: " + ", ".join(failures))
    print(f"Checksum verification passed for {checked} files using {manifest.name}.")


def select_integrity_mode(requested: str) -> str:
    if requested != "ask":
        selected = requested
    else:
        answer = choose(
            "Select integrity verification level:",
            [
                "full — SHA-256, compression stream, tar structure and Docker layout",
                "checksum — SHA-256 verification using the manifest only",
                "skip — no SHA-256 or full archive verification",
            ],
        )
        selected = {"full": "full", "checksum": "checksum", "skip": "skip"}[answer.split(" — ", 1)[0]]
    if selected == "skip":
        print("WARNING: corrupted or tampered update files will not be detected.")
        if not confirm("Explicitly skip all integrity verification?", False):
            raise Abort("Skipping integrity verification was not confirmed.")
    return selected


def record_integrity_decision(directory: Path, mode: str) -> None:
    labels = {"full": "full", "checksum": "checksum-only", "skip": "skipped"}
    audit = directory / "integrity-control.log"
    with audit.open("a", encoding="utf-8") as output:
        output.write(f"{dt.datetime.now().astimezone().isoformat()} " f"user={getpass.getuser()} mode={labels[mode]}\n")
    print(f"Integrity decision recorded in {audit.name}: {labels[mode]}.")


def resolve_image_archive(directory: Path, version: str, profile: str) -> Path:
    prefix = f"malcolm-{version}_hedgehog_images.tar" if profile == "hedgehog" else f"malcolm-{version}_images.tar"
    archives = sorted(
        (p for p in directory.glob(f"{prefix}*") if p.is_file() and IMAGE_ARCHIVE_RE.fullmatch(p.name)),
        key=lambda p: p.name,
    )
    if len(archives) > 1:
        raise Abort("Multiple complete image archives found: " + ", ".join(p.name for p in archives))
    if archives:
        return archives[0]
    if profile == "hedgehog":
        raise Abort(f"No Hedgehog image archive found for {version}.")
    full = directory / f"malcolm-{version}_images.tar.xz"
    parts = sorted(directory.glob(f"malcolm-{version}_images.tar.xz.[0-9]*"), key=lambda p: int(p.suffix[1:]))
    if not parts:
        raise Abort("No Docker image archive parts found.")
    expected = list(range(int(parts[0].suffix[1:]), int(parts[-1].suffix[1:]) + 1))
    actual = [int(p.suffix[1:]) for p in parts]
    if actual != expected:
        raise Abort(f"Image archive parts are not contiguous: {actual}")
    print(f"Joining {len(parts)} image archive parts into {full.name}.")
    with full.open("wb") as target:
        for part in parts:
            with part.open("rb") as source:
                shutil.copyfileobj(source, target, length=4 * 1024 * 1024)
    sha_file = directory / f"malcolm-{version}_images.tar.xz.sha"
    if sha_file.is_file():
        match = re.search(r"[0-9a-fA-F]{64}", sha_file.read_text(errors="replace"))
        if not match:
            full.unlink(missing_ok=True)
            raise Abort("Official image checksum file contains no valid SHA-256 checksum.")
        if sha256(full).lower() != match.group(0).lower():
            full.unlink(missing_ok=True)
            raise Abort("Official checksum of the combined image archive does not match.")
        print("Official image archive checksum is valid.")
    else:
        print("WARNING: official .sha for the combined image archive is missing.")
        if not confirm("Continue without the official image checksum?", False):
            raise Abort("Checksum confirmation declined.")
    return full


def validate_archive_layout(listing: str) -> None:
    names = {line.strip().removeprefix("./").rstrip("/") for line in listing.splitlines() if line.strip()}
    docker_layout = "manifest.json" in names
    oci_layout = "oci-layout" in names and "index.json" in names
    if not docker_layout and not oci_layout:
        raise Abort(
            "Image archive lacks required Docker metadata: expected manifest.json " "or both oci-layout and index.json."
        )
    detected = "Docker archive" if docker_layout else "OCI archive"
    print(f"Docker archive layout valid: {detected}.")


def validate_image_archive(archive: Path) -> None:
    """Read the complete compression stream and tar before stopping Malcolm."""
    name = archive.name
    if name.endswith(".tar.gz"):
        decompressor = ["gzip", "-dc", str(archive)]
        integrity = ["gzip", "-t", str(archive)]
    elif name.endswith(".tar.bz2"):
        decompressor = ["bzip2", "-dc", str(archive)]
        integrity = ["bzip2", "-t", str(archive)]
    elif name.endswith(".tar.xz"):
        from compression import decode_args, clean_env

        decompressor = decode_args(archive)
        integrity = decode_args(archive, test=True)
    elif name.endswith(".tar.zst"):
        decompressor = ["zstd", "-dc", str(archive)]
        integrity = ["zstd", "-t", str(archive)]
    elif name.endswith(".tar"):
        result = run(["tar", "-tf", str(archive)], capture=True, check=False)
        if result.returncode:
            raise Abort("Uncompressed Docker tar archive is corrupted.")
        validate_archive_layout(result.stdout)
        print("Full tar validation passed.")
        return
    else:
        raise Abort(f"Unsupported image archive format: {archive.name}")
    if not shutil.which(integrity[0]):
        raise Abort(f"Validation utility missing: {integrity[0]}")
    decode_env = clean_env() if name.endswith(".tar.xz") else None
    check = subprocess.run(integrity, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=decode_env)
    if check.returncode:
        raise Abort(f"Compression integrity verification failed: {check.stderr.strip()}")
    print("Compression integrity verification passed.")
    decompressed = subprocess.Popen(decompressor, stdout=subprocess.PIPE, env=decode_env)
    assert decompressed.stdout is not None
    tar_check = subprocess.Popen(
        ["tar", "--ignore-zeros", "-tf", "-"],
        stdin=decompressed.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    decompressed.stdout.close()
    tar_listing, tar_error = tar_check.communicate()
    decompressed_rc = decompressed.wait()
    if decompressed_rc or tar_check.returncode:
        raise Abort(
            f"Full Docker tar validation failed "
            f"(decompressor={decompressed_rc}, tar={tar_check.returncode}): {tar_error.strip()}"
        )
    validate_archive_layout(tar_listing)
    print("Full Docker tar validation passed.")


def extract_application(directory: Path, version: str, work: Path) -> Path:
    archive = directory / f"malcolm-{version}-docker_install.zip"
    if not archive.is_file():
        raise Abort(f"Missing file: {archive}")
    extract = work / f"application-{version}"
    if extract.exists():
        shutil.rmtree(extract)
    extract.mkdir(parents=True)
    with zipfile.ZipFile(archive) as zipped:
        members = [x for x in zipped.namelist() if x.endswith(".tar.gz")]
        if len(members) != 1:
            raise Abort(f"Expected exactly one .tar.gz in {archive.name}, found: {len(members)}")
        zipped.extract(members[0], extract)
    tar_path = extract / members[0]
    with tarfile.open(tar_path, "r:gz") as tar:
        base = extract.resolve()
        for member in tar.getmembers():
            if not (base / member.name).resolve().is_relative_to(base):
                raise Abort("Unsafe path found in application archive.")
        tar.extractall(extract, filter="data")
    candidates = [p for p in extract.iterdir() if p.is_dir() and (p / "scripts").is_dir()]
    if len(candidates) != 1:
        raise Abort("Cannot uniquely identify the new Malcolm application directory.")
    return candidates[0]


def env_inventory(root: Path, examples: bool = False) -> dict[str, tuple[str, str]]:
    result = {}
    config = root / "config"
    if not config.is_dir():
        return result
    paths = sorted(config.rglob("*.env.example")) if examples else []
    paths += sorted(config.rglob("*.env"))
    for path in paths:
        relative = str(path.relative_to(root)).removesuffix(".example")
        for line in path.read_text(errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].lstrip()
            match = re.match(r"([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(.*)$", line)
            if match:
                result[match.group(1)] = (relative, match.group(2).strip())
    return result


def safe_default(key: str, value: str) -> str:
    if SENSITIVE_RE.search(key):
        return "<sensitive value masked>"
    if not value:
        return "<empty>"
    if len(value) > 100:
        value = value[:97] + "..."
    return value


def show_env_diff(old_root: Path, new_root: Path, report: Path) -> None:
    old = env_inventory(old_root)
    new = env_inventory(new_root, examples=True)
    updater_files = {"config/updater-host.env", "config/updater-client.env"}
    updater_settings = sorted((k, v[0]) for k, v in old.items() if v[0] in updater_files)
    old = {k: v for k, v in old.items() if v[0] not in updater_files}
    new = {k: v for k, v in new.items() if v[0] not in updater_files}
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    moved = sorted(k for k in set(old) & set(new) if old[k][0] != new[k][0])
    lines = [
        f"Malcolm configuration variable comparison — {dt.datetime.now().isoformat()}\n",
        f"Old: {old_root}\nNew: {new_root}\n",
        f"Added ({len(added)}):",
    ]
    lines += [f"  + {k} [{new[k][0]}] default={safe_default(k, new[k][1])}" for k in added]
    lines += [f"\nRemoved ({len(removed)}):"]
    lines += [f"  - {k} [{old[k][0]}]" for k in removed]
    lines += [f"\nMoved ({len(moved)}):"]
    lines += [f"  > {k}: {old[k][0]} -> {new[k][0]}" for k in moved]
    lines.append(f"\nUpdater-owned variables (excluded from upstream comparison; {len(updater_settings)}):")
    lines += [f"  = {k} [{name}]" for k, name in updater_settings]
    lines.append("\nExisting variable values are deliberately omitted.")
    text = "\n".join(lines) + "\n"
    report.write_text(text)
    print(text)
    print(f"Report saved as {report}")


def required_commands() -> None:
    missing = [x for x in ("docker", "rsync") if not shutil.which(x)]
    if missing:
        raise Abort("Missing commands: " + ", ".join(missing))


def compare_env_backup(root: Path, backup: Path, report: Path) -> bool:
    """Compare exact config/*.env bytes against the actual backup; never log values."""
    before = {}
    with tarfile.open(backup, "r:gz") as archive:
        for member in archive.getmembers():
            if member.name.startswith("config/") and member.name.endswith(".env"):
                if not member.isfile():
                    raise Abort("ENV backup contains a link or special file; manual review required.")
                handle = archive.extractfile(member)
                if handle is None:
                    raise Abort("Cannot read ENV file from backup.")
                before[member.name] = handle.read()
    after = {}
    for path in sorted((root / "config").rglob("*.env")):
        if path.is_symlink() or not path.is_file():
            raise Abort("ENV configuration contains a link or special file; manual review required.")
        after[str(path.relative_to(root))] = path.read_bytes()

    def assignments(data):
        # Preserve duplicate assignments. Raw-byte comparison remains authoritative
        # for multiline syntax, comments, quoting and variable interpolation.
        values = {}
        for line in data.decode("utf-8", errors="replace").splitlines():
            match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*=(.*)$", line)
            if match:
                values.setdefault(match[1], []).append(match[2])
        return values

    changed = False
    lines = [
        "ENV comparison before/after upgrade",
        f"Backup: {backup}",
        f"Audit: {dt.datetime.now().astimezone().isoformat()}",
        "Scope: config/**/*.env; values are omitted.",
    ]
    if not before or not after:
        changed = True
        lines.append("INCOMPLETE: ENV files missing before or after; preservation cannot be guaranteed.")
    for name in sorted(set(before) | set(after)):
        label = json.dumps(name, ensure_ascii=True)
        if name not in before:
            lines.append(f"NEW FILE: {label}")
        elif name not in after:
            changed = True
            lines.append(f"REMOVED FILE: {label}")
        elif before[name] == after[name]:
            lines.append(f"IDENTICAL: {label}")
        else:
            lines.append(f"MODIFIED FILE: {label}")
            old, new = assignments(before[name]), assignments(after[name])

            # Only standalone, unquoted new assignments outside any existing
            # multiline syntax can be automatically classified as safe additions.
            def simple(data):
                for line in data.decode("utf-8", errors="replace").splitlines():
                    if not line.strip() or line.lstrip().startswith("#"):
                        continue
                    if not re.match(r"^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_.-]*\s*=", line):
                        return False
                    if any(c in line for c in ("'", '"', "\\")):
                        return False
                return True

            additions_only = simple(before[name]) and simple(after[name])
            matcher = difflib.SequenceMatcher(
                None, before[name].splitlines(keepends=True), after[name].splitlines(keepends=True), autojunk=False
            )
            additions_only = additions_only and all(tag in ("equal", "insert") for tag, *_ in matcher.get_opcodes())
            additions_only = additions_only and all(new.get(key) == value for key, value in old.items())
            changed = changed or not additions_only
            for key in sorted(set(old) | set(new)):
                if key not in old:
                    lines.append(f"  NEW VARIABLE: {key}")
                elif key not in new:
                    lines.append(f"  REMOVED VARIABLE: {key}")
                elif old[key] != new[key]:
                    lines.append(f"  MODIFIED ASSIGNMENT: {key}")
            lines.append(
                "  Additions only; existing assignments preserved."
                if additions_only
                else "  Review the full contents locally; change is not recognized as additions only."
            )
    lines.append(
        "Review required." if changed else "Existing ENV files identical or additions only; new files allowed."
    )
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    report.chmod(0o600)
    print("\n".join(lines))
    print(f"Report: {report}")
    return changed


CONFIG_PATHS = (
    "config",
    "nginx",
    "htadmin",
    "filebeat/certs",
    "logstash/certs",
    "certs",
    "suricata/rules",
    "suricata/include-configs",
    "zeek/custom",
)


def protected_files(root: Path) -> list[Path]:
    """Existing settings only; shipped .example templates may be refreshed."""
    found = set()
    for base in CONFIG_PATHS:
        path = root / base
        if path.is_symlink():
            raise Abort(f"Configuration directory is a symlink; review manually: {path}")
        if path.is_dir():
            for child in path.rglob("*"):
                if child.is_symlink():
                    raise Abort(f"Symlink in configuration; review manually: {child}")
                if not child.is_dir():
                    found.add(child)
    if (root / ".updater-nginx.conf").exists():
        found.add(root / ".updater-nginx.conf")
    found.update(root.glob("*.env"))
    found.update(root.glob(".env*"))
    found.update(root.glob("*compose*.y*ml"))
    found.update(root.glob(".opensearch.*.curlrc"))
    for p in found:
        if p.is_symlink() or not p.is_file():
            raise Abort(f"Configuration is not a regular file: {p}")
    return sorted(
        p
        for p in found
        if not p.name.endswith(".example") and p.relative_to(root).as_posix() != "config/env-var-actions.yml"
    )


def check_compose_upgrade(root: Path, new_root: Path, version: str) -> None:
    baseline_dir = new_root.parent.parent / "baseline"
    for new in new_root.glob("*compose*.y*ml"):
        old = root / new.name
        if not old.is_file():
            continue
        baseline = baseline_dir / new.name
        if not baseline.is_file():
            raise Abort(f"Missing baseline configuration: {baseline}")
        prior = baseline.read_text()
        local = old.read_text()
        target = new.read_text()
        from proxy_install import managed_mounts, without_managed, with_managed
        from compose_merge import combine, Conflict

        try:
            managed = new.name == "docker-compose.yml" and managed_mounts(local)
            if managed:
                local = without_managed(local)
            target = combine(prior, local, target)
            # Reapply only the updater-managed mounts, not obsolete upstream nginx settings.
            if managed:
                target = with_managed(target)
        except Conflict as exc:
            with tempfile.NamedTemporaryFile(
                prefix=new.name + "-conflict-",
                suffix=".diff",
                dir=new_root.parent.parent.parent,
                delete=False,
                mode="w",
            ) as report:
                report.write(str(exc) + "\n")
            raise Abort(f"{exc}; conflict report: {report.name}") from None
        except Exception as exc:
            raise Abort(
                f"Cannot safely parse or merge {new.name} ({type(exc).__name__}); active configuration unchanged"
            ) from None
        print(f"Semantic Compose merge verified: {new.name}")
        new.write_text(target)


def validate_staged_compose(root, new_root, profile):
    """Use actual Compose parser without reading unmigrated target env_file entries."""
    main = new_root / 'docker-compose.yml'
    if not main.is_file():
        raise Abort('Staged docker-compose.yml missing')
    result = subprocess.run(
        [
            'docker',
            'compose',
            '--project-directory',
            str(root),
            '-f',
            str(main),
            '--profile',
            profile,
            'config',
            '--no-env-resolution',
            '--quiet',
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode:
        # Compose stderr can include expanded credentials; never echo it to the UI.
        raise Abort('Staged Docker Compose validation failed; inspect locally (exit ' + str(result.returncode) + ')')
    print('Staged Docker Compose validation: PASS', flush=True)


def verify_compose_values(root, expected_root):
    """Detect loss of reviewed Compose settings, allowing formatting-only changes."""
    from compose_merge import equal, load

    for expected in expected_root.glob('*compose*.y*ml'):
        actual = root / expected.name
        if not actual.is_file() or not equal(load(actual.read_text()), load(expected.read_text())):
            raise Abort('Reviewed Compose configuration changed unexpectedly: ' + expected.name)
    print('Reviewed Compose settings retained: PASS', flush=True)


def config_backup(root: Path, work: Path, current: str) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = work / f"pre-upgrade-config-{current}-{stamp}.tar.gz"
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle, tarfile.open(fileobj=handle, mode="w:gz") as tar:
        paths = set(protected_files(root))
        paths.update(p for p in (root / "config").rglob("*") if p.is_file())
        if (root / ".os-info").is_file():
            paths.add(root / ".os-info")
        for path in sorted(paths):
            tar.add(path, arcname=str(path.relative_to(root)), recursive=False)
    print(f"Additional configuration backup: {target}")
    return target


def verify_config_values(root: Path, backup: Path, plan_dir: Path, report: Path) -> None:
    """Verify a bound schema-2 plan; legacy plans cannot authorize completion."""
    from config_migration import load_plan

    try:
        load_plan(plan_dir, backup=backup)
        verify_official_migration(root, plan_dir, report)
    except ValueError as exc:
        raise Abort(str(exc)) from None


def backup_env_bytes(backup: Path) -> dict:
    result = {}
    with tarfile.open(backup) as archive:
        for member in archive.getmembers():
            if member.isfile() and member.name.endswith('.env'):
                result[member.name] = archive.extractfile(member).read()
    return result


def assert_original_env(root: Path, backup: Path) -> None:
    from config_migration import backup_env_bytes as original_bytes, inventory

    original = original_bytes(backup)
    if inventory(root, original) != original:
        raise Abort('Original ENV values or file inventory changed before migration; preparation must be repeated.')


def export_configuration(root: Path, target: Path) -> None:
    root = root.resolve()
    target = target.resolve()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.exists():
        raise Abort(f'Export already exists: {target}')
    before = {p.relative_to(root).as_posix(): p.read_bytes() for p in (root / 'config').glob('*.env') if p.is_file()}
    command = [
        str(root / 'scripts/configure'),
        '--dry-run',
        '--non-interactive',
        '--compose-file',
        str(root / 'docker-compose.yml'),
        '--environment-dir-input',
        str(root / 'config'),
        '--environment-dir-output',
        str(root / 'config'),
        '--export-malcolm-config-file',
        str(target),
    ]
    # Malcolm 26.06 auto-discovers installer archives in cwd even for dry-run.
    # Keep unrelated archives out of that search without moving/deleting them.
    with tempfile.TemporaryDirectory(prefix='export-cwd-', dir=target.parent) as clean_cwd:
        result = subprocess.run(
            command, cwd=clean_cwd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, umask=0o077
        )
    log = target.with_suffix('.log')
    log.write_text(result.stdout)
    log.chmod(0o600)
    if target.exists():
        target.chmod(0o600)
    after = {p.relative_to(root).as_posix(): p.read_bytes() for p in (root / 'config').glob('*.env') if p.is_file()}
    if before != after:
        raise Abort('Dry-run export modified ENV files; check the original backup.')
    if result.returncode or not target.is_file():
        raise Abort(f'Configuration export failed; see {log}. No automatic fallback.')
    payload = json.loads(target.read_text())
    if not isinstance(payload.get('configuration'), dict) or not isinstance(payload.get('raw'), dict):
        raise Abort(f'Export lacks configuration/raw: {target}. This release requires manual review.')
    expected_raw = {n.removeprefix('config/'): data for n, data in before.items() if n.startswith('config/')}
    try:
        raw = {n: base64.b64decode(data, validate=True) for n, data in payload['raw'].items()}
    except (ValueError, TypeError):
        raise Abort('Invalid raw section in configuration export.')
    if not expected_raw or raw != expected_raw:
        raise Abort('JSON export does not contain exactly the original config/*.env files.')
    print(f'JSON export and raw ENV content verified: {target}')


def prepare_official_migration(backup: Path, new_root: Path, destination: Path, root: Path | None = None, **metadata):
    from config_migration import prepare

    try:
        return prepare(backup, new_root, destination, root=root, **metadata)
    except ValueError as exc:
        raise Abort(str(exc)) from None


def restore_supported_env(root: Path, new_root: Path, backup: Path, plan_dir: Path) -> None:
    """Verify preservation; never overwrite a native security migration."""
    from config_migration import preserve_only_as_planned

    try:
        preserve_only_as_planned(root, new_root, backup, plan_dir)
    except ValueError as exc:
        raise Abort(str(exc)) from None


def verify_official_migration(root: Path, directory: Path, report: Path) -> None:
    from config_migration import verify

    try:
        verify(root, directory, report)
    except ValueError as exc:
        raise Abort(str(exc)) from None


def prepare_configuration_review(root, new_root, directory, current, target, profile):
    """Publish a concrete plan while preserving every previous audit and backup."""
    from config_migration import write_private

    backup = config_backup(root, directory, current)
    audit = directory / f"config-audit-{dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    state = prepare_official_migration(
        backup, new_root, audit, root=root, source_version=current, target_version=target, profile=profile
    )
    reference = dict(
        schema=2,
        audit=audit.name,
        backup=backup.name,
        target=target,
        source=current,
        profile=profile,
        root=str(root.resolve()),
        plan_id=state['plan_id'],
    )
    write_private(directory / 'migration-review.json', json.dumps(reference, indent=2) + '\n')
    return backup, audit, state


def prepared_configuration_review(root, new_root, directory, current, target, profile):
    from config_migration import load_plan, read_bytes, revalidate_before_install, safe_path

    reference = directory / 'migration-review.json'
    if not reference.exists():
        return prepare_configuration_review(root, new_root, directory, current, target, profile)
    try:
        data = json.loads(read_bytes(reference))
        if data.get('schema') != 2 or any(
            data.get(k) != v
            for k, v in dict(target=target, source=current, profile=profile, root=str(root.resolve())).items()
        ):
            raise Abort('Prepared configuration plan targets another installation or release; prepare again.')
        if Path(data['audit']).name != data['audit'] or Path(data['backup']).name != data['backup']:
            raise Abort('Invalid configuration review reference.')
        audit, backup = safe_path(directory, data['audit']), safe_path(directory, data['backup'])
        state = load_plan(audit, backup=backup)
        if state['plan_id'] != data['plan_id']:
            raise Abort('Prepared plan identity changed; prepare again.')
        revalidate_before_install(root, new_root, audit)
        return backup, audit, state
    except (ValueError, KeyError) as exc:
        raise Abort('Prepared configuration review is invalid or stale. Prepare again. ' + str(exc)) from None


def compare_json_exports(directory: Path) -> None:
    before = json.loads((directory / 'settings-before.json').read_text())['configuration']
    after = json.loads((directory / 'settings-final.json').read_text())['configuration']
    rows = ['JSON model comparison; ENV audit performed separately. Values omitted.']
    for key in sorted(before.keys() | after.keys()):
        state = (
            'NEW'
            if key not in before
            else (
                'RETIRED'
                if key not in after
                else 'PRESERVED' if before[key] == after[key] else 'MODIFIED; see ENV migration report'
            )
        )
        rows.append(f'{state}: {key}')
    path = directory / 'json-before-after.txt'
    path.write_text('\n'.join(rows) + '\n')
    path.chmod(0o600)
    print(f'JSON model comparison: {path}')


def validate_images(root: Path, profile: str) -> list[str]:
    result = run([*compose(profile), "config", "--images"], cwd=root, capture=True, check=False)
    if result.returncode:
        print(result.stdout)
        raise Abort("Cannot read Docker Compose configuration.")
    images = sorted(set(x.strip() for x in result.stdout.splitlines() if x.strip()))
    missing = []
    for image in images:
        inspected = subprocess.run(
            ["docker", "image", "inspect", image], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        print(f"{'OK     ' if inspected.returncode == 0 else 'MISSING'} {image}")
        if inspected.returncode:
            missing.append(image)
    return missing


def run_status_migration(root: Path, log_file: Path, phase: str) -> None:
    """Run Malcolm's required status migration and retain its output."""
    result = run([str(root / "scripts" / "status")], cwd=root, capture=True, check=False)
    if result.stdout:
        print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
    timestamp = dt.datetime.now(dt.timezone.utc).isoformat()
    with log_file.open("a", encoding="utf-8") as handle:
        handle.write(f"\n=== {phase} | {timestamp} | exit={result.returncode} ===\n")
        handle.write(result.stdout or "")
        if result.stdout and not result.stdout.endswith("\n"):
            handle.write("\n")
    if result.returncode:
        raise Abort(
            f"Required ./scripts/status step ({phase}) failed with " f"exit status {result.returncode}. See {log_file}."
        )


def install_application(new_root: Path, root: Path, version: str, profile: str) -> None:
    """Preview and install app files while retaining local variant metadata."""
    protected = protected_files(root)
    before = {p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mode & 0o7777) for p in protected}
    exclusions = ["--exclude=.opensearch.*.curlrc", "--exclude=.os-info", "--exclude=*.env"]
    # Escape rsync pattern metacharacters so even unusual filenames match literally.
    for p in protected:
        relative = p.relative_to(root).as_posix()
        escaped = re.sub(r'([\\*?\[])', r'\\\1', relative)
        exclusions.append("--exclude=/" + escaped)
    paths = [f"{new_root}/", f"{root}/"]
    run(["rsync", "-aHAXvcn", *exclusions, *paths])
    run(["rsync", "-aHAXvc", *exclusions, *paths])
    # rsync never deletes. The migration plan binds the target's template inventory, so a template the
    # target no longer ships would stop the upgrade after Malcolm is stopped. Templates are not settings.
    shipped = {p.name for p in (new_root / "config").glob("*.env.example")}
    for template in sorted((root / "config").glob("*.env.example")):
        if template.name not in shipped:
            template.unlink()
            print(f"Removed template config/{template.name} (not in the target release)")
    for p, (digest, mode) in before.items():
        if (
            not p.is_file()
            or p.is_symlink()
            or hashlib.sha256(p.read_bytes()).hexdigest() != digest
            or p.stat().st_mode & 0o7777 != mode
        ):
            raise Abort(
                f"Configuration preservation failed before status: {p}. Use the configuration backup; Malcolm remains stopped."
            )
    # Install the reviewed three-way merged Compose definitions.
    for p in protected:
        if p.parent == root and "compose" in p.name and p.suffix in (".yml", ".yaml"):
            text = p.read_text()
            updated = (new_root / p.name).read_text() if (new_root / p.name).is_file() else text
            if updated != text:
                p.write_text(updated)
    info = root / ".os-info"
    if info.is_file():
        text = info.read_text()
        text = re.sub(r'^VARIANT_ID=.*$', f'VARIANT_ID="{profile}"', text, flags=re.M)
        text = re.sub(r'^(VARIANT=.*?)v\d{2}\.\d{2}(?:\.\d+)?', lambda m: m[1] + 'v' + version, text, flags=re.M)
        text = re.sub(r'^BUILD_ID=.*$', f'BUILD_ID="{dt.date.today().isoformat()}-{version}"', text, flags=re.M)
        info.write_text(text)


def compose_state(root, profile):
    ids = subprocess.check_output([*compose(profile), "ps", "--all", "--quiet"], cwd=root, text=True).split()
    if not ids:
        return {}
    inspected = json.loads(subprocess.check_output(["docker", "inspect", *ids]))
    return {c["Config"]["Labels"]["com.docker.compose.service"]: c for c in inspected}


def check_running(root, profile, prior, target, directory=None):
    from runtime_validation import verify

    if directory is None:
        raise Abort("Missing installation report directory")
    verify(root, profile, target, directory, int(os.environ.get("MALCOLM_UPDATER_STARTUP_TIMEOUT", "900")))


def start_malcolm_interactive(root: Path) -> None:
    from runtime_validation import start

    start(root)


def write_state(path: Path, value: dict) -> None:
    """Atomically checkpoint metadata without credentials or configuration values."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".checkpoint-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(value, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def validate_endpoint(host: str, user: str, port: int) -> None:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", host):
            raise Abort("Invalid hostname/IP; do not enter a URL or SSH options.")
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]{0,63}", user):
        raise Abort("Invalid SSH username.")
    if not 1 <= port <= 65535:
        raise Abort("SSH port must be between 1 and 65535.")


def validate_sensor(sensor: dict) -> None:
    validate_endpoint(sensor["host"], sensor["user"], int(sensor["port"]))
    for path in (sensor["root"], sensor["packages"]):
        if not re.fullmatch(r"/[a-zA-Z0-9_./-]+", path) or ".." in Path(path).parts or path == "/":
            raise Abort("Invalid sensor path in session.")


class SSHSession:
    """OpenSSH owns password prompts. Subsequent commands require the live master."""

    def __init__(self, sensor: dict, args: argparse.Namespace):
        self.sensor = sensor
        self.args = args
        self.temp = None

    def __enter__(self):
        s = self.sensor
        validate_sensor(s)
        self.target = f'{s["user"]}@{s["host"]}'
        self.temp = tempfile.TemporaryDirectory(prefix="hh-ssh-")
        self.socket = str(Path(self.temp.name) / "ctl")
        from web_questions import web_mode, ask

        auth = self.args.ssh_auth
        if web_mode():
            auth = "key"
        if auth == "ask":
            auth = choose("Authenticatie:", ["key", "password"])
        options = [
            "-o",
            "StrictHostKeyChecking=ask",
            "-o",
            "ForwardAgent=no",
            "-o",
            "ClearAllForwardings=yes",
            "-o",
            "ConnectTimeout=15",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=3",
        ]
        if auth == "key":
            raw = str(
                self.args.ssh_key
                or (
                    ask(
                        "key_path",
                        "SSH private key",
                        "Use an existing key and a previously verified SSH host key. Password prompts are not supported in web jobs.",
                    )
                    if web_mode()
                    else input("Private key path: ").strip()
                )
            )
            key = Path(raw).expanduser().resolve()
            if not key.is_file():
                self.temp.cleanup()
                raise Abort("Private key missing.")
            options += ["-o", "IdentitiesOnly=yes", "-o", "PreferredAuthentications=publickey", "-i", str(key)]
        else:
            options += ["-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=keyboard-interactive,password"]
        if web_mode():
            options = [opt if opt != "StrictHostKeyChecking=ask" else "StrictHostKeyChecking=yes" for opt in options]
            options += ["-o", "BatchMode=yes"]
        print("Verify the host fingerprint using the sensor console before connecting.")
        try:
            run(
                [
                    "ssh",
                    "-M",
                    "-N",
                    "-f",
                    "-S",
                    self.socket,
                    "-p",
                    str(s["port"]),
                    "-o",
                    "ControlPersist=no",
                    *options,
                    self.target,
                ]
            )
        except BaseException:
            self.__exit__(None, None, None)
            raise
        # If the master disappears, fail closed instead of another authentication
        # method silently becoming active.
        self.common = [
            "-o",
            f"ControlPath={self.socket}",
            "-o",
            "ControlMaster=no",
            "-o",
            "ProxyCommand=false",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
        ]
        return self

    def command(self, command: str, capture: bool = False, tty: bool = False):
        from web_questions import web_mode

        return run(
            [
                "ssh",
                *(["-n"] if web_mode() else ["-tt"] if tty else []),
                *self.common,
                "-p",
                str(self.sensor["port"]),
                self.target,
                command,
            ],
            capture=capture,
        )

    def copy(self, sources: list[Path], remote: str):
        host = self.sensor["host"]
        host = f"[{host}]" if ":" in host else host
        run(
            [
                "scp",
                *self.common,
                "-P",
                str(self.sensor["port"]),
                *[str(p) for p in sources],
                f'{self.sensor["user"]}@{host}:{remote}/',
            ]
        )

    def __exit__(self, *unused):
        if self.temp:
            try:
                subprocess.run(
                    ["ssh", "-S", self.socket, "-p", str(self.sensor["port"]), "-O", "exit", self.target],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                print("Could not close SSH master; check local SSH processes.")
            finally:
                self.temp.cleanup()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Interactive online/offline Malcolm upgrade wizard")
    parser.add_argument("--malcolm-dir", type=Path, default=Path.home() / "Malcolm")
    parser.add_argument(
        "--packages-dir",
        type=Path,
        default=Path.cwd(),
        help="Release bundle directory; defaults to the current working directory",
    )
    parser.add_argument("--mode", choices=("auto", "online", "offline"), default="auto")
    parser.add_argument(
        "--profile",
        choices=("auto", "malcolm", "hedgehog"),
        default="auto",
        help="Compose profile; defaults to automatic detection",
    )
    parser.add_argument(
        "--integrity",
        choices=("ask", "full", "checksum", "skip"),
        default="ask",
        help="Integrity verification: interactive, full, SHA-256 only or skip",
    )
    parser.add_argument("--target", choices=("ask", "local", "remote-hedgehog", "both"), default="ask")
    parser.add_argument("--version", help="Explicit target release for offline use")
    parser.add_argument("--sensor-count", type=int)
    parser.add_argument("--resume", type=Path, help="Resume a saved Hedgehog session between sensors")
    parser.add_argument("--approved", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--result-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--verify-config-backup", type=Path, help="Only verify ENV values against this original backup")
    parser.add_argument(
        "--verify-config-plan", type=Path, help="Corresponding configuration merge directory for verification only"
    )
    parser.add_argument("--remote-host", help="Hostname or IP address of the Hedgehog sensor")
    parser.add_argument("--remote-port", type=int)
    parser.add_argument("--remote-user")
    parser.add_argument("--ssh-auth", choices=("ask", "key", "password"), default="ask")
    parser.add_argument("--ssh-key", type=Path)
    parser.add_argument("--remote-malcolm-dir")
    parser.add_argument(
        "--remote-packages-dir",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.verify_config_backup or args.verify_config_plan:
        if not (args.verify_config_backup and args.verify_config_plan):
            raise Abort('Specify both --verify-config-backup and --verify-config-plan.')
        plan_dir = args.verify_config_plan.expanduser().resolve()
        verify_config_values(
            args.malcolm_dir.expanduser().resolve(),
            args.verify_config_backup.expanduser().resolve(),
            plan_dir,
            plan_dir / 'env-verification-manual.txt',
        )
        return 0
    package_root = args.packages_dir.expanduser().resolve()
    package_root.mkdir(parents=True, exist_ok=True)
    if args.resume:
        raise Abort("Use the updater menu for sensor sessions.")
    if args.target != "local" or args.mode != "offline" or args.integrity != "full":
        raise Abort("Start upgrades through the Malcolm updater menu.")
    return local_update(args, package_root)


def local_update(args: argparse.Namespace, package_root: Path) -> int:
    root = args.malcolm_dir.expanduser().resolve()
    # Advisory lock outside the files replaced by the update.
    lock_path = root.parent / ("." + root.name + "-upgrade.lock")
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Abort("Another wizard is already updating this installation.")
        return execute_local_update(args, package_root)


def runtime_requirement(image_archive: Path, profile: str):
    """Free Docker storage an installation needs: (estimate, reserve) in bytes.

    Shared with the management UI (release_web.requirements) so approval and installer agree.
    OCI archive entries may themselves contain compressed layers. The estimate is deliberately
    conservative, not an exact unpacked layer inventory.
    """
    gib = 1024**3
    runtime_reserve = (20 if profile == "malcolm" else 10) * gib
    if image_archive.name.endswith(".xz"):
        try:
            row = (
                subprocess.check_output(["xz", "--robot", "--list", str(image_archive)], text=True)
                .splitlines()[-1]
                .split("\t")
            )
            if row[0] != "totals":
                raise ValueError("xz totals missing")
            unpacked = int(row[4])
        except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
            raise Abort(f"Cannot determine image archive size: {exc}") from exc
    else:
        unpacked = image_archive.stat().st_size
    estimate = max((40 if profile == "malcolm" else 8) * gib, 3 * unpacked, 6 * image_archive.stat().st_size)
    return estimate, runtime_reserve


def runtime_preflight(image_archive: Path, docker_root: str, profile: str, package_dir: Path):
    """Conservative estimate, then a real free-space check after image import."""
    gib = 1024**3
    release_reserve = (10 if profile == "malcolm" else 5) * gib
    if shutil.disk_usage(package_dir).free < release_reserve:
        raise Abort(f"Release storage reserve below {release_reserve/gib:.0f} GiB; stack remains running.")
    estimate, runtime_reserve = runtime_requirement(image_archive, profile)
    runtime_paths = [Path(docker_root)]
    if Path("/var/lib/containerd").is_dir():
        runtime_paths.append(Path("/var/lib/containerd"))
    for location in runtime_paths:
        available = shutil.disk_usage(location).free
        print(
            f"{location}: {available/gib:.1f} GiB free, estimated requirement {(estimate+runtime_reserve)/gib:.1f} GiB (including reserve)"
        )
        if available < estimate + runtime_reserve:
            raise Abort(f"Insufficient runtime storage at {location}; stack remains running.")
    return runtime_paths, runtime_reserve


def execute_local_update(args: argparse.Namespace, package_root: Path) -> int:

    root = args.malcolm_dir.expanduser().resolve()
    if not (root / "scripts").is_dir():
        raise Abort(f"No Malcolm installation found in {root}")
    from permissions import preflight
    from runtime_validation import checkpoint

    preflight(root)
    required_commands()
    ensure_compose_v2()
    print("Scope: application and Docker images. OS packages are not updated.")

    heading("Inventory")
    current, source = detect_current_version(root)
    active = {n for n, c in compose_state(root, detect_profile(root)).items() if c["State"]["Running"]}
    if not active:
        raise Abort("No running stack to verify the initial state.")
    print(f"User            : {getpass.getuser()}")
    print(f"Malcolm root    : {root}")
    print(f"Current version : {current} ({source})")
    print(f"Release folder  : {package_root}")
    if current == "unknown" and args.approved:
        raise Abort("Current version unknown; automated installation blocked.")
    if current == "unknown" and not confirm("Current version could not be determined. Continue anyway?", False):
        raise Abort("Version detection not confirmed.")
    profile = args.profile
    if profile == "auto":
        detected_profile = detect_profile(root)
        if detected_profile:
            profile = detected_profile
            print(f"Compose profile : {profile} (detected)")
        else:
            profile = choose("Compose profile could not be detected:", ["malcolm", "hedgehog"])
    else:
        print(f"Compose profile : {profile} (specified)")
    detected = detect_profile(root)
    if detected and detected != profile:
        raise Abort(f"Installation profile {detected} differs from requested profile {profile}.")

    target, package_dir = acquire_offline(package_root, current, profile, args.version)
    if version_key(target) <= version_key(current):
        raise Abort("Target release must be newer than the running version.")
    print(f"Source version : {current}")
    print(f"Target version : {target}")
    print(f"Bundle folder  : {package_dir}")

    heading("Integrity verification")
    image_archive = resolve_image_archive(package_dir, target, profile)
    integrity_mode = select_integrity_mode(args.integrity)
    record_integrity_decision(package_dir, integrity_mode)
    if integrity_mode in {"full", "checksum"}:
        verify_manifest(package_dir, [image_archive, package_dir / f"malcolm-{target}-docker_install.zip"])
    else:
        print("SHA-256 verification skipped.")
    if integrity_mode == "full":
        print(f"Fully validating image archive before changes: {image_archive.name}")
        validate_image_archive(image_archive)
    elif integrity_mode == "checksum":
        print("Full compression, tar and Docker layout verification skipped.")
    else:
        print("All integrity checks skipped.")
    work = package_dir / ".wizard-work"
    work.mkdir(exist_ok=True)
    new_root = extract_application(package_dir, target, work)
    print(f"New application verified and extracted to {new_root}")

    heading("Configuration differences before changes")
    report = package_dir / f"config-variables-{current}-to-{target}.txt"
    show_env_diff(root, new_root, report)

    docker_root = output(["docker", "info", "--format", "{{.DockerRootDir}}"])
    if not docker_root:
        raise Abort("Docker storage path missing")
    print(f"Free Docker storage at {docker_root}: {shutil.disk_usage(docker_root).free/1024**3:.1f} GiB")
    heading("Change control")
    baseline_zip = package_dir / f"malcolm-{current}-docker_install.zip"
    verify_manifest(package_dir, [baseline_zip])
    baseline = extract_application(package_dir, current, work)
    baseline_dir = work / "baseline"
    baseline_dir.mkdir(exist_ok=True)
    for item in baseline.glob("*compose*.y*ml"):
        shutil.copyfile(item, baseline_dir / item.name)
    check_compose_upgrade(root, new_root, target)
    validate_staged_compose(root, new_root, profile)
    backup_path, merge_dir, migration_state = prepared_configuration_review(
        root, new_root, package_dir, current, target, profile
    )
    if not (merge_dir / 'settings-before.json').exists():
        export_configuration(root, merge_dir / 'settings-before.json')
    assert_original_env(root, backup_path)
    verify_command = (
        'python3 '
        + shlex.quote(str(Path(__file__).resolve()))
        + ' --malcolm-dir '
        + shlex.quote(str(root))
        + ' --verify-config-backup '
        + shlex.quote(str(backup_path))
        + ' --verify-config-plan '
        + shlex.quote(str(merge_dir))
    )
    from config_migration import write_private, revalidate_before_install

    write_private(merge_dir / 'verification-command.txt', verify_command + '\n')
    if not args.approved and not confirm(
        f"Verified VM backup available and perform upgrade {current} → {target} (stop, load images, official configuration migration)?",
        False,
    ):
        raise Abort("Upgrade not confirmed; installation unchanged. Configuration backup and merge plan retained.")
    assert_original_env(root, backup_path)
    heading("Storage preflight before shutdown")
    runtime_paths, reserve = runtime_preflight(image_archive, docker_root, profile, package_dir)
    heading("Loading Docker images while Malcolm remains running")
    run(["docker", "load", "--input", str(image_archive)])
    for location in runtime_paths:
        if shutil.disk_usage(location).free < reserve:
            raise Abort(f"Insufficient runtime reserve at {location}; Malcolm remains running.")
    report_override_files(root)
    refs = output([*compose(profile), "config", "--images"], root).splitlines()
    if not refs:
        raise Abort("Active Compose image configuration missing")
    for ref in refs:
        if re.fullmatch(r"(?:ghcr\.io/)?(?:idaholab|cisagov)/malcolm/[^:]+:[0-9.]+", ref):
            wanted = ref.rsplit(":", 1)[0] + ":" + target
            if subprocess.run(
                ["docker", "image", "inspect", wanted], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            ).returncode:
                raise Abort(f"Target image missing: {wanted}; Malcolm remains running.")
    assert_original_env(root, backup_path)
    preflight(root)
    from lifecycle import inspect as inspect_updater, verify as verify_updater
    from proxy_install import prepare_upgrade, write_live

    rendered_proxy = prepare_upgrade(root, new_root) if profile == 'malcolm' else None
    updater_before = inspect_updater(root, profile)
    revalidate_before_install(root, new_root, merge_dir)
    checkpoint(
        package_dir,
        'STOPPING SERVICES',
        target=target,
        source=current,
        profile=profile,
        migration_verified=False,
        backup=str(backup_path),
        audit=str(merge_dir),
        updater_before=updater_before,
        plan_id=migration_state['plan_id'],
    )
    run([str(root / "scripts" / "stop"), "--quiet"], cwd=root)
    try:
        verify_updater(root, profile, updater_before)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        # Old application is still intact. Restore it rather than continue migration.
        run([str(root / "scripts" / "start"), "--quiet"], cwd=root)
        raise Abort(str(exc)) from None

    heading("Application update dry run")
    install_application(new_root, root, target, profile)
    checkpoint(package_dir, "APPLICATION UPDATED")
    heading("Verifying original ENV before official migration")
    assert_original_env(root, backup_path)

    heading("Required configuration migration after application update")
    status_log = package_dir / f"status-migration-{current}-to-{target}.log"
    print(
        "New application files and images have been installed. "
        "./scripts/status migrates existing values and supplies new "
        "defaults before ./scripts/configure."
    )
    from config_migration import verify as verify_migration_phase

    for number in range(1, migration_state['passes'] + 1):
        run_status_migration(root, status_log, f"configuration migration pass {number}/{migration_state['passes']}")
        verify_migration_phase(root, merge_dir, merge_dir / f'env-verification-pass-{number}.txt', phase=number)
    verify_compose_values(root, new_root)
    restore_supported_env(root, new_root, backup_path, merge_dir)
    print(f"Status migration passed; output saved to {status_log}")
    verify_config_values(root, backup_path, merge_dir, merge_dir / 'env-verification-after-status.txt')
    export_configuration(root, merge_dir / 'settings-after-status.json')

    heading("Malcolm configuration")
    config_action = (
        "Use existing settings"
        if args.approved
        else choose(
            "Optional reconfiguration", ["Use existing settings", "Run configure", "Run configure and auth_setup"]
        )
    )
    if config_action != "Use existing settings":
        run([str(root / "scripts" / "configure")], cwd=root)
    else:
        print("Existing configuration preserved; configure skipped.")
    print("Preserve existing passwords and certificates in auth_setup unless replacement is explicitly planned.")
    if config_action == "Run configure and auth_setup":
        run([str(root / "scripts" / "auth_setup")], cwd=root)
    else:
        print("Existing authentication preserved; auth_setup skipped.")

    heading("ENV audit after configuration migration and configuration")
    env_report = (
        package_dir / f"env-before-after-{current}-to-{target}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.txt"
    )
    compare_env_backup(root, backup_path, env_report)

    heading("Local image verification")
    verify_config_values(root, backup_path, merge_dir, merge_dir / 'env-verification-final.txt')
    export_configuration(root, merge_dir / 'settings-final.json')
    compare_json_exports(merge_dir)
    missing = validate_images(root, profile)
    if missing:
        raise Abort("Required images are missing locally; Malcolm will not be started.")

    # Retain recovery material until the operator verifies the live system.

    if rendered_proxy is not None:
        write_live(root, rendered_proxy)
    checkpoint(package_dir, "CONFIGURATION MIGRATED", migration_verified=True)
    heading("Starting services")
    started = True
    checkpoint(package_dir, "STARTING SERVICES")
    try:
        preflight(root)
        start_malcolm_interactive(root)
    except BaseException:
        checkpoint(package_dir, "START FAILED")
        raise
    check_running(root, profile, active, target, package_dir)
    verify_updater(root, profile, updater_before)
    heading("Post-start configuration verification")
    run([str(root / "scripts" / "status")], cwd=root)
    verify_config_values(root, backup_path, merge_dir, merge_dir / 'env-verification-after-start.txt')
    verify_compose_values(root, new_root)
    checkpoint(package_dir, "INSTALLED")
    heading("Upgrade completed")
    print(f"Upgrade completed: {current} -> {target}")
    print(f"Repeat configuration verification without upgrading: {verify_command}")
    args.version = target
    if args.result_file:
        write_state(
            args.result_file,
            dict(
                status="completed",
                target_version=target,
                previous_version=current,
                started=started,
                profile=profile,
                env_report=str(env_report),
                backup=str(backup_path),
            ),
        )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nAborted by operator.", file=sys.stderr)
        raise SystemExit(130)
    except (
        Abort,
        ValueError,
        RuntimeError,
        subprocess.CalledProcessError,
        OSError,
        zipfile.BadZipFile,
        tarfile.TarError,
    ) as exc:
        print(f"\nSTOP: {exc}", file=sys.stderr)
        raise SystemExit(1)
