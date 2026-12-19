#!/usr/bin/env python3
"""Prepare a signed release or grant a sensor time-limited download access."""

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import shutil
import tempfile
import time

DIGEST = re.compile(r"[a-f0-9]{64}\Z")
MAX_ENVELOPE = 8 * 1024**2


def publish(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        try:
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
            os.chmod(temporary.name, 0o644)
            os.replace(temporary.name, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(temporary.name).unlink(missing_ok=True)


def package(args):
    if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,10}){2}", args.version) or any(
        int(part) > 2**32 - 1 for part in args.version.split(".")
    ):
        raise ValueError("expected three numeric CalVer components")
    filename = args.archive.name
    if len(filename) > 180 or not re.fullmatch(args.product + r"_[A-Za-z0-9_.-]+_images\.tar\.xz", filename):
        raise ValueError("invalid original archive name")
    if not 65536 <= args.chunk_bytes <= 4194304 or not DIGEST.fullmatch(args.expected_sha256):
        raise ValueError("invalid chunk size or expected checksum")
    releases = args.root / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    shared = any(
        q.is_dir() and q.stat().st_dev == releases.stat().st_dev
        for q in map(Path, ("/var/lib/containerd", "/var/lib/docker"))
    )
    reserve = (20 if shared else 10) * 1024**3
    if shutil.disk_usage(releases).free < args.archive.stat().st_size + reserve:
        raise ValueError(f"Insufficient catalogue storage for archive plus {reserve/1024**3:.0f} GiB reserve")
    with tempfile.TemporaryDirectory(dir=releases) as staging:
        staged = Path(staging) / "release"
        staged.mkdir(mode=0o755)
        chunks, size = [], 0
        full = hashlib.sha256()
        with args.archive.open("rb") as source, (staged / filename).open("xb") as out:
            for block in iter(lambda: source.read(args.chunk_bytes), b""):
                size += len(block)
                if size > 128 * 1024**3 or len(chunks) >= 60000:
                    raise ValueError("release exceeds size or manifest limits")
                full.update(block)
                chunks.append(hashlib.sha256(block).hexdigest())
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
        if not size or full.hexdigest() != args.expected_sha256:
            raise ValueError("archive differs from expected SHA-256")
        raw = json.dumps(
            {
                "schema": 1,
                "product": args.product,
                "architecture": args.architecture,
                "version": args.version,
                "filename": filename,
                "size": size,
                "sha256": full.hexdigest(),
                "chunk_bytes": args.chunk_bytes,
                "chunks": chunks,
            },
            separators=(",", ":"),
        ).encode()
        raw_path = Path(staging) / "manifest.json"
        raw_path.write_bytes(raw)
        signature = subprocess.check_output(
            [
                "openssl",
                "pkeyutl",
                "-sign",
                "-rawin",
                "-inkey",
                args.key,
                "-in",
                raw_path,
            ]
        )
        if len(signature) != 64:
            raise ValueError("expected Ed25519 signature")
        envelope = json.dumps({"manifest_hex": raw.hex(), "signature_hex": signature.hex()}).encode()
        if len(envelope) > MAX_ENVELOPE:
            raise ValueError("envelope exceeds protocol limit")
        publish(staged / "envelope.json", envelope)
        release_id = hashlib.sha256(raw).hexdigest()
        staged.chmod(0o755)
        (staged / filename).chmod(0o644)
        staged.rename(releases / release_id)
    print(release_id)


def approve(args):
    if not DIGEST.fullmatch(args.manifest) or not (args.root / "releases" / args.manifest / "envelope.json").is_file():
        raise ValueError("unknown release ID")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", args.sensor):
        raise ValueError("invalid Hedgehog identifier")
    expires = dt.datetime.fromisoformat(args.expires)
    if expires.tzinfo is None or expires.timestamp() <= time.time():
        raise ValueError("expected future expiry with explicit timezone")
    der = subprocess.check_output(["openssl", "x509", "-in", args.certificate, "-outform", "DER"])
    fingerprint = hashlib.sha256(der).hexdigest()
    approval = {
        "manifest": args.manifest,
        "sensor": args.sensor,
        "approved_by": pwd.getpwuid(os.getuid()).pw_name,
        "expires_unix": int(expires.timestamp()),
    }
    path = args.root / "approvals" / (fingerprint + ".json")
    publish(path, json.dumps(approval).encode())
    print(
        json.dumps(
            {
                "event": "transfer_approved",
                "time": dt.datetime.now(dt.timezone.utc).isoformat(),
                "fingerprint": fingerprint,
                **approval,
            }
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    commands = parser.add_subparsers(required=True)
    build = commands.add_parser("package")
    build.add_argument("--archive", type=Path, required=True)
    build.add_argument("--expected-sha256", required=True)
    build.add_argument("--key", type=Path, required=True)
    build.add_argument("--product", choices=("hedgehog", "malcolm"), required=True)
    build.add_argument("--architecture", choices=("amd64", "arm64"), required=True)
    build.add_argument("--version", required=True)
    # 4 MiB, the largest size clients accept (0.7.17; 256 KiB before). Fewer, larger requests per release;
    # the size is in the signed manifest, so releases prepared with 256 KiB keep working.
    build.add_argument("--chunk-bytes", type=int, default=4 * 1024 * 1024)
    build.set_defaults(action=package)
    grant = commands.add_parser("approve")
    grant.add_argument("--manifest", required=True)
    grant.add_argument("--sensor", required=True)
    grant.add_argument("--certificate", type=Path, required=True)
    grant.add_argument("--expires", required=True)
    grant.set_defaults(action=approve)
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
