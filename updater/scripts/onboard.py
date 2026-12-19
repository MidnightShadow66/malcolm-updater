"""Malcolm side of enrollment: preview and approve a registration code or an announced request.

Approving signs the sensor's certificate request, records the sensor with the source address the
firewall must allow (from the code, edited by the operator for NAT, or as observed for an announced
request), and publishes the enrollment response the sensor fetches with its request ID. Runs in the
management backend as the installation user; the firewall follows through access.reconcile().
"""

import hashlib
import ipaddress
import json
import sys

from agent_wire import encode
from catalog import publish
import enrollment_code
import setup

HOST = setup.STATE / "host"
PENDING = HOST / "receipts" / "pending"


def preview(code):
    """What the operator checks before enrolling: name, addresses, verification number, expiry."""
    request_id, _, item = enrollment_code.decode(code)
    return dict(
        id=request_id,
        sensor=item["sensor"],
        sensor_address=item.get("sensor_address", ""),
        verification=enrollment_code.verification(item["csr"]),
        expires=item["expires"],
        server=item["server"],
    )


def approve(code, allow_from=None):
    """Enroll from a pasted code. ``allow_from`` overrides the address in the code (NAT)."""
    request_id, _, item = enrollment_code.decode(code)
    address = allow_from or item.get("sensor_address")
    if not address:
        raise ValueError("This code has no Hedgehog address (0.6 Hedgehog): enter the address Malcolm sees")
    return _enroll(request_id, item, str(ipaddress.IPv4Address(address)))


def approve_pending(request_id, allow_from=None):
    """Enroll an announced request; the default address is the one the sender observed."""
    path = PENDING / (request_id + ".json")
    record = json.loads(path.read_text())
    raw = bytes.fromhex(record["raw_hex"])
    if hashlib.sha256(raw).hexdigest() != request_id:
        raise ValueError("Pending request does not match its ID")
    item = enrollment_code.check(json.loads(raw))
    result = _enroll(request_id, item, str(ipaddress.IPv4Address(allow_from or record["observed"])))
    path.unlink()
    return result


def reject_pending(request_id):
    if not all(c in "0123456789abcdef" for c in request_id) or len(request_id) != 64:
        raise ValueError("Invalid request ID")
    (PENDING / (request_id + ".json")).unlink(missing_ok=True)
    return {}


def pending():
    """Announced requests, newest first, for the Enrollment page."""
    items = []
    for path in PENDING.glob("*.json") if PENDING.is_dir() else []:
        record = json.loads(path.read_text())
        items.append(
            {k: record[k] for k in ("sensor", "observed", "claimed", "verification", "at")} | {"id": path.stem}
        )
    return sorted(items, key=lambda r: -r["at"])


def _enroll(request_id, item, address):
    if item["server"] != setup.os.uname().nodename:
        raise ValueError("Code is intended for another Malcolm host")
    sensor = item["sensor"]
    pki = HOST / "private"
    public = setup.ssl("pkey", "-in", pki / "release.key", "-pubout", "-outform", "DER")[-32:].hex()
    from settings_web import load as settings

    result = dict(
        sensor=sensor,
        server=item["server"],
        address=item["address"],
        signing=public,
        ca=(HOST / "tls/ca.pem").read_text(),
        cert=setup.enroll(pki, sensor, item["csr"].encode()),
        expires=item["expires"],
        ntp=settings()["ntp_for_sensors"],
    )
    der = setup.ssl("x509", "-outform", "DER", data=result["cert"].encode())
    fingerprint = hashlib.sha256(der).hexdigest()
    publish(HOST / "catalog/agents" / (fingerprint + ".json"), encode({"sensor": sensor, "address": address}))
    publish(HOST / "catalog/enrollment" / (request_id + ".json"), encode(result))
    return {"sensor": sensor, "address": address}


if __name__ == "__main__":
    # Trust profile for 'install.sh --join' (alias --enroll-profile): Malcolm's identity and the address sensors use.
    if len(sys.argv) != 3 or sys.argv[1] != "profile":
        raise SystemExit("Usage: onboard.py profile MALCOLM_ADDRESS")
    print(
        json.dumps(
            dict(
                server=setup.name(setup.os.uname().nodename),
                address=str(ipaddress.IPv4Address(sys.argv[2])),
                ca=(HOST / "tls/ca.pem").read_text(),
            )
        )
    )
