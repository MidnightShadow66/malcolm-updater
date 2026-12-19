"""Structured sensor list for the management UI: progress stage, reports, policy and usage.

The stage numbers follow the sensor flow shown as a line in the UI:
0 Enrolled, 1 Download approved / transferring, 2 SHA-256 confirmed, 3 Installation approved or
running, 4 Installed (or failed). The status text itself comes from overview.sensor_row, as in the
console; the browser adds what Download & install is waiting for (``auto``, ``held``).
"""

import json
import re
import sys
import time

import overview
import setup
import transfer_policy as policy

HOST = setup.STATE / "host"
STAGES = [
    ("Enrolled", 0, ""),
    ("Approval expired", 0, "expired"),
    ("Download approved", 1, "waiting"),
    ("Download & install approved", 1, "waiting"),
    ("TRANSFERRING", 1, "downloading"),
    ("SHA-256 confirmed", 2, ""),
    ("Installation approved", 3, "waiting"),
    ("Installation started", 3, "installing"),
    ("Installation confirmed", 4, "installed"),
    ("Installation failed", 4, "failed"),
]


def _load(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        print(f"{path} unreadable: {exc}", file=sys.stderr, flush=True)
        return default


def sensors():
    from access import addresses
    from auto_install import current
    import groups
    from release_web import requirements
    from settings_web import load, profiles

    menu = overview.menu
    releases = dict(menu.releases())
    settings, known = load(), profiles()
    now_local = policy.local_now(settings["timezone"])
    allowed = addresses()
    stored_groups = groups.load()
    member = groups.membership(stored_groups)
    rows = []
    for cert in sorted((HOST / "sensors").glob("*.pem")):
        fp = menu.fingerprint(cert)
        try:
            row = overview.sensor_row(cert, releases)
        except (ValueError, KeyError, OSError) as exc:
            print(f"{cert.stem}: unreadable record: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            row = (cert.stem, "Unknown", "—", "Unreadable record", "Check status")
        status = row[3]
        stage, sub = next(((s, b) for text, s, b in STAGES if status.startswith(text)), (1, "downloading"))
        if status == "Unreadable record":
            stage, sub = 0, "error"
        pct = float(m[1]) if (m := re.match(r"([0-9.]+)%", status)) else (100.0 if stage >= 2 else 0.0)
        report = _load(HOST / "receipts" / (fp + ".agent.json"), {})
        stored = _load(HOST / "catalog/policies" / (fp + ".json"))
        effective = policy.effective(stored, known)
        if stage == 1 and not policy.active_window(effective, "download", now_local):
            sub = "paused"
        try:
            combined = current(menu, fp) if stage < 4 else None
        except (ValueError, KeyError, OSError) as exc:
            print(f"{cert.stem}: combined approval unreadable: {exc}", file=sys.stderr, flush=True)
            combined = None
        rows.append(
            dict(
                name=cert.stem,
                fingerprint=fp,
                version=row[1],
                target=row[2],
                status=status,
                next=row[4],
                stage=stage,
                sub=sub,
                pct=pct,
                address=allowed.get(cert.stem, ("", ""))[1],
                observed=report.get("address", ""),
                last_seen=int(time.time() - report["at"]) if "at" in report else None,
                disk=report.get("disk", {}),
                clock_offset=report.get("clock_offset"),
                profile=(
                    stored["profile"] if stored and set(stored) == {"profile"} else ("custom" if stored else "Always")
                ),
                policy=effective,
                capacity=_load(HOST / "receipts" / (fp + ".capacity.json"), {}).get("kbit", 0),
                usage=policy.usage(HOST / "receipts" / "transfer.sqlite3", fp),
                groups=member.get(fp, []),
                # The link type of the profile it follows (0.7.15); none for its own windows and limits.
                link=effective.get("link", "") if stored is None or set(stored) == {"profile"} else "",
                # The Hedgehog reports no version while its stack is not running (agent 0.7.14 and later).
                stack_down="version" in report and report["version"] is None,
                # The installer's reason for a failed installation (agent 0.7.10 and later).
                reason=row[4] if sub == "failed" and row[4] != "Review sensor journal" else "",
                # Download & install: the installation follows by itself; ``held`` says why it waits
                # (reason, Docker space needed and reported, in bytes).
                auto=combined is not None,
                held=combined.get("held") if combined else None,
            )
        )
    hedgehog = {mid: m for mid, m in releases.items() if m["product"] == "hedgehog"}
    return dict(
        sensors=rows,
        releases={mid: m["version"] for mid, m in hedgehog.items()},
        # Free space each release needs on a Hedgehog, so the list can flag low disk before approval.
        requirements={mid: requirements(mid, m) for mid, m in hedgehog.items()},
        groups=sorted(stored_groups, key=str.lower),
    )
