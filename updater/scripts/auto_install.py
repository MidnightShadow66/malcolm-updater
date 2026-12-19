"""Automatic installation after a combined *Download & install* approval.

The approval writes ``catalog/installation-decisions/<fp>-<mid>.auto.json`` next to the ordinary download
approval, with the same expiry. Once a minute the management backend calls ``step()``. For each valid
record whose download is confirmed (the sender's receipt) and whose Hedgehog is inside its install window,
it checks the free Docker space and signs the installation job with the same checks as *Approve
installation*. A job is never signed before the receipt exists, and once a job signed during this approval
(automatically or by an administrator) has an outcome, nothing is signed again automatically. The record
names the job that existed when the approval was given (``before``), so this holds after a crash or a
restart too: all state is in these files.
"""

import json
import re
import subprocess
import time

from catalog import publish
from transfer_guard import hold
import transfer_policy

NAME = re.compile(r"(?P<fp>[a-f0-9]{64})-(?P<mid>[a-f0-9]{64})\.auto\.json")


def record_path(menu, fp, mid):
    return menu.CATALOG / "installation-decisions" / f"{fp}-{mid}.auto.json"


def write(menu, record):
    publish(record_path(menu, record["fingerprint"], record["manifest"]), json.dumps(record).encode())


def current(menu, fp):
    """The combined approval in force for this Hedgehog, or None.

    It counts only while it belongs to the present download approval (same release and expiry) and has
    not expired; a later *Approve download* or a revocation therefore ends it.
    """
    approval = menu.CATALOG / "approvals" / (fp + ".json")
    if not approval.is_file():
        return None
    grant = menu.load(approval)
    path = record_path(menu, fp, grant["manifest"])
    if not path.is_file():
        return None
    record = menu.load(path)
    if (
        record["fingerprint"] != fp
        or record["manifest"] != grant["manifest"]
        or record["expires_unix"] != grant["expires_unix"]
        or time.time() >= record["expires_unix"]
    ):
        return None
    return record


def signed_job(menu, fp, mid):
    """The installation job signed for this Hedgehog and release, or None."""
    path = menu.CATALOG / "installation-decisions" / f"{fp}-{mid}.job"
    return json.loads(bytes.fromhex(menu.load(path)["manifest_hex"])) if path.is_file() else None


def in_install_window(menu, fp):
    from settings_web import load, profiles

    stored = menu.CATALOG / "policies" / (fp + ".json")
    policy = transfer_policy.effective(menu.load(stored) if stored.exists() else None, profiles())
    return transfer_policy.active_window(policy, "install", transfer_policy.local_now(load()["timezone"])) is not None


def hold_kind(held):
    """What a hold is about: the free-space figures change every pass, other reasons are logged on change."""
    if held is None:
        return None
    return "disk" if "need" in held else held["reason"]


def advance(menu, fp, releases):
    """Move one Hedgehog's combined approval on; an event for the decision log, or None."""
    from install_jobs import publish_job
    from release_web import check_binding, disk_problem, requirements

    record = current(menu, fp)
    if record is None:
        return None
    mid, sensor = record["manifest"], record["sensor"]
    receipts = menu.HOST / "receipts"
    if not (receipts / f"{fp}-{mid}.json").is_file():
        return None  # download not confirmed: never sign before SHA-256 confirmation
    job = signed_job(menu, fp, mid)
    if job:
        outcome_path = receipts / f"{fp}-{mid}.job.json"
        ran = (menu.load(outcome_path) if outcome_path.is_file() else {}).get("id") == job["id"]
        if ran and job["id"] != record.get("before"):
            return None  # a job of this approval ran; a retry is the administrator's decision
        if not ran and job["expires"] > time.time():
            return None  # signed, waiting for the Hedgehog and its install window
    if not in_install_window(menu, fp):
        return None  # the disk check belongs just before the installation
    manifest = releases.get(mid)
    need = requirements(mid, manifest) if manifest else None
    # The pass runs outside the bridge lock. Same lock order as the sender (manifest, then Hedgehog): the
    # manifest lock keeps the catalogue entry from being deleted, the Hedgehog lock serialises the signing
    # with approvals and revocation.
    with hold(receipts, mid), hold(receipts, fp, exclusive=True):
        if current(menu, fp) != record:
            return None  # approval changed or revoked meanwhile; the next pass sees the new state
        if manifest is None:
            held = dict(reason="The release is no longer in the catalogue")
        elif problem := disk_problem(fp, mid, manifest, "release-install", need):
            report = receipts / (fp + ".agent.json")
            disk = (menu.load(report).get("disk") or {}) if report.is_file() else {}
            held = dict(reason=problem, need=need["install"], has=disk.get("docker_free"))
        else:
            held = None
            try:
                grant = menu.load(menu.CATALOG / "approvals" / (fp + ".json"))
                check_binding(sensor, fp, mid, manifest, grant)
                publish_job(menu, sensor, fp, mid, manifest, grant, record["approved_by"])
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                # Refusals and failures to fetch or resolve the installation files: shown and logged
                # like a disk problem, and tried again in the next pass.
                held = dict(reason=str(exc) or type(exc).__name__)
        if held:
            if record.get("held") != held:
                write(menu, dict(record, held=held))  # the UI shows the current reason and figures
            if hold_kind(record.get("held")) == hold_kind(held):
                return None  # logged once; only the free space changed
            return dict(action="install-held", sensor=sensor, manifest=mid, decision=record["decision"], **held)
        new = signed_job(menu, fp, mid)
        if new is None or (job and new["id"] == job["id"]):
            return None  # nothing new was signed
        if "held" in record:
            write(menu, {k: v for k, v in record.items() if k != "held"})
    return dict(action="release-install", sensor=sensor, manifest=mid, decision=record["decision"], job=new["id"])


def step(menu, log):
    """One pass over all combined approvals. A failure for one Hedgehog is reported and the others go on.

    ``log`` records each event in the decision log as soon as it happens. Returns the errors for the
    service journal.
    """
    errors = []
    folder = menu.CATALOG / "installation-decisions"
    releases = None
    for path in sorted(folder.glob("*.auto.json")) if folder.is_dir() else []:
        match = NAME.fullmatch(path.name)
        if not match:
            continue
        try:
            if releases is None:
                releases = dict(menu.releases())
            event = advance(menu, match["fp"], releases)
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
            errors.append(f"{path.name}: {type(exc).__name__}: {exc}")
            continue
        if event:
            log(event)
    return errors
