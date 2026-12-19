#!/usr/bin/env python3
"""Local Malcolm operator menu for staging and installation decisions."""

import hashlib
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import publish

APP = Path(__file__).resolve().parent.parent
HOST = Path("/var/lib/malcolm-updater/host")
CATALOG = HOST / "catalog"


def select(title, items, label=str):
    if not items:
        raise ValueError(f"No items for {title}.")
    print(f"\n{title}")
    for index, item in enumerate(items, 1):
        print(f" {index}. {label(item)}")
    choice = int(input("Number: "))
    if not 1 <= choice <= len(items):
        raise ValueError("Invalid number.")
    return items[choice - 1]


def load(path):
    return json.loads(path.read_text())


def fingerprint(cert):
    der = subprocess.check_output(["openssl", "x509", "-in", cert, "-outform", "DER"])
    return hashlib.sha256(der).hexdigest()


def releases():
    result = []
    for path in sorted((CATALOG / "releases").glob("*/envelope.json")):
        if path.parent.name.startswith("."):
            continue
        raw = bytes.fromhex(load(path)["manifest_hex"])
        if hashlib.sha256(raw).hexdigest() == path.parent.name:
            result.append((path.parent.name, json.loads(raw)))
    return result


def stage():
    release, _ = select("Release", releases(), lambda row: f"{row[1]['version']} ({row[0][:12]})")
    sensors = sorted((HOST / "sensors").glob("*.pem"))
    for index, cert in enumerate(sensors, 1):
        print(f" {index}. {cert.stem}")
    choices = {int(value) for value in input("Sensors (e.g. 1,2): ").split(",")}
    if not choices or min(choices) < 1 or max(choices) > len(sensors):
        raise ValueError("Invalid sensor selection.")
    hours = int(input("Download window in hours [168]: ") or "168")
    if not 1 <= hours <= 8760:
        raise ValueError("Use 1 to 8760 hours.")
    expiry = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() + hours * 3600))
    for choice in sorted(choices):
        cert = sensors[choice - 1]
        subprocess.run(
            [
                sys.executable,
                str(APP / "scripts/catalog.py"),
                "--root",
                str(CATALOG),
                "approve",
                "--manifest",
                release,
                "--sensor",
                cert.stem,
                "--certificate",
                str(cert),
                "--expires",
                expiry,
            ],
            check=True,
        )


def statuses():
    result = []
    for cert in sorted((HOST / "sensors").glob("*.pem")):
        identity = fingerprint(cert)
        path = CATALOG / "approvals" / f"{identity}.json"
        if not path.is_file():
            print(f"{cert.stem}: no download approval")
            continue
        grant = load(path)
        release = grant["manifest"]
        receipt = HOST / "receipts" / f"{identity}-{release}.json"
        decision = CATALOG / "installation-decisions" / f"{identity}-{release}.json"
        record = load(receipt) if receipt.is_file() else {}
        manifest = dict(releases()).get(release, {})
        ready = (
            record.get("manifest") == release
            and record.get("fingerprint") == identity
            and record.get("sha256") == manifest.get("sha256")
            and record.get("sensor") == cert.stem
        )
        if ready:
            status = (
                "installation approval recorded" if decision.is_file() else "SHA-256 verified; ready for installation"
            )
            if decision.with_suffix(".installed.json").is_file():
                status = "installation and running services confirmed"
            result.append((cert.stem, manifest["version"], record, decision))
        elif grant["expires_unix"] <= time.time():
            status = "download approval expired"
        else:
            status = "download approved; awaiting receipt"
        print(f"{cert.stem}: {status} ({manifest.get('version', release[:12])})")
    return result


def install_decision():
    sensor, version, record, destination = select(
        "Verified staging", [row for row in statuses() if not row[3].exists()], lambda row: f"{row[0]} — {row[1]}"
    )
    if input(f"Record installation approval for {sensor} {version}? Type YES: ") != "YES":
        return
    decision = {
        **record,
        "approved_unix": int(time.time()),
        "installation_approved_by": os.environ.get("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name,
    }
    publish(destination, json.dumps(decision).encode())
    print("Approval recorded. The Hedgehog remains staged.")


def import_release():
    archive = Path(input("Full path to original Hedgehog images.tar.xz: ").strip())
    version = input("Release version: ").strip()
    checksum = input("SHA-256 from the trusted source: ").strip().lower()
    subprocess.run(
        [
            sys.executable,
            str(APP / "scripts/catalog.py"),
            "--root",
            str(CATALOG),
            "package",
            "--archive",
            str(archive),
            "--key",
            str(HOST / "private/release.key"),
            "--product",
            "hedgehog",
            "--architecture",
            "amd64",
            "--version",
            version,
            "--expected-sha256",
            checksum,
        ],
        check=True,
    )


def application_action(action, source=None, requested=None, approved=False):
    import release
    from fleet import ROOT, verify_joined

    user = pwd.getpwuid(ROOT.stat().st_uid)
    if user.pw_uid == 0:
        raise ValueError("Malcolm directory is root-owned; check the installation user")
    from web_questions import web_mode, ask

    from privileges import as_user

    # The worker always runs as the installation user; from root (CLI via su) runuser switches to it.
    cmd = as_user(
        [
            "/usr/bin/env",
            "MALCOLM_UPDATER_WEB=" + ("1" if web_mode() else "0"),
            "MALCOLM_UPDATER_STARTUP_TIMEOUT=" + os.environ.get("MALCOLM_UPDATER_STARTUP_TIMEOUT", "900"),
            "MALCOLM_UPDATER_QUESTION_DIR=" + os.environ.get("MALCOLM_UPDATER_QUESTION_DIR", ""),
            "MALCOLM_UPDATER_APPROVED=" + ("1" if approved else "0"),
            "/usr/bin/python3",
            str(APP / "scripts/fleet.py"),
            action,
        ],
        ROOT,
    )
    if action == "install-sensors":
        approved = [row for row in statuses() if row[3].exists()]
        if not approved:
            raise ValueError("No sensor with verified download and installation approval")
        names = [row[0] for row in approved]
        for index, sensor in enumerate(names, 1):
            print(f"{index}. {sensor}")
        choices = sorted(
            {
                int(item)
                for item in (
                    ask('selection', 'Select Hedgehogs', 'Select the approved sensors to install.', choices=names)
                    if web_mode()
                    else input("Numbers (e.g. 1,2): ")
                ).split(",")
            }
        )
        if not choices or min(choices) < 1 or max(choices) > len(names):
            raise ValueError("Invalid selection")
        for index in choices:
            sensor, version, receipt, decision = approved[index - 1]
            installed = decision.with_suffix(".installed.json")
            if installed.exists():
                print(f"{sensor}: already confirmed installed")
                continue
            print(f"Installation started for {sensor} · {version}", flush=True)
            subprocess.run([*cmd, "--release", release.version(version), sensor], check=True)
            publish(installed, json.dumps({**receipt, "version": version, "installed_unix": int(time.time())}).encode())
        return
    else:
        path = (
            source
            if source is not None
            else input("Online via GitHub [Enter], or absolute path to offline release directory: ").strip()
        )
        requested = (
            requested if requested is not None else input("Target release [Enter = latest stable]: ")
        ).strip().removeprefix("v") or "latest"
        if requested == "latest":
            # Resolve latest using the same account/cache as the actual worker.
            target = subprocess.check_output(
                as_user(
                    [
                        "/usr/bin/python3",
                        "-B",
                        "-c",
                        "import sys;from release import metadata;print(metadata('latest',sys.argv[1] or None)[0])",
                        path,
                    ],
                    ROOT,
                ),
                cwd=APP / "scripts",
                text=True,
            ).strip()
        else:
            target = release.version(requested)
        print(f"Selected release: {target}", flush=True)
        cmd.extend(["--release", target])
        if path:
            cmd.extend(["--offline", path])
    subprocess.run(cmd, check=True)
    if action == "prepare-sensors":
        import fleet
        from storage_config import cache_root

        directory = cache_root() / target / "hedgehog"
        plan = json.loads((directory / "release-plan.json").read_text())
        if plan["version"] != target:
            raise ValueError("Staging version mismatch")
        fleet.ASSETS = plan["assets"]
        archive = directory / release.original(fleet.parts("hedgehog"))
        alias = directory / release.distribution_name(archive.name)
        if alias != archive:
            if alias.exists() and not alias.samefile(archive):
                raise ValueError("Conflicting distribution name")
            if not alias.exists():
                os.link(archive, alias)
            archive = alias
        with archive.open("rb") as src:
            digest = verify_joined(src, None, fleet.parts("hedgehog"))
        if any(m.get("sha256") == digest and m.get("version") == target for _, m in releases()):
            print("Verified sensor release already exists in the catalogue.")
            return
        subprocess.run(
            [
                sys.executable,
                str(APP / "scripts/catalog.py"),
                "--root",
                str(CATALOG),
                "package",
                "--archive",
                str(archive),
                "--key",
                str(HOST / "private/release.key"),
                "--product",
                "hedgehog",
                "--architecture",
                "amd64",
                "--version",
                target,
                "--expected-sha256",
                digest,
            ],
            check=True,
        )


def main():
    if os.geteuid() != 0:
        sys.exit("Run with sudo malcolm-updater-menu.")
    while True:
        try:
            choice = input(
                "\n1. Approve download\n2. Sensor status\n3. Record installation approval\n4. Import and sign release\n5. Update this Malcolm (online/offline)\n6. Prepare official Hedgehog release (online/offline)\n7. Run approved installation on selected Hedgehogs\n0. Exit\nChoice: "
            )
            if choice == "0":
                return
            actions = {
                "1": stage,
                "2": statuses,
                "3": install_decision,
                "4": import_release,
                "5": lambda: application_action("host"),
                "6": lambda: application_action("prepare-sensors"),
                "7": lambda: application_action("install-sensors"),
            }
            if choice in actions:
                actions[choice]()
        except (EOFError, KeyboardInterrupt):
            return
        except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
            print(f"Error: {error}", file=sys.stderr)


if __name__ == "__main__":
    main()
