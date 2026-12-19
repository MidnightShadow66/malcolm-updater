"""Local staging console and standalone browser report."""

import argparse
import curses
import html
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

from application import compose

spec = importlib.util.spec_from_file_location("staging", Path(__file__).with_name("staging-menu.py"))
menu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(menu)

HEAD = ("System", "Version¹", "Target", "Status", "Next action")
ACTIONS = {
    "1": ("Approve Download", menu.stage),
    "2": ("Sensor Status", menu.statuses),
    "3": ("Approve Installation", menu.install_decision),
    "4": ("Import Archive", menu.import_release),
    "5": ("Install Malcolm Release", lambda: menu.application_action("host")),
    "6": ("Prepare Sensor Release", lambda: menu.application_action("prepare-sensors")),
    "7": ("Install Sensors", lambda: menu.application_action("install-sensors")),
}


def host_version():
    try:
        output = subprocess.check_output(
            [*compose("malcolm"), "ps", "--status", "running", "--format", "{{.Image}}"],
            cwd="/home/malcolm/Malcolm",
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=6,
        )
    except (OSError, subprocess.SubprocessError):
        return "Unknown"
    tags = sorted(
        {
            m[1]
            for line in output.splitlines()
            if (m := re.fullmatch(r"ghcr.io/(?:cisagov|idaholab)/malcolm/[^:]+:([\d.]+)", line.strip()))
        }
    )
    return ", ".join(tags) or "Unknown"


def sensor_row(cert, releases):
    fp = menu.fingerprint(cert)
    directory = menu.CATALOG / "installation-decisions"
    history = []
    for path in directory.glob(f"{fp}-*.installed.json"):
        item = menu.load(path)
        if (
            item.get("sensor") == cert.stem
            and item.get("fingerprint") == fp
            and path.name == f"{fp}-{item.get('manifest')}.installed.json"
        ):
            history.append((int(item["installed_unix"]), str(item["version"])))
    version = max(history)[1] if history else "Unknown"
    observed = menu.HOST / "receipts" / (fp + ".agent.json")
    if observed.is_file():
        value = menu.load(observed)
        version = value["version"] or version  # None: stack not running, keep the last known version
    prefix = (cert.stem, version)
    grant_path = menu.CATALOG / "approvals" / (fp + ".json")
    if not grant_path.exists():
        return (*prefix, "—", "Enrolled", "Approve Download")
    grant = menu.load(grant_path)
    mid = grant["manifest"]
    if not re.fullmatch(r"[a-f0-9]{64}", mid) or mid not in releases or grant.get("sensor") != cert.stem:
        raise ValueError("Invalid approval")
    manifest = releases[mid]
    target = manifest["version"]
    receipt = menu.HOST / "receipts" / f"{fp}-{mid}.json"
    decision = directory / f"{fp}-{mid}.json"
    binding = dict(sensor=cert.stem, fingerprint=fp, manifest=mid, sha256=manifest["sha256"])

    def valid(path):
        obj = menu.load(path)
        if not all(obj.get(k) == v for k, v in binding.items()):
            raise ValueError("Records do not match")

    if receipt.exists():
        job_path = directory / f"{fp}-{mid}.job"
        outcome_path = menu.HOST / "receipts" / f"{fp}-{mid}.job.json"
        if job_path.is_file():
            job = json.loads(bytes.fromhex(menu.load(job_path)["manifest_hex"]))
            outcome = menu.load(outcome_path) if outcome_path.is_file() else {}
            if outcome.get("id") == job["id"]:
                result = outcome["result"]
                if result == "installed":
                    return (*prefix, target, "Installation confirmed", "—")
                if result == "failed":
                    return (*prefix, target, "Installation failed", outcome.get("reason") or "Review sensor journal")
                return (*prefix, target, "Installation started", "Waiting for result")
            if job["expires"] > time.time():
                return (*prefix, target, "Installation approved", "Waiting for sensor")
        valid(receipt)
        if decision.exists():
            valid(decision)
            installed = decision.with_suffix(".installed.json")
            if installed.exists():
                valid(installed)
                return (*prefix, target, "Installation confirmed", "—")
            return (*prefix, target, "Installation approved", "Install")
        return (*prefix, target, "SHA-256 confirmed", "Approve Installation")
    if time.time() >= grant["expires_unix"]:
        return (*prefix, target, "Approval expired", "Approve Download")
    from transfer_guard import busy

    marker = menu.HOST / 'receipts' / f'{fp}-{mid}.transfer.json'
    # A marker is live only while the sensor's exclusive lock is held.
    try:
        if marker.is_file() and not marker.is_symlink() and busy(menu.HOST / 'receipts', 'sensor-' + fp):
            item = menu.load(marker)
            if item.get('sensor') == cert.stem and item.get('manifest') == mid:
                return (*prefix, target, 'TRANSFERRING · chunk ' + str(item['index'] + 1), 'Transfer active')
    except (OSError, ValueError, KeyError):
        pass
    checkpoint = receipt.with_suffix(".progress.json")
    if checkpoint.is_file():
        item = menu.load(checkpoint)
        done, total = item["done"], manifest["size"]
        age = max(0, int(time.time() - item["at"]))
        return (
            *prefix,
            target,
            f"{100*done/total:.1f}% · {done/1e6:.1f} / {total/1e6:.1f} MB",
            f"Sensor checkpoint {age}s ago",
        )
    from auto_install import current

    try:
        combined = current(menu, fp) is not None  # Download & install
    except (ValueError, KeyError, OSError) as exc:
        # The download approval itself is valid; only the label loses "& install".
        print(f"{cert.stem}: combined approval unreadable: {exc}", file=sys.stderr, flush=True)
        combined = False
    return (*prefix, target, "Download & install approved" if combined else "Download approved", "Waiting for receipt")


def rows():
    versions = host_version()
    data = [(socket.gethostname(), versions, "—", "Local Docker observation", "Select release")]
    releases = dict(menu.releases())
    for cert in sorted((menu.HOST / "sensors").glob("*.pem")):
        try:
            data.append(sensor_row(cert, releases))
        except (ValueError, KeyError, OSError, subprocess.SubprocessError):
            data.append((cert.stem, "Unknown", "—", "Unreadable record", "Check status"))
    return data


NOTE = "¹ Malcolm: running image tags. Hedgehog: last confirmed installation; unknown without confirmation."


def browser(data):
    cells = lambda tag, row: "".join(f"<{tag}>{html.escape(str(x))}</{tag}>" for x in row)
    return (
        """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Malcolm Update Management</title><style>body{font:16px system-ui;background:#101d2a;color:#e5edf3;margin:4vw}
table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:1em .65em;border-bottom:1px solid #405064}
th{color:#82d9cf}p{color:#bdcbd9}h1{font-weight:550}</style><main><h1>Malcolm Update Management</h1><p>Snapshot · """
        + time.strftime("%Y-%m-%d %H:%M:%S %Z")
        + "</p><table><thead><tr>"
        + cells("th", HEAD)
        + "</tr></thead><tbody>"
        + "".join("<tr>" + cells("td", r) + "</tr>" for r in data)
        + "</tbody></table><p>"
        + NOTE
        + "</p></main></html>"
    )


def dashboard(screen):
    screen.keypad(True)
    screen.timeout(5000)
    offset = 0
    while True:
        data = rows()
        h, w = screen.getmaxyx()
        screen.erase()

        def put(y, x, s, style=0):
            if 0 <= y < h - 1 and 0 <= x < w - 1:
                screen.addnstr(y, x, str(s), max(0, w - x - 1), style)

        put(0, 0, "Malcolm Update Management     " + time.strftime("%H:%M:%S"), curses.A_BOLD)
        if w < 86:
            put(2, 0, "Resize the window to at least 86 columns.")
        else:
            widths = [min(33, max(19, w - 84)), 14, 10, 25, 26]
            limit = max(1, h - 11)
            offset = max(0, min(offset, len(data) - limit))
            for i, row in enumerate([HEAD, *data[offset : offset + limit]]):
                x = 0
                for col, width in zip(row, widths):
                    put(2 + i, x, str(col)[: width - 1], curses.A_REVERSE if i == 0 else 0)
                    x += width
        put(h - 7, 0, NOTE)
        put(h - 5, 0, "1 Approve Download   2 Sensor Status    3 Approve Installation")
        put(h - 4, 0, "4 Import Archive   5 Malcolm-update   6 Prepare Sensor Release")
        put(h - 3, 0, "7 Install Sensor   ↑/↓ Scroll       Q Exit")
        screen.refresh()
        k = screen.getch()
        if k in (ord("q"), ord("Q"), ord("0")):
            return None
        if k == curses.KEY_DOWN:
            offset += 1
        if k == curses.KEY_UP:
            offset = max(0, offset - 1)
        if 48 <= k <= 57 and chr(k) in ACTIONS:
            return ACTIONS[chr(k)][1]


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--html", action="store_true", help="Write an HTML snapshot to stdout")
    args = p.parse_args()
    if os.geteuid() != 0 or not menu.HOST.is_dir():
        sys.exit("Run as root on the enrolled Malcolm host.")
    if args.html:
        print(browser(rows()))
    else:
        while action := curses.wrapper(dashboard):
            try:
                action()
            except (ValueError, KeyError, OSError, subprocess.SubprocessError, KeyboardInterrupt) as e:
                print("Stopped:", e)
            input("Press Enter for overview ")
