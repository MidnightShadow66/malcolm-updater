#!/usr/bin/env python3
"""Package a static updater ELF as a Docker image archive."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import struct
import tarfile


def content_hash(data):
    return hashlib.sha256(data).hexdigest()


def as_json(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


def add(archive, name, data, mode=0o644):
    member = tarfile.TarInfo(name)
    member.size, member.mode = len(data), mode
    archive.addfile(member, io.BytesIO(data))


def pack(binary, output):
    data = binary.read_bytes()
    if data[:6] != b"\x7fELF\x02\x01":
        raise ValueError("expected a 64-bit little endian ELF")
    machine = struct.unpack_from("<H", data, 18)[0]
    architecture = {62: "amd64", 183: "arm64"}[machine]
    phoff = struct.unpack_from("<Q", data, 32)[0]
    entry_size, entries = struct.unpack_from("<HH", data, 54)
    if any(struct.unpack_from("<I", data, phoff + index * entry_size)[0] == 3 for index in range(entries)):
        raise ValueError("ELF has a dynamic interpreter")
    layer_buffer = io.BytesIO()
    with tarfile.open(fileobj=layer_buffer, mode="w") as layer:
        add(layer, "usr/local/bin/malcolm-updater", data, 0o755)
    layer_data = layer_buffer.getvalue()
    layer_digest = content_hash(layer_data)
    config_data = as_json(
        {
            "architecture": architecture,
            "os": "linux",
            "config": {"User": "10001:10001", "Entrypoint": ["/usr/local/bin/malcolm-updater"]},
            "rootfs": {"type": "layers", "diff_ids": ["sha256:" + layer_digest]},
        }
    )

    config_name = content_hash(config_data) + ".json"
    layer_name = layer_digest + "/layer.tar"
    # The tag setup.py loads and starts: malcolm-updater:<VERSION>-local, VERSION beside scripts/.
    version = (Path(__file__).resolve().parents[1] / "VERSION").read_text().strip()
    manifest = [{"Config": config_name, "Layers": [layer_name], "RepoTags": [f"malcolm-updater:{version}-local"]}]
    with tarfile.open(output, "x") as archive:
        add(archive, config_name, config_data)
        add(archive, layer_name, layer_data)
        add(archive, "manifest.json", as_json(manifest))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    pack(args.binary, args.output)
