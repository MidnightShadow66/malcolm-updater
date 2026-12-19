#!/usr/bin/env python3
"""Read-only validation of a signed transfer and a supplied Docker image inventory."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

KNOWN_PATCHES = {
    "ghcr.io/idaholab/malcolm/file-upload:26.10.0": "sha256:3e5f6c6bd32acb81224cf337ee9587037380045c27d4ecf3c135bcb8fa6814d3",
    "ghcr.io/idaholab/malcolm/htadmin:26.10.0": "sha256:6e493bff0db4a93a00833d506804e745c3bfc1e4e8966414b8bf49efc4c5d528",
}


def inspect(args):
    envelope_path = args.package / "envelope.json"
    if envelope_path.stat().st_size > 8 * 1024**2:
        raise ValueError("oversized envelope")
    envelope = json.loads(envelope_path.read_bytes())
    raw = bytes.fromhex(envelope["manifest_hex"])
    signature = bytes.fromhex(envelope["signature_hex"])
    with tempfile.TemporaryDirectory() as scratch:
        manifest_path, sig_path = Path(scratch) / "manifest", Path(scratch) / "signature"
        manifest_path.write_bytes(raw)
        sig_path.write_bytes(signature)
        subprocess.run(
            [
                "openssl",
                "pkeyutl",
                "-verify",
                "-rawin",
                "-pubin",
                "-inkey",
                args.public_key,
                "-in",
                manifest_path,
                "-sigfile",
                sig_path,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    manifest = json.loads(raw)
    filename = manifest["filename"]
    product = manifest["product"]
    if (
        manifest["schema"] != 1
        or product != args.product
        or not re.fullmatch(product + r"_[A-Za-z0-9_.-]+_images\.tar\.xz", filename)
    ):
        raise ValueError("invalid target or archive path")
    if manifest["architecture"] != args.arch:
        raise ValueError("architecture mismatch")

    def version(value):
        if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,10}){2}", value):
            raise ValueError("invalid CalVer")
        return tuple(map(int, value.split(".")))

    if version(manifest["version"]) <= version(args.installed):
        raise ValueError("downgrade or same-version replacement")
    archive = args.package / filename
    with archive.open("rb") as source:
        if (
            os.fstat(source.fileno()).st_size != manifest["size"]
            or hashlib.file_digest(source, "sha256").hexdigest() != manifest["sha256"]
        ):
            raise ValueError("archive integrity mismatch")
    free = shutil.disk_usage(args.docker_data_root).free
    if free < args.required_free_bytes:
        raise ValueError("insufficient Docker filesystem capacity")
    inventory = json.loads(args.inventory.read_text())
    baseline = json.loads(args.official_inventory.read_text()) if args.official_inventory else {}
    if not isinstance(inventory, dict) or not isinstance(baseline, dict):
        raise ValueError("inventory inputs must be tag-to-ID objects")
    result = {}
    for tag, image_id in inventory.items():
        if KNOWN_PATCHES.get(tag) == image_id:
            result[tag] = "known_local_patch"
        elif baseline.get(tag) == image_id:
            result[tag] = "matches_supplied_official_baseline"
        elif tag in baseline:
            result[tag] = "locally_different"
        else:
            result[tag] = "unverified"
    for tag in baseline.keys() - inventory.keys():
        result[tag] = "missing_from_inventory"
    print(
        json.dumps(
            {
                "transfer_integrity": "verified",
                "docker_free_bytes": free,
                "image_classification": result,
                "installation_authorized": False,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument("--product", required=True, choices=("malcolm", "hedgehog"))
    parser.add_argument("--arch", required=True, choices=("amd64", "arm64"))
    parser.add_argument("--installed", required=True)
    parser.add_argument("--docker-data-root", type=Path, required=True)
    parser.add_argument("--required-free-bytes", type=int, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--official-inventory", type=Path)
    args = parser.parse_args()
    if args.required_free_bytes <= 0:
        parser.error("required free bytes must be positive")
    inspect(args)
