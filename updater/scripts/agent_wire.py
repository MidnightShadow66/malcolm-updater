"""Small, bounded messages shared by enrollment and the sensor installer."""

import hashlib
import json
import re
import struct
import subprocess
import tempfile
from pathlib import Path

DIGEST = re.compile(r"[a-f0-9]{64}\Z")
VERSION = re.compile(r"[0-9]{2}\.[0-9]{2}\.[0-9]+\Z")
BLOCK = 256 * 1024
MAX_ZIP = 64 * 1024**2


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def read_frame(stream, limit):
    header = stream.read(4)
    if len(header) != 4:
        raise ValueError("Incomplete frame header")
    size = struct.unpack(">I", header)[0]
    if size > limit:
        raise ValueError("Oversized frame")
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Incomplete frame")
    return data


def envelope(value, key):
    raw = encode(value)
    with tempfile.TemporaryDirectory() as name:
        path = Path(name) / "message"
        path.write_bytes(raw)
        sig = subprocess.check_output(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", key, "-in", path], timeout=10)
    return encode(dict(manifest_hex=raw.hex(), signature_hex=sig.hex()))


def unseal(data, public):
    """Verify an envelope against Malcolm's raw Ed25519 public key (hex); return (sha256, payload).

    Raises ValueError when the key or signature is malformed or the signature does not verify.
    """
    fields = json.loads(data)
    raw = bytes.fromhex(fields["manifest_hex"])
    signature = bytes.fromhex(fields["signature_hex"])
    if not DIGEST.fullmatch(public) or len(signature) != 64:
        raise ValueError("Invalid signing key or signature")
    with tempfile.TemporaryDirectory() as name:
        root = Path(name)
        (root / "key").write_bytes(bytes.fromhex("302a300506032b6570032100" + public))
        (root / "signature").write_bytes(signature)
        (root / "message").write_bytes(raw)
        verify = subprocess.run(
            [
                "openssl",
                "pkeyutl",
                "-verify",
                "-pubin",
                "-keyform",
                "DER",
                "-inkey",
                root / "key",
                "-rawin",
                "-in",
                root / "message",
                "-sigfile",
                root / "signature",
            ],
            stdout=subprocess.DEVNULL,
            timeout=10,
        )
    if verify.returncode:
        raise ValueError("Signature verification failed")
    return hashlib.sha256(raw).hexdigest(), json.loads(raw)
