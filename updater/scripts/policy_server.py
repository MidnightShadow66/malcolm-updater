"""Malcolm's sender for Hedgehog transfers (TCP 8448, framed mTLS), compatible with the Rust client.

Runs in the ``malcolm-updater-1`` container as the installation user, in the host network, with the
catalog mounted read-only (/data) and receipts writable (/receipts). Besides serving approved
releases it records what sensors report (version, real source address, free disk space, clock),
accepts announcements during an open enrollment window, and enforces each sensor's windows and caps
(transfer_policy) within Malcolm's uplink share (settings.json), sharing it fairly between transfers.
"""

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from agent_wire import BLOCK, VERSION, read_frame
import transfer_policy as policy
from transfer_guard import hold
import enrollment_code

ROOT = Path(os.environ.get("UPDATER_DATA", "/data"))
RECEIPTS = Path(os.environ.get("UPDATER_RECEIPTS", "/receipts"))
DIGEST = re.compile("[a-f0-9]{64}")
# Connections are cheap (polls, reports); transfers are limited separately by settings "max_transfers".
SLOTS = threading.BoundedSemaphore(256)
ACTIVE = set()
LOCK = threading.Lock()
DEFAULTS = dict(timezone="UTC", share_pct=50, link_kbit=0, max_transfers=32)
TCP_CONGESTION = getattr(socket, "TCP_CONGESTION", 13)
LP_REFUSED = threading.Event()  # TCP-LP refusal is logged once per process
# Protocol 2 (0.7.17), agreed through TLS ALPN: several requests per connection, and every reply starts with
# a kind byte, DATA or PAUSE. Clients without it (0.7.16 and older, the Python agent) keep one request per
# connection and the bare replies, including the empty reply for "not now".
ALPN = "malcolm-updater/2"
DATA, PAUSE = b"\x00", b"\x01"
IDLE_SECONDS = 20  # a protocol-2 connection without a new request for this long is closed
BUSY_SECONDS, OWN_BUSY_SECONDS, LIMIT_SECONDS, MAX_WAIT = 60, 5, 900, 3600
CONN = threading.local()  # this connection's state; one thread serves one connection


def cached_json(path, default):
    """Small JSON files re-read only when they change (settings, profiles, policies)."""
    try:
        stamp = path.stat().st_mtime_ns
    except FileNotFoundError:
        return default
    key = str(path)
    with LOCK:
        hit = cached_json.cache.get(key)
        if hit and hit[0] == stamp:
            return hit[1]
    value = json.loads(limited(path, 65536))
    with LOCK:
        cached_json.cache[key] = (stamp, value)
    return value


cached_json.cache = {}


def settings():
    return dict(DEFAULTS, **cached_json(ROOT / "settings.json", {}))


def sensor_policy(fp):
    """Effective policy for a sensor (profile reference, custom, or 0.6 schema)."""
    profiles = {policy.profile_name(p): cached_json(p, None) for p in (ROOT / "profiles").glob("*.json")}
    stored = cached_json(ROOT / "policies" / (fp + ".json"), None)
    return policy.effective(stored, {k: v for k, v in profiles.items() if v})


def capacity_kbit(fp, pol):
    """Set capacity wins; otherwise the measured estimate (0 when unknown)."""
    if pol["capacity_kbit"]:
        return pol["capacity_kbit"]
    return cached_json(RECEIPTS / (fp + ".capacity.json"), {}).get("kbit", 0)


def admit(fp):
    """Register a transfer for ``fp``; False when it already has one or all slots are taken.

    settings() takes LOCK itself (cached_json), and LOCK is not reentrant, so it is read before LOCK
    is held. 0.7.0-0.7.7 called it inside, which deadlocked the sender on the first chunk request
    as soon as settings.json existed.
    """
    slots = settings()["max_transfers"]
    with LOCK:
        if fp in ACTIVE or len(ACTIVE) >= slots:
            return False
        ACTIVE.add(fp)
    return True


def pace_kbit(fp, pol, window):
    """Rate for this transfer now: the sensor window's limit and a fair share of Malcolm's uplink."""
    cfg = settings()
    rates = [policy.rate_kbit(window[1], capacity_kbit(fp, pol))] if window else []
    if cfg["link_kbit"] and cfg["share_pct"]:
        with LOCK:
            active = max(1, len(ACTIVE))
        rates.append(max(64, cfg["link_kbit"] * cfg["share_pct"] // 100 // active))
    rates = [r for r in rates if r]
    return min(rates) if rates else 0


def low_priority(sock, pol):
    """Let other traffic go first: TCP-LP congestion control and DSCP CS1, where the kernel allows."""
    if not pol.get("yield_traffic", True):
        return
    for level, option, value in ((socket.IPPROTO_TCP, TCP_CONGESTION, b"lp"), (socket.IPPROTO_IP, socket.IP_TOS, 0x20)):
        if option == socket.IP_TOS and not pol.get("dscp", True):
            continue
        try:
            sock.setsockopt(level, option, value)
        except OSError as exc:
            # Module not loaded or "lp" not allowed (the installer arranges both on Malcolm): the connection
            # keeps the default algorithm and the rate limits still apply. Said once, not per connection.
            if option == TCP_CONGESTION and not LP_REFUSED.is_set():
                LP_REFUSED.set()
                log("tcp_lp_unavailable", error=str(exc), fallback="default congestion control")


def measure(fp, size, seconds, applied_kbit):
    """Keep a capacity estimate from chunks that ran slower than their pacing allowed (link-bound)."""
    if seconds <= 0.2:
        return
    kbit = int(size * 8 / 1000 / seconds)
    if applied_kbit and kbit >= applied_kbit * 0.9:
        return  # limited by our own pacing, says nothing about the link
    from catalog import publish

    path = RECEIPTS / (fp + ".capacity.json")
    old = cached_json(path, {})
    samples = (old.get("samples", []) + [kbit])[-50:]
    estimate = sorted(samples)[int(len(samples) * 0.9) - 1 if len(samples) > 1 else 0]
    publish(path, json.dumps(dict(kbit=estimate, samples=samples, at=int(time.time()))).encode())


def log(event, **data):
    print(
        json.dumps(
            dict(event=event, data=data, time=dt.datetime.now(dt.timezone.utc).isoformat()), separators=(",", ":")
        ),
        flush=True,
    )


def limited(path, maximum):
    with path.open("rb") as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("oversized file")
    return data


def begin(sock, size):
    """Header of a data reply of ``size`` bytes; protocol 2 adds the kind byte."""
    if CONN.v2:
        sock.sendall(struct.pack(">I", size + 1) + DATA)
    else:
        sock.sendall(struct.pack(">I", size))


def frame(sock, data):
    begin(sock, len(data))
    sock.sendall(data)


def pause(sock, reason, seconds):
    """Not now: the window is closed, a limit is reached or no transfer slot is free.

    A protocol-2 client gets the reason and when to ask again, and waits without counting an error. Older
    clients get the empty reply they know.
    """
    if not CONN.v2:
        return frame(sock, b"")
    body = json.dumps(dict(reason=reason, retry_after=max(1, min(int(seconds), MAX_WAIT)))).encode()
    sock.sendall(struct.pack(">I", len(body) + 1) + PAUSE + body)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def verified(mid, folder):
    envelope = limited(folder / "envelope.json", 8 << 20)
    fields = json.loads(envelope)
    raw = bytes.fromhex(fields["manifest_hex"])
    if digest(raw) != mid:
        raise ValueError("manifest ID mismatch")
    # The stable manifest ID pins the exact verified bytes, including all chunk hashes.
    signature = bytes.fromhex(fields["signature_hex"])
    cachekey = (mid, signature)
    with LOCK:
        if cachekey in verified.cache:
            return envelope, verified.cache[cachekey]
    key = bytes.fromhex(os.environ["SIGNING_PUBLIC_KEY_HEX"])
    if len(key) != 32 or len(signature) != 64:
        raise ValueError("invalid key or signature")
    with tempfile.TemporaryDirectory(dir=RECEIPTS) as tmp:
        path = Path(tmp)
        (path / "key").write_bytes(bytes.fromhex("302a300506032b6570032100") + key)
        (path / "sig").write_bytes(signature)
        (path / "manifest").write_bytes(raw)
        subprocess.run(
            [
                "/usr/bin/openssl",
                "pkeyutl",
                "-verify",
                "-pubin",
                "-keyform",
                "DER",
                "-inkey",
                str(path / "key"),
                "-rawin",
                "-in",
                str(path / "manifest"),
                "-sigfile",
                str(path / "sig"),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    m = json.loads(raw)
    target = (
        m["schema"] == 1
        and m["product"] == "hedgehog"
        and re.fullmatch(r"hedgehog_[A-Za-z0-9_.-]+_images\.tar\.xz", m["filename"])
    )
    if not (
        target
        and 65536 <= m["chunk_bytes"] <= 4194304
        and 0 < m["size"] <= 128 * 1024**3
        and len(m["chunks"]) == (m["size"] + m["chunk_bytes"] - 1) // m["chunk_bytes"]
        and DIGEST.fullmatch(m["sha256"])
        and all(DIGEST.fullmatch(s) for s in m["chunks"])
    ):
        raise ValueError("invalid manifest")
    with LOCK:
        if len(verified.cache) >= 8:
            verified.cache.clear()
        verified.cache[cachekey] = m
    return envelope, m


verified.cache = {}


def serve(sock):
    """Answer requests on one connection: one, or on protocol 2 until the client closes or stays idle."""
    CONN.v2, CONN.slot, CONN.locks = sock.selected_alpn_protocol() == ALPN, None, contextlib.ExitStack()
    CONN.cut = False  # a reply was broken off: the client cannot read on, so the connection ends
    try:
        with CONN.locks, sock.makefile("rb") as reader:
            while True:
                try:
                    raw = read_frame(reader, 1024)
                except (ValueError, TimeoutError) as exc:
                    if CONN.v2 and (isinstance(exc, TimeoutError) or str(exc) == "Incomplete frame header"):
                        return  # closed or idle between requests: the normal end of a protocol-2 connection
                    raise
                answer(sock, json.loads(raw))
                if not CONN.v2 or CONN.cut:
                    return
    finally:
        if CONN.slot:
            with LOCK:
                ACTIVE.discard(CONN.slot)


def answer(sock, req):
    peer = sock.getpeercert(binary_form=True)
    if set(req) == {"operation", "id"} and req["operation"] == "enroll":
        if not DIGEST.fullmatch(req["id"]):
            raise ValueError("Invalid enrollment ID")
        path = ROOT / "enrollment" / (req["id"] + ".json")
        data = limited(path, 16384) if path.is_file() else b""
        return frame(sock, data if data and json.loads(data)["expires"] > time.time() else b"")
    if set(req) == {"operation", "request"} and req["operation"] == "announce":
        return announce(sock, req["request"])
    if not peer:
        return
    fp = digest(peer)
    if req.get("operation") == "agent_status":
        return agent_status(sock, fp, req)
    if req.get("operation") == "install_result" and DIGEST.fullmatch(req.get("manifest", "")):
        return serve_install(sock, fp, req, None, req["manifest"])
    if "channel" in req:
        return frame(sock, b"")
    folder = ROOT / "releases"
    approval = ROOT / "approvals" / (fp + ".json")
    if not approval.exists():
        log("sensor_not_authorized", fingerprint=fp)
        return frame(sock, b"")
    grant = json.loads(limited(approval, 4096))
    if time.time() >= grant["expires_unix"]:
        return frame(sock, b"")
    mid = grant["manifest"]
    if not DIGEST.fullmatch(mid) or not grant["approved_by"] or not grant["sensor"]:
        raise ValueError("invalid grant")
    if req == {"operation": "poll"} and (RECEIPTS / f"{fp}-{mid}.installed.json").exists():
        return frame(sock, b"")  # installed: stop offering, so a removed archive is never fetched again
    # Shared manifest lock: cache cleanup cannot delete an archive while it is served.
    with hold(RECEIPTS, mid):
        serve_approved(sock, fp, req, folder, grant, mid)


def announce(sock, encoded):
    """A sensor asks to be enrolled while the operator has an enrollment window open.

    Only accepted from the window's networks and stored as a pending request with the address seen
    here; nothing is signed until the operator compares the verification number and approves.
    """
    import base64
    import ipaddress

    window = cached_json(ROOT / "enrollment-window.json", {})
    address = sock.getpeername()[0]
    if time.time() >= window.get("expires_unix", 0) or not any(
        ipaddress.IPv4Address(address) in ipaddress.IPv4Network(n) for n in window.get("networks", [])
    ):
        return frame(sock, b"")
    raw = base64.b64decode(encoded, altchars=b"-_", validate=True)
    if len(raw) > 4096:
        raise ValueError("Oversized announcement")
    item = enrollment_code.check(json.loads(raw))
    request_id = digest(raw)
    folder = RECEIPTS / "pending"
    folder.mkdir(mode=0o755, exist_ok=True)
    path = folder / (request_id + ".json")
    with LOCK:
        if not path.exists():
            if len(list(folder.glob("*.json"))) >= 50:
                return frame(sock, b"")
            from catalog import publish

            record = dict(
                raw_hex=raw.hex(),
                sensor=item["sensor"],
                observed=address,
                claimed=item.get("sensor_address", ""),
                verification=enrollment_code.verification(item["csr"]),
                at=int(time.time()),
            )
            publish(path, json.dumps(record).encode())
            log("enrollment_announced", sensor=item["sensor"], address=address)
    return frame(sock, b"pending")


def agent_status(sock, fp, req):
    """Record what an enrolled sensor reports, plus the address it connects from."""
    from catalog import publish

    if not (ROOT / "agents" / (fp + ".json")).exists():
        return frame(sock, b"")
    # version is None while the Hedgehog stack is not running (agent 0.7.14 and later).
    version = req.get("version", "")
    if not set(req) <= {"operation", "version", "disk", "clock"} or not (version is None or VERSION.fullmatch(version)):
        raise ValueError("Invalid observed version")
    record = dict(version=req["version"], at=int(time.time()), address=sock.getpeername()[0])
    disk = req.get("disk") or {}
    if isinstance(disk, dict):
        record["disk"] = {k: v for k, v in disk.items() if k in ("docker_free", "state_free") and type(v) is int}
    if type(req.get("clock")) in (int, float):
        record["clock_offset"] = round(req["clock"] - time.time(), 1)
    publish(RECEIPTS / (fp + ".agent.json"), json.dumps(record).encode())
    return frame(sock, b"ok")


def serve_approved(sock, fp, req, folder, grant, mid):
    env, m = verified(mid, folder / mid)
    if req.get("operation") in {"install_job", "install_zip", "install_start", "install_result"}:
        return serve_install(sock, fp, req, grant, mid)
    if req == {"operation": "poll"}:
        return frame(sock, env)
    if req.get("manifest") != mid:
        raise ValueError("release not approved")
    if set(req) == {"operation", "manifest", "chunks"} and req["operation"] == "progress":
        chunks = req["chunks"]
        if type(chunks) is not int or not 0 <= chunks <= len(m["chunks"]):
            raise ValueError("invalid checkpoint")
        from catalog import publish

        progress = dict(done=min(m["size"], chunks * m["chunk_bytes"]), total=m["size"], at=int(time.time()))
        publish(RECEIPTS / (fp + "-" + mid + ".progress.json"), json.dumps(progress).encode())
        return frame(sock, b"ok")
    if req == dict(operation="staged", manifest=mid, sha256=m["sha256"]):
        record = dict(
            manifest=mid, sha256=m["sha256"], fingerprint=fp, sensor=grant["sensor"], reported_unix=int(time.time())
        )
        from catalog import publish

        path = RECEIPTS / (fp + "-" + mid + ".json")
        binding = ("manifest", "sha256", "fingerprint", "sensor")
        try:
            current = json.loads(limited(path, 4096)) if path.is_file() and not path.is_symlink() else {}
        except (OSError, ValueError):
            current = {}
        # Sensors re-report a staged archive while approved; keep the first valid receipt unchanged.
        if not isinstance(current, dict) or any(current.get(k) != record[k] for k in binding):
            publish(path, json.dumps(record).encode())
            log("sensor_staged", **record)
        return frame(sock, b"staged")
    if set(req) != {"operation", "manifest", "index"} or req["operation"] != "chunk":
        raise ValueError("unknown operation")
    i = req["index"]
    if type(i) is not int or not 0 <= i < len(m["chunks"]):
        raise ValueError("invalid index")
    if CONN.slot != fp:
        # The transfer slot and the sensor's lock are taken at the first chunk and kept until the connection
        # closes (serve), so no other transfer takes the slot between two chunks of this one.
        if not admit(fp):
            with LOCK:
                own = fp in ACTIVE  # its previous connection is still closing: ask again soon
            return pause(sock, "busy", OWN_BUSY_SECONDS if own else BUSY_SECONDS)
        CONN.slot = fp
        CONN.locks.enter_context(hold(RECEIPTS, 'sensor-' + fp, exclusive=True, nonblocking=True))
    send_chunk(sock, fp, folder, grant, mid, m, i)


def serve_install(sock, fp, req, grant, mid):
    from catalog import publish

    path = ROOT / "installation-decisions" / f"{fp}-{mid}.job"
    if not path.is_file() or not (ROOT / "agents" / (fp + ".json")).is_file():
        return frame(sock, b"")
    raw = limited(path, 32768)
    job = json.loads(bytes.fromhex(json.loads(raw)["manifest_hex"]))
    if job["fingerprint"] != fp or job["manifest"] != mid or (grant is not None and job["sensor"] != grant["sensor"]):
        return frame(sock, b"")
    operation = req["operation"]
    state = RECEIPTS / (fp + "-" + mid + ".job.json")
    with hold(RECEIPTS, fp, exclusive=True):
        prior = json.loads(limited(state, 4096)) if state.exists() else {}
        started = prior.get("id") == job["id"]
        if operation == "install_result":
            if started and req.get("id") == job["id"] and req.get("result") in {"installed", "failed"}:
                result = req["result"]
                if prior.get("result") not in {"started", result}:
                    return frame(sock, b"")
                if result == "installed":
                    record = dict(
                        sensor=job["sensor"],
                        fingerprint=fp,
                        manifest=mid,
                        sha256=job["sha256"],
                        version=job["target"],
                        installed_unix=int(time.time()),
                    )
                    publish(RECEIPTS / (fp + "-" + mid + ".installed.json"), json.dumps(record).encode())
                outcome = dict(id=job["id"], result=result)
                if result == "failed" and isinstance(req.get("reason"), str):
                    # Shown in the UI; the agent sends it from 0.7.10. Printable text only.
                    outcome["reason"] = "".join(c for c in req["reason"][:300] if c.isprintable())
                publish(state, json.dumps(outcome).encode())
                return frame(sock, b"ok")
            return frame(sock, b"")
        approval = ROOT / "approvals" / (fp + ".json")
        if (
            not approval.is_file()
            or json.loads(limited(approval, 4096)) != grant
            or not path.is_file()
            or limited(path, 32768) != raw
        ):
            return frame(sock, b"")
        if started or time.time() >= job["expires"]:
            return frame(sock, b"")
        if operation == "install_job":
            return frame(sock, raw)
        if req.get("id") != job["id"]:
            return frame(sock, b"")
        if operation == "install_start":
            pol = sensor_policy(fp)
            if not policy.active_window(pol, "install", policy.local_now(settings()["timezone"])):
                return frame(sock, b"")  # outside every install window: the agent asks again later
            publish(state, json.dumps(dict(id=job["id"], result="started")).encode())
            return frame(sock, b"start")
        version, index = req.get("version"), req.get("index")
        asset = job["zips"].get(version)
        if not asset or type(index) is not int or not 0 <= index * BLOCK < asset["size"]:
            return frame(sock, b"")
        length = min(BLOCK, asset["size"] - index * BLOCK)
        pol = sensor_policy(fp)
        now = policy.local_now(settings()["timezone"])
        if not policy.reserve(RECEIPTS / "transfer.sqlite3", fp, pol, length, now):
            return frame(sock, b"")
        kbit = pace_kbit(fp, pol, policy.active_window(pol, "download", now))
        low_priority(sock, pol)
        with (ROOT / "install-assets" / asset["sha256"]).open("rb") as stream:
            stream.seek(index * BLOCK)
            data = stream.read(length)
        if len(data) != length:
            raise ValueError("Incomplete installation asset")
        begin(sock, length)
        started_at = time.monotonic()
        for offset in range(0, length, 8192):
            end = min(offset + 8192, length)
            if kbit:
                delay = end * 8 / (1000 * kbit) - (time.monotonic() - started_at)
                if delay > 0:
                    time.sleep(delay)
            if time.time() >= job["expires"]:
                return
            sock.sendall(data[offset:end])


PROGRESS_AT = {}  # fingerprint -> monotonic time of the last progress.json write


def record_progress(fp, mid, m, i):
    """Progress for the UI from the chunks served (the sensor's client does not report checkpoints).

    The client requests chunks in order and only after verifying the previous one, so chunk ``i``
    served means about ``i + 1`` chunks transferred. Written at most every 5 seconds and for the last
    chunk, instead of after each of the thousands of chunks.
    """
    now = time.monotonic()
    last = i + 1 == len(m["chunks"])
    with LOCK:
        if not last and now - PROGRESS_AT.get(fp, 0) < 5:
            return
        PROGRESS_AT[fp] = now
    from catalog import publish

    done = min(m["size"], (i + 1) * m["chunk_bytes"])
    progress = dict(done=done, total=m["size"], at=int(time.time()))
    publish(RECEIPTS / (fp + "-" + mid + ".progress.json"), json.dumps(progress).encode())


def block_bytes(kbit):
    """Bytes per paced send: 8 KiB, or about 2 s of data at low rates, so the client's 20 s read timeout
    never runs out between blocks (below about 3.3 kbit/s an 8 KiB block took longer than that)."""
    return 8192 if not kbit else max(512, min(8192, kbit * 250))


def send_chunk(sock, fp, folder, grant, mid, m, i):
    from catalog import publish

    marker = RECEIPTS / (fp + '-' + mid + '.transfer.json')
    try:
        pol = sensor_policy(fp)
        now = policy.local_now(settings()["timezone"])
        window = policy.active_window(pol, "download", now)
        if not window:  # paused until a download window opens; resumes from the checkpoint
            opens = policy.next_window_start(pol, "download", now)
            return pause(sock, "window", (opens - now).total_seconds() if opens else MAX_WAIT)
        size = min(m["chunk_bytes"], m["size"] - i * m["chunk_bytes"])
        with (folder / mid / m["filename"]).open("rb") as stream:
            if os.fstat(stream.fileno()).st_size != m["size"]:
                raise ValueError("archive size mismatch")
            stream.seek(i * m["chunk_bytes"])
            chunk = stream.read(size)
        if digest(chunk) != m["chunks"][i]:
            raise ValueError("catalog chunk failed integrity check")
        if not policy.reserve(RECEIPTS / "transfer.sqlite3", fp, pol, size, now, window):
            return pause(sock, "limit", LIMIT_SECONDS)
        low_priority(sock, pol)
        publish(
            marker,
            json.dumps(
                dict(sensor=grant['sensor'], manifest=mid, index=i, bytes=size, started_unix=int(time.time()))
            ).encode(),
        )
        begin(sock, size)
        started = time.monotonic()
        offset, recheck = 0, 0
        while offset < size:
            if offset >= recheck:  # re-evaluate the fair share as transfers start and finish
                kbit, recheck = pace_kbit(fp, pol, window), recheck + 262144
            block = chunk[offset : offset + block_bytes(kbit)]
            if kbit:
                delay = (offset + len(block)) * 8 / (1000 * kbit) - (time.monotonic() - started)
                if delay > 0:
                    time.sleep(delay)
            if time.time() >= grant["expires_unix"]:
                CONN.cut = True  # approval expired mid-chunk; the client resumes from its checkpoint
                return
            sock.sendall(block)
            offset += len(block)
        measure(fp, size, time.monotonic() - started, kbit)
        log("chunk_served", sensor=grant["sensor"], manifest=mid, index=i, bytes=size)
        record_progress(fp, mid, m, i)
    finally:
        marker.unlink(missing_ok=True)


def main():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    # Enroll and announce work without a client certificate; answer() requires one for everything else.
    ctx.verify_mode = ssl.CERT_OPTIONAL
    ctx.load_verify_locations(os.environ["TLS_CA"])
    ctx.load_cert_chain(os.environ["TLS_CERT"], os.environ["TLS_KEY"])
    ctx.set_alpn_protocols([ALPN])  # clients that offer nothing (or something else) get protocol 1

    def worker(raw):
        try:
            with raw, ctx.wrap_socket(raw, server_side=True) as sock:
                serve(sock)
        except Exception as exc:
            log("request_failed", error=str(exc), type=type(exc).__name__)
        finally:
            SLOTS.release()

    address, port = os.environ["UPDATER_LISTEN"].rsplit(":", 1)
    with socket.create_server((address, int(port))) as listener:
        log("host_listening", address=os.environ["UPDATER_LISTEN"])
        while True:
            raw, _ = listener.accept()
            raw.settimeout(IDLE_SECONDS)  # per socket operation; also the idle limit between requests
            if SLOTS.acquire(blocking=False):
                threading.Thread(target=worker, args=(raw,), daemon=True).start()
            else:
                raw.close()


if __name__ == "__main__":
    main()
