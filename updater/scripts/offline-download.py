#!/usr/bin/env python3
"""Collect the pinned release assets on any connected workstation."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import release


def sha(path):
    with path.open("rb") as f:
        digest = hashlib.sha256()
        for block in iter(lambda: f.read(4 * 1024**2), b""):
            digest.update(block)
        return digest.hexdigest()


def collect(folder, profile, assets):
    folder.mkdir(parents=True, exist_ok=True)
    for name, asset in assets.items():
        if profile != "both" and not (name.endswith(".zip") or release.is_image(name, profile)):
            continue
        dest = folder / name
        if dest.exists():
            if dest.stat().st_size != asset["size"] or sha(dest) != asset["sha256"]:
                raise SystemExit(f"Existing file does not match: {dest}")
            print("OK", dest)
            continue
        part = dest.with_name(name + ".part")
        if not part.exists() or part.stat().st_size < asset["size"]:
            subprocess.run(
                [
                    "curl",
                    "--fail",
                    "--location",
                    "--proto",
                    "=https",
                    "--proto-redir",
                    "=https",
                    "--retry",
                    "3",
                    "--continue-at",
                    "-",
                    "--output",
                    str(part),
                    asset["url"],
                ],
                check=True,
            )
        if part.stat().st_size != asset["size"] or sha(part) != asset["sha256"]:
            raise SystemExit(f"Checksum mismatch; inspect and remove only {part} before retrying")
        part.replace(dest)
        print("OK", dest)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("--profile", choices=["both", "malcolm", "hedgehog"], default="both")
    p.add_argument("--release", default="latest")
    p.add_argument(
        "--baseline", action="append", default=[], help="Current version on a target VM; repeat for other versions"
    )
    a = p.parse_args()
    a.folder.mkdir(parents=True, exist_ok=True)
    target, raw = release.metadata(a.release, None)
    assets = {}
    for profile in ["malcolm", "hedgehog"] if a.profile == "both" else [a.profile]:
        _, profile_assets = release.resolve(target, profile)
        assets.update(profile_assets)
    for v in [target, *a.baseline]:
        ver, raw = release.metadata(v, None)
        (a.folder / f"release-{ver}.json").write_text(json.dumps(raw))
        assets.update(release.zip_asset(ver, raw))
    collect(a.folder, a.profile, assets)
