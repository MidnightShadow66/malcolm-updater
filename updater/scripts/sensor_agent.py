"""Hedgehog agent: enrollment, status reports and approved installations, pulled from Malcolm.

Runs as the Hedgehog installation user (systemd timer ``malcolm-updater-sensor``), so the Hedgehog
installer it starts runs as that user too; nothing here needs root. Enrollment is started once as
root by ``install.sh --join`` (alias ``--enroll-profile``) (it installs the units), after which the agent finishes it.
Time configuration from Malcolm is applied through the privileged helper.

Commands: ``enroll PROFILE`` (root, once), ``code`` (show the registration code), ``run`` (timer).
"""

import base64
import hashlib
import json
import ipaddress
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import time

from agent_wire import BLOCK, DIGEST, MAX_ZIP, VERSION, encode, read_frame, unseal

HERE = Path(__file__).resolve().parent
BASE = Path("/var/lib/malcolm-updater/client")
PRIVATE = BASE / "private"
ROOT = Path("/home/sensor/Malcolm")
TLS = BASE / "tls"
SETUP = [sys.executable, "-B", HERE / "setup.py", "--root", ROOT]
REGISTRATION = BASE / "registration.txt"
REMINDER = BASE / "registration-pending"  # world-readable flag for the login reminder; no secrets


def exchange(profile, value, limit=32768, *, enrolled=True, timeout=15):
    context = ssl.create_default_context(cadata=profile["ca"])
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    if enrolled:
        context.load_cert_chain(TLS / "sensor.pem", TLS / "sensor.key")
    with socket.create_connection((profile["address"], 8448), timeout=timeout) as tcp:
        with context.wrap_socket(tcp, server_hostname=profile["server"]) as connection:
            connection.settimeout(180)
            data = encode(value)
            connection.sendall(struct.pack(">I", len(data)) + data)
            with connection.makefile("rb") as stream:
                return read_frame(stream, limit)


def source_address(malcolm):
    """This sensor's IPv4 source address on the route to Malcolm (what Malcolm sees, unless NAT)."""
    route = json.loads(subprocess.check_output(["ip", "-4", "-j", "route", "get", malcolm]) or b"[]")
    return str(ipaddress.IPv4Address(route[0]["prefsrc"]))


def enroll(profile_path):
    """Create the key and registration request (root, once); print and store the registration code."""
    import enrollment_code
    import setup

    profile = json.loads(Path(profile_path).read_text())
    for field in ("server", "address"):
        setup.name(profile[field])
    ipaddress.IPv4Address(profile["address"])
    sensor = setup.name(socket.gethostname())
    if (ROOT / "config/updater-client.env").exists():
        raise ValueError("This sensor already has an updater configuration")
    ssl.create_default_context(cadata=profile["ca"])
    subprocess.run(SETUP, check=True, stdout=subprocess.DEVNULL)  # key, CSR, units, ownership
    request = dict(
        sensor=sensor,
        server=profile["server"],
        address=profile["address"],
        sensor_address=source_address(profile["address"]),
        csr=(BASE / (sensor + ".csr")).read_text(),
        nonce=secrets.token_hex(16),
        expires=int(time.time()) + 86400,
    )
    raw = encode(request)
    code = enrollment_code.to_code(raw)
    number = enrollment_code.verification(request["csr"])
    setup.write(
        PRIVATE / "enrollment.json",
        encode(dict(profile=profile, id=hashlib.sha256(raw).hexdigest(), raw=raw.hex())),
        0o600,
    )
    text = (
        f"Hedgehog:      {sensor}\nAddress:       {request['sensor_address']}\nVerification:  {number}\n"
        f"Expires:       {time.strftime('%Y-%m-%d %H:%M %Z', time.localtime(request['expires']))}\n\n"
        f"Registration code (paste into Malcolm → Hedgehogs → + Add Hedgehog):\n{code}\n"
    )
    setup.write(REGISTRATION, text.encode(), 0o600)
    setup.write(REMINDER, b"", 0o644)
    owner = ROOT.stat()
    for path in (PRIVATE / "enrollment.json", REGISTRATION, REMINDER):
        os.chown(path, owner.st_uid, owner.st_gid)
    install_helpers()
    subprocess.run(["systemctl", "enable", "--now", "malcolm-updater-sensor.timer"], check=True)
    print(text)


def install_helpers():
    """'malcolm-updater-sensor' command and a login reminder while enrollment is pending (root, once)."""
    command = Path("/usr/local/sbin/malcolm-updater-sensor")
    command.write_text(f"#!/bin/sh\nexec /usr/bin/python3 -B {HERE / 'sensor_agent.py'} \"$@\"\n")
    command.chmod(0o755)
    Path("/etc/profile.d/malcolm-updater.sh").write_text(
        f"[ -e {REMINDER} ] && echo 'Malcolm Updater: waiting to join Malcolm. Show the code: su -c \"malcolm-updater-sensor code\"'\n"
    )


def show_code():
    """Print the stored registration code and whether enrollment has finished."""
    if (ROOT / "config/updater-client.env").exists() and not (PRIVATE / "enrollment.json").exists():
        print("This Hedgehog has joined Malcolm.")
    if REGISTRATION.exists():
        print(REGISTRATION.read_text())
    else:
        print("No registration code on this sensor. Join Malcolm with install.sh --join PROFILE.")


def announce(data):
    """During an open enrollment window Malcolm lists this sensor as a pending request."""
    raw = bytes.fromhex(data["raw"])
    try:
        exchange(
            data["profile"],
            dict(operation="announce", request=base64.urlsafe_b64encode(raw).decode()),
            enrolled=False,
            timeout=5,
        )
    except ssl.SSLError as exc:
        # Reached Malcolm but TLS failed (for example a wrong trust profile): not the same as a closed window.
        print(f"Join request failed in TLS: {exc}", flush=True)
    except OSError:
        pass  # firewall closed (no window open): the operator can still paste the code
    except ValueError as exc:
        # Malcolm closed the connection without an answer; ask again in the next cycle instead of stopping.
        print(f"Join request not accepted by Malcolm: {exc}", flush=True)


def finish_enrollment():
    import setup

    pending = PRIVATE / "enrollment.json"
    if not pending.exists():
        return False
    data = json.loads(pending.read_text())
    profile = data["profile"]
    try:
        response = exchange(profile, dict(operation="enroll", id=data["id"]), enrolled=False, timeout=5)
    except OSError as exc:
        if isinstance(exc, ssl.SSLError):
            print(f"Enrollment request failed in TLS: {exc}", flush=True)
        response = b""
    if not response:
        if "raw" in data:
            announce(data)
        return False
    item = json.loads(response)
    if any(item[k] != profile[k] for k in ("ca", "server", "address")) or item["expires"] <= time.time():
        raise ValueError("Enrollment response does not match the trusted profile")
    response_path = PRIVATE / "response.json"
    setup.write(response_path, response, 0o600)
    try:
        # Resume idempotently if the previous setup wrote the configuration before failing.
        cfg = ROOT / "config/updater-client.env"
        subprocess.run(SETUP + ([] if cfg.exists() else ["--accept", response_path]), check=True)
    finally:
        response_path.unlink(missing_ok=True)
    if item.get("ntp"):
        setup.write(PRIVATE / "ntp.json", json.dumps(item["ntp"]).encode(), 0o600)
        keep_ntp()
    pending.unlink()
    REMINDER.unlink(missing_ok=True)
    return True


def download_zip(profile, job, version, destination):
    meta = job["zips"][version]
    if not DIGEST.fullmatch(meta["sha256"]) or not 0 < meta["size"] <= MAX_ZIP:
        raise ValueError("Invalid signed ZIP metadata")
    if (
        destination.exists()
        and destination.stat().st_size == meta["size"]
        and file_digest(destination) == meta["sha256"]
    ):
        return True
    destination.unlink(missing_ok=True)
    partial = destination.with_suffix(".part")
    size = partial.stat().st_size if partial.exists() else 0
    if size > meta["size"] or (size % BLOCK and size != meta["size"]):
        partial.unlink()
        size = 0
    with partial.open("ab") as out:
        while size < meta["size"]:
            data = exchange(
                profile,
                dict(
                    operation="install_zip",
                    manifest=job["manifest"],
                    id=job["id"],
                    version=version,
                    index=size // BLOCK,
                ),
                BLOCK,
            )
            if not data:
                return False
            if len(data) != min(BLOCK, meta["size"] - size):
                raise ValueError("Invalid ZIP block length")
            out.write(data)
            out.flush()
            size += len(data)
    if file_digest(partial) != meta["sha256"]:
        partial.unlink()
        raise ValueError("Installation ZIP checksum mismatch")
    partial.replace(destination)
    return True


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def install(profile, job, stage, archive, state_path):
    import setup

    if os.geteuid() != ROOT.stat().st_uid or os.geteuid() == 0:
        raise ValueError("Run the agent as the Hedgehog installation user")
    # Keep persistent ZIP checkpoints and the large verified archive separate.
    # A private copy is verified before it is handed to the existing installer.
    work = stage.parent / ("work-" + job["id"])
    if work.exists():
        raise ValueError(f"Installation workspace already exists: {work}")
    work.mkdir(mode=0o700)
    handed_off = False
    try:
        archive_name = f"malcolm-{job['target']}_hedgehog_images.tar.xz"
        subprocess.run(["cp", "--reflink=auto", "--", archive, work / archive_name], check=True)
        if file_digest(work / archive_name) != job["sha256"]:
            raise ValueError("Staged archive checksum mismatch")
        inventory = {archive_name: job["sha256"]}
        for version in (job["source"], job["target"]):
            filename = f"malcolm-{version}-docker_install.zip"
            shutil.copyfile(stage / filename, work / filename)
            inventory[filename] = job["zips"][version]["sha256"]
        (work / "SHA256SUMS").write_text("".join(f"{digest}  {name}\n" for name, digest in inventory.items()))
        # Persist an attempt before requesting the one-time start. A crash
        # can then be reported without repeating an uncertain installation.
        record = dict(id=job["id"], manifest=job["manifest"], result="failed")
        setup.write(state_path, encode(record), 0o600)
        if exchange(profile, dict(operation="install_start", id=job["id"], manifest=job["manifest"])) != b"start":
            state_path.unlink()
            return
        handed_off = True
        run_installer(
            [
                sys.executable,
                "-B",
                HERE / "application.py",
                "--target",
                "local",
                "--mode",
                "offline",
                "--profile",
                "hedgehog",
                "--malcolm-dir",
                ROOT,
                "--version",
                job["target"],
                "--integrity",
                "full",
                "--packages-dir",
                work,
                "--approved",
            ],
            record,
            state_path,
        )
        record["result"] = "installed"
        setup.write(state_path, encode(record), 0o600)
        print(f"Installed Hedgehog {job['target']}", flush=True)
        after_install(job, archive)
    finally:
        if handed_off:
            # Keep installer-generated backups and reports for recovery and audit.
            (work / archive_name).unlink(missing_ok=True)
            print(f"Installation reports and backups: {work}", flush=True)
        else:
            shutil.rmtree(work)


REQUIREMENT = re.compile(r"^(\S+): ([0-9.]+) GiB free, estimated requirement ([0-9.]+) GiB")


def failure_reason(lines):
    """Short reason for Malcolm's UI from the installer output: the storage figures or the STOP line."""
    stop = next((line[5:].strip() for line in reversed(lines) if line.startswith("STOP:")), "")
    need = next((m for line in reversed(lines) if (m := REQUIREMENT.match(line))), None)
    if need and float(need[2]) < float(need[3]):
        return f"Not enough free space at {need[1]}: needs {need[3]} GiB, has {need[2]} GiB"
    return (stop or "installer exited with an error")[:300]


def run_installer(command, record, state_path):
    """Run the installer, passing its output on to the journal; on failure record a short reason."""
    import setup

    lines = []
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace"
    ) as process:
        for line in process.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            lines = (lines + [line.rstrip("\n")])[-200:]
    if process.returncode:
        record["reason"] = failure_reason(lines)
        setup.write(state_path, encode(record), 0o600)
        raise subprocess.CalledProcessError(process.returncode, command)


def after_install(job, archive):
    """Retention and bookkeeping after a successful installation (settings come signed in the job).

    * Docker images of versions older than the previous one are removed; the previous version stays
      for rollback unless ``keep_previous`` is off. Images still used by containers are kept by Docker.
    * The downloaded archive is removed when ``drop_archive`` is on (checkpoint and receipt stay).
    * INSTALLED_VERSION of the download client is updated, so it never offers itself the same release.
    """
    keep = {job["target"]} | ({job["source"]} if job.get("keep_previous", True) else set())
    images = subprocess.run(
        ["docker", "image", "ls", "--format", "{{.Repository}}:{{.Tag}}"], capture_output=True, text=True, check=True
    ).stdout.split()
    old = [
        ref
        for ref in images
        if re.fullmatch(r"ghcr\.io/(?:idaholab|cisagov)/malcolm/[a-z0-9_-]+:[0-9]+\.[0-9]+\.[0-9]+", ref)
        and ref.rsplit(":", 1)[1] not in keep
    ]
    if old:
        subprocess.run(["docker", "image", "rm", *old], check=False)
        print(f"Removed {len(old)} images of older versions", flush=True)
    if job.get("drop_archive", True):
        archive.unlink(missing_ok=True)
    cfg = ROOT / "config/updater-client.env"
    text = re.sub(r"^INSTALLED_VERSION=.*$", "INSTALLED_VERSION=" + job["target"], cfg.read_text(), flags=re.M)
    import setup

    setup.write(cfg, text.encode(), 0o600)
    subprocess.run(SETUP, check=True)  # recreates the download client with the new version


def disk_report():
    """Free bytes where Docker keeps images and where downloads are staged."""
    report = {}
    try:
        root = subprocess.check_output(
            ["docker", "info", "--format", "{{.DockerRootDir}}"], text=True, timeout=20
        ).strip()
        report["docker_free"] = shutil.disk_usage(root).free
    except (OSError, subprocess.SubprocessError) as exc:
        # Malcolm then cannot check Docker space before an installation; say why.
        print(f"Docker free space unknown: {exc}", flush=True)
    report["state_free"] = shutil.disk_usage(BASE / "state" if (BASE / "state").exists() else BASE).free
    return report


def keep_ntp():
    """Keep the NTP servers Malcolm gave at joining in ntp.conf; rewrite the block if lost or outdated.

    Hedgehogs that joined before 0.7.12 have no ntp.json; their current managed block is kept up to
    date instead (this adds the ``tos minsane`` line, see ntp.block).
    """
    from ntp import block
    from privileges import priv_call

    try:
        status = priv_call("ntp-status")
        saved = PRIVATE / "ntp.json"
        servers = json.loads(saved.read_text()) if saved.exists() else status["servers"]
        if servers and status.get("block") != block(servers):
            priv_call("ntp-apply", servers=servers, replace=False, timeout=120)
            print("NTP block written: " + ", ".join(servers), flush=True)
    except (OSError, ValueError, KeyError) as exc:
        print(f"NTP not applied: {exc}", flush=True)


def cycle():
    import application as app
    import setup

    if (PRIVATE / "enrollment.json").exists() and not finish_enrollment():
        return
    config = ROOT / "config/updater-client.env"
    if not config.exists():
        return
    keep_ntp()
    values = dict(
        line.split("=", 1) for line in config.read_text().splitlines() if "=" in line and not line.startswith("#")
    )
    address, port = values["UPDATER_ADDRESS"].rsplit(":", 1)
    if port != "8448":
        raise ValueError("This enrollment profile uses TCP 8448")
    profile = dict(address=address, server=values["UPDATER_SERVER_NAME"], ca=(TLS / "ca.pem").read_text())
    public = values["SIGNING_PUBLIC_KEY_HEX"]
    result = PRIVATE / "install-result.json"
    if result.exists():
        saved = json.loads(result.read_text())
        response = exchange(profile, dict(operation="install_result", **saved))
        if response == b"ok":
            result.unlink()
        else:
            print("Previous installation result not acknowledged", flush=True)
    try:
        current = app.detect_current_version(ROOT)[0]
    except app.Abort:
        current = None  # stack not started yet, or stopped: Malcolm blocks download and installation
    stopped = PRIVATE / "stack-stopped"
    if (current is None) != stopped.exists():
        # One journal line per change instead of one per cycle.
        print(
            "Hedgehog stack not running; version unknown" if current is None else "Hedgehog stack running", flush=True
        )
        stopped.touch() if current is None else stopped.unlink()
    status = dict(operation="agent_status", version=current, disk=disk_report(), clock=time.time())
    if exchange(profile, status) != b"ok" or current is None:
        return
    raw = exchange(profile, dict(operation="install_job"))
    if not raw:
        return
    _, job = unseal(raw, public)
    fp = hashlib.sha256(setup.ssl("x509", "-in", TLS / "sensor.pem", "-outform", "DER")).hexdigest()
    if (
        job["fingerprint"] != fp
        or job["sensor"] != socket.gethostname()
        or job["source"] != current
        or not VERSION.fullmatch(job["target"])
        or not DIGEST.fullmatch(job["manifest"])
        or not re.fullmatch(r"[a-f0-9]{32}", job["id"])
        or not DIGEST.fullmatch(job["sha256"])
        or job["expires"] <= time.time()
        or app.version_key(job["target"]) <= app.version_key(current)
    ):
        raise ValueError("Signed install job does not apply to this sensor")
    archive_dir = BASE / "state" / job["manifest"]
    mid, manifest = unseal((archive_dir / "envelope.json").read_bytes(), public)
    if (
        mid != job["manifest"]
        or manifest["product"] != "hedgehog"
        or manifest["sha256"] != job["sha256"]
        or manifest["version"] != job["target"]
        or not re.fullmatch(r"hedgehog_[A-Za-z0-9_.-]+_images\.tar\.xz", manifest["filename"])
    ):
        raise ValueError("Local archive manifest does not match the approved job")
    archive = archive_dir / manifest["filename"]
    if not archive.is_file() or archive.stat().st_size != manifest["size"]:
        raise ValueError("Verified archive is unavailable")
    stage = BASE / "install" / job["id"]
    stage.mkdir(mode=0o700, parents=True, exist_ok=True)
    for version in (current, job["target"]):
        if not download_zip(profile, job, version, stage / f"malcolm-{version}-docker_install.zip"):
            return
    install(profile, job, stage, archive, result)


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) == 3 and sys.argv[1] == "enroll":
        if os.geteuid() != 0:
            raise SystemExit("Joining is started once as root: install.sh --join PROFILE")
        enroll(sys.argv[2])
    elif sys.argv[1:] == ["code"]:
        show_code()
    elif sys.argv[1:] == ["run"]:
        if os.geteuid() == 0:
            raise SystemExit("The agent runs as the Hedgehog installation user (malcolm-updater-sensor.service)")
        cycle()
    else:
        raise SystemExit("Expected: enroll PROFILE | code | run")
