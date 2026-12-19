"""Registration codes and verification numbers, shared by sensor, sender and management backend.

A registration request is a small JSON record the sensor creates; its SHA-256 is the request ID the
sensor later uses to fetch its certificate. It travels either pasted (``HH2.`` + base64url) or, during
an open enrollment window, announced over TCP 8448. ``HH1.`` codes from 0.6.x are still accepted.

The verification number is derived from the public key inside the CSR, so the operator can confirm
that the key Malcolm signs is the key on the sensor they are logged in to (``malcolm-updater-sensor
code`` shows the same number). A name or an IP address can be claimed by anyone on the network; the
key cannot.
"""

import base64
import hashlib
import ipaddress
import json
import re
import subprocess
import time

FIELDS_V1 = {"sensor", "csr", "expires", "server", "address", "nonce"}
FIELDS_V2 = FIELDS_V1 | {"sensor_address"}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,99}")


def verification(csr_pem):
    """Eight digits from SHA-256 of the DER public key in the CSR, shown as '1234 · 5678'."""
    # -config /dev/null: the transfer container has no openssl.cnf, and 'openssl req' refuses to run
    # without one; requests announced during a join window are checked there.
    public = subprocess.run(
        ["openssl", "req", "-config", "/dev/null", "-pubkey", "-noout"],
        input=csr_pem.encode(),
        capture_output=True,
        check=True,
    ).stdout
    der = subprocess.run(
        ["openssl", "pkey", "-pubin", "-outform", "DER"], input=public, capture_output=True, check=True
    ).stdout
    number = int.from_bytes(hashlib.sha256(der).digest()[:4], "big") % 100_000_000
    digits = f"{number:08d}"
    return digits[:4] + " · " + digits[4:]


def encode(record):
    """Canonical bytes of a request; the request ID is their SHA-256."""
    return json.dumps(record, separators=(",", ":"), sort_keys=True).encode()


def check(item, now=None):
    """Validate a decoded request record (either version). Returns the record."""
    now = int(now or time.time())
    if set(item) not in (FIELDS_V1, FIELDS_V2):
        raise ValueError("Invalid registration record")
    for field in ("sensor", "server"):
        if not NAME.fullmatch(item[field]):
            raise ValueError(f"Invalid {field} name")
    ipaddress.IPv4Address(item["address"])
    if "sensor_address" in item:
        ipaddress.IPv4Address(item["sensor_address"])
    if not re.fullmatch(r"[a-f0-9]{32}", item["nonce"]):
        raise ValueError("Invalid registration nonce")
    if not (type(item["expires"]) is int and now < item["expires"] <= now + 86400):
        raise ValueError("Registration code expired or invalid")
    if not item["csr"].startswith("-----BEGIN CERTIFICATE REQUEST-----") or len(item["csr"]) > 4096:
        raise ValueError("Invalid certificate request")
    return item


def decode(code):
    """Pasted code → (request ID, raw bytes, record)."""
    code = code.strip()
    if not re.fullmatch(r"HH[12]\.[A-Za-z0-9_-]+=*", code) or len(code) > 4096:
        raise ValueError("Invalid Hedgehog registration code")
    raw = base64.b64decode(code[4:], altchars=b"-_", validate=True)
    return hashlib.sha256(raw).hexdigest(), raw, check(json.loads(raw))


def to_code(raw):
    return "HH2." + base64.urlsafe_b64encode(raw).decode()
