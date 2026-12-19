"""Operator decisions on sensors: enroll, approve download/installation, revoke, remove.

*Download & install* (``release-grant-install``) is the download approval plus a record that lets
auto_install sign the installation once the download is confirmed; revoking or a new download approval
ends it.

Decisions bind to the exact manifest shown in the UI. Approvals accept one sensor (``sensor``) or a
selection (``sensors``); each sensor is checked on its own and the result lists the ones skipped and
why (for example too little free disk space reported by the sensor). Enrollment changes are followed
by a firewall reconcile, so the allow-list always matches the enrolled sensors.
"""

import json
import time
import re

from transfer_guard import hold
import overview
from catalog import publish

menu = overview.menu


GIB = 1024**3


def requirements(mid, manifest):
    """Free space a Hedgehog needs for this release: ``download`` (state) and ``install`` (Docker), bytes.

    The install figure is the installer's own preflight estimate (application.runtime_requirement:
    max(8 GiB, 3x unpacked, 6x archive) plus a 10 GiB reserve), computed from the archive in the
    catalogue, so an approval is refused exactly when the installer would stop.
    """
    from application import Abort, runtime_requirement

    archive = menu.CATALOG / "releases" / mid / manifest["filename"]
    try:
        if not archive.is_file():
            raise OSError("archive not in the catalogue")
        estimate, reserve = runtime_requirement(archive, "hedgehog")
    except (Abort, OSError):
        estimate, reserve = max(8 * GIB, 6 * manifest["size"]), 10 * GIB  # archive not readable: archive-only estimate
    return dict(download=manifest["size"] + 5 * GIB, install=estimate + reserve)


def stack_problem(fp):
    """Reason to skip while the Hedgehog has never reported (still finishing joining) or reports that
    its stack is not running; None otherwise."""
    path = menu.HOST / "receipts" / (fp + ".agent.json")
    if not path.exists():
        return "the Hedgehog has not reported yet; it finishes joining when its updater agent runs"
    if menu.load(path).get("version", "") is None:
        return "the Hedgehog stack is not running; start it on the Hedgehog first"
    return None


def disk_problem(fp, mid, manifest, command, need=None):
    """Reason to skip when the sensor reported too little free space; None when fine or unknown."""
    report = (
        menu.load(menu.HOST / "receipts" / (fp + ".agent.json"))
        if (menu.HOST / "receipts" / (fp + ".agent.json")).exists()
        else {}
    )
    disk = report.get("disk") or {}
    need = need or requirements(mid, manifest)
    if (
        command in ("release-grant", "release-grant-install")
        and "state_free" in disk
        and disk["state_free"] < need["download"]
    ):
        return f"needs {need['download'] / GIB:.1f} GiB free for the download, has {disk['state_free'] / GIB:.1f} GiB"
    if command == "release-install" and "docker_free" in disk and disk["docker_free"] < need["install"]:
        return f"needs {need['install'] / GIB:.1f} GiB free for Docker images, has {disk['docker_free'] / GIB:.1f} GiB"
    return None


ENROLLMENT = ("sensor-preview", "sensor-enroll", "pending-approve", "pending-reject")
BULK = ("release-grant", "release-grant-install", "release-install", "sensor-revoke")
USER = "updater-admin"


def enrollment(command, item):
    """Preview, enroll, or approve or reject an announced request; enrolling updates the firewall."""
    import access
    import onboard

    if command == "sensor-preview":
        return onboard.preview(item["code"])
    if command == "pending-reject":
        return onboard.reject_pending(item["id"])
    if command == "sensor-enroll":
        result = onboard.approve(item["code"], item.get("allow_from") or None)
    else:
        result = onboard.approve_pending(item["id"], item.get("allow_from") or None)
    access.reconcile()
    return result


def bulk(command, item, decision):
    """One decision for several Hedgehogs; each that cannot take it is skipped with its reason."""
    done, skipped = [], []
    for name in item["sensors"][:1000]:
        try:
            action(command, dict(item, sensor=name, sensors=None), decision)
            done.append(name)
        except (ValueError, KeyError, OSError) as exc:
            skipped.append(dict(sensor=name, reason=str(exc) or type(exc).__name__))
    return dict(done=done, skipped=skipped)


def targets(releases, sensors):
    """The Hedgehog releases and, per Hedgehog, the manifest it is approved to download."""
    result = {}
    for name, cert in sensors.items():
        fp = menu.fingerprint(cert)
        path = menu.CATALOG / "approvals" / (fp + ".json")
        result[name] = menu.load(path)["manifest"] if path.exists() else ""
    return dict(releases={mid: m["version"] for mid, m in releases.items()}, sensors=result)


def set_address(cert, fp, address):
    """Set the address the firewall allows for a Hedgehog (NAT or a changed address)."""
    import access
    import ipaddress
    from agent_wire import encode

    path = menu.CATALOG / "agents" / (fp + ".json")
    record = menu.load(path) if path.exists() else {"sensor": cert.stem}
    record["address"] = str(ipaddress.IPv4Address(address))
    publish(path, encode(record))
    access.reconcile()
    return {"sensor": cert.stem, "address": record["address"]}


def withdraw(command, cert, fp):
    """Revoke a Hedgehog's approvals, or remove the Hedgehog. Files move to an archive, never deleted."""
    folder = menu.CATALOG / "installation-decisions"
    archive = menu.HOST / "private" / "revoked" / (str(time.time_ns()) + "-" + fp)
    with hold(menu.HOST / "receipts", fp, exclusive=True):
        archive.mkdir(parents=True, mode=0o700)
        paths = [menu.CATALOG / "approvals" / (fp + ".json")]
        paths.extend(
            p for p in folder.glob(fp + "-*") if re.fullmatch(fp + r"-[a-f0-9]{64}\.(?:job|json|auto\.json)", p.name)
        )
        started = menu.HOST / "receipts"
        if command == "sensor-remove":
            paths.extend([cert, cert.with_suffix(".json"), menu.CATALOG / "agents" / (fp + ".json")])
        for path in paths:
            if path.suffix == ".job":
                state = started / (path.stem + ".job.json")
                if state.exists() and menu.load(state).get("result") == "started":
                    # Keep the signed binding for a result from work already started.
                    continue
            if path.exists():
                path.replace(archive / path.name)
    if command == "sensor-remove":
        import access
        import groups

        groups.forget(fp)
        access.reconcile()
    return {"sensor": cert.stem}


def approve_download(command, hours, cert, fp, mid, decision):
    """Approve the download; with ``release-grant-install`` also the installation that follows."""
    if type(hours) is not int or not 1 <= hours <= 8760:
        raise ValueError("Approval duration: 1 to 8760 hours")
    if command == "release-grant-install" and not re.fullmatch(r"[a-f0-9]{32}", decision or ""):
        raise ValueError("Missing decision id")
    record = dict(manifest=mid, sensor=cert.stem, approved_by=USER, expires_unix=int(time.time()) + 3600 * hours)
    with hold(menu.HOST / "receipts", fp, exclusive=True):
        # One validity for both steps: the combined record carries the approval's expiry.
        for stale in (menu.CATALOG / "installation-decisions").glob(fp + "-*.auto.json"):
            stale.unlink()
        if command == "release-grant-install":
            from auto_install import signed_job, write

            # A job signed before this approval is not this approval's: its outcome does not end it.
            before = (signed_job(menu, fp, mid) or {}).get("id")
            write(menu, dict(decision=decision, sensor=cert.stem, fingerprint=fp, manifest=mid, approved_by=USER,
                             approved_unix=int(time.time()), expires_unix=record["expires_unix"], before=before))  # fmt: skip
        publish(menu.CATALOG / "approvals" / (fp + ".json"), json.dumps(record).encode())


def check_binding(sensor, fp, mid, manifest, grant):
    """The approval and the sender's receipt must name this Hedgehog and release; returns the binding."""
    binding = dict(manifest=mid, sensor=sensor, fingerprint=fp, sha256=manifest["sha256"])
    receipt = menu.load(menu.HOST / "receipts" / (fp + "-" + mid + ".json"))
    if grant["manifest"] != mid or grant["sensor"] != sensor or any(receipt.get(k) != v for k, v in binding.items()):
        raise ValueError("Receipt does not match approval")
    return binding


def approve_installation(cert, fp, mid, manifest):
    """Approve installing a downloaded, SHA-256-confirmed release: a signed job for a pull agent, else
    the decision file older sensors read."""
    grant = menu.load(menu.CATALOG / "approvals" / (fp + ".json"))
    binding = check_binding(cert.stem, fp, mid, manifest, grant)
    if (menu.CATALOG / "agents" / (fp + ".json")).is_file():
        from install_jobs import publish_job

        with hold(menu.HOST / "receipts", fp, exclusive=True):
            publish_job(menu, cert.stem, fp, mid, manifest, grant, USER)
        return
    dest = menu.CATALOG / "installation-decisions" / (fp + "-" + mid + ".json")
    if not dest.exists():
        publish(
            dest, json.dumps(dict(**binding, approved_unix=int(time.time()), installation_approved_by=USER)).encode()
        )


def action(command, item, decision=None):
    """Carry out one decision. ``decision`` is the id the bridge gives a combined approval, shared by
    all Hedgehogs of one selection."""
    if command in ENROLLMENT:
        return enrollment(command, item)
    if isinstance(item.get("sensors"), list) and command in BULK:
        return bulk(command, item, decision)
    releases = dict(menu.releases())
    sensors = {p.stem: p for p in (menu.HOST / "sensors").glob("*.pem")}
    if command == "targets":
        return targets(releases, sensors)
    if item["sensor"] not in sensors:
        raise ValueError("Unknown Hedgehog")
    cert = sensors[item["sensor"]]
    fp = menu.fingerprint(cert)
    if command == "sensor-address":
        return set_address(cert, fp, item["address"])
    if command in {"sensor-revoke", "sensor-remove"}:
        return withdraw(command, cert, fp)
    mid = item["manifest"]
    m = releases[mid]
    if m["product"] != "hedgehog":
        raise ValueError("Invalid target")
    problem = stack_problem(fp) or disk_problem(fp, mid, m, command)
    if problem:
        raise ValueError(problem)
    if command == "release-grant-install" and not (menu.CATALOG / "agents" / (fp + ".json")).is_file():
        # Older sensors without the pull agent cannot install automatically; the separate buttons still work.
        raise ValueError("this Hedgehog has no pull agent; use Approve download and Approve installation")
    if command in ("release-grant", "release-grant-install"):
        approve_download(command, item["hours"], cert, fp, mid, decision)
    elif command == "release-install":
        approve_installation(cert, fp, mid, m)
    return {}
