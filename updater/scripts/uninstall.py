"""Remove Malcolm Updater from a Malcolm or Hedgehog host (root), for a test from a clean start.

Undoes what install.sh, install-web.sh and the privileged helper add, and nothing else:

* systemd units of the updater (web, helper, host queue, Hedgehog agent) and the updater containers,
  networks and ``malcolm-updater:*`` images;
* on Malcolm, the updater route in nginx-proxy (two managed mounts and ``.updater-nginx.conf``);
* UFW rules labelled ``malcolm-updater:`` (a manual rule the updater adopted carries that label too),
  the traffic shaping it installed, and its block in ``/etc/ntpsec/ntp.conf`` (the original file is
  restored from the copy kept at the first change);
* on Malcolm, TCP-LP for the sender (tcp_lp.py): its modules-load.d and sysctl.d files, ``lp`` in the
  allowed congestion controls, and the module when no connection uses it;
* ``/opt/malcolm-updater``, ``/var/lib/malcolm-updater``, ``/etc/malcolm-updater``, its runtime
  directories, the Hedgehog CLI and login reminder, the installer backups and the release cache, and the
  ``updater-*.env`` files in Malcolm's ``config``.

Malcolm or Hedgehog themselves, their images and their other configuration stay. The time zone and
whether ntpsec runs are left as they are. Every step is attempted, so a partial installation can be
cleaned up too; failed steps are listed at the end.
"""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

UNITS = (
    "malcolm-updater-web.service",
    "malcolm-updater-sensor.timer",
    "malcolm-updater-sensor.service",
    "malcolm-updater-host.path",
    "malcolm-updater-host.service",
    "malcolm-updater-priv.service",
    "malcolm-updater-proxy.service",
)
UNIT_DIR = Path("/etc/systemd/system")
PATHS = (
    "/etc/malcolm-updater",
    "/run/malcolm-updater-priv",
    "/run/malcolm-updater-proxy",
    "/etc/profile.d/malcolm-updater.sh",
    "/usr/local/sbin/malcolm-updater-sensor",
    "/var/backups/malcolm-updater",
    "/home/.malcolm-updater-state",
    "/var/lib/malcolm-updater",
    "/opt/malcolm-updater",
)
problems = []


def step(text, action):
    """Run one removal step; report and continue on failure."""
    try:
        result = action()
        print(f"{text}: {result if result not in (None, '') else 'done'}")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        problems.append(f"{text}: {exc}")
        print(f"{text}: FAILED ({exc})")


def run(*cmd, check=False):
    return subprocess.run(cmd, capture_output=True, text=True, check=check)


def units():
    for unit in UNITS:
        run("systemctl", "disable", "--now", unit)
    removed = [
        # Deduplicated: a unit listed twice made the removal fail before daemon-reload.
        u
        for u in dict.fromkeys((*UNITS, "malcolm-updater-web@.service"))
        if (UNIT_DIR / u).exists()
    ]
    for unit in removed:
        (UNIT_DIR / unit).unlink()
    run("systemctl", "daemon-reload", check=True)
    return ", ".join(removed) or "none installed"


def containers():
    gone = []
    for project in ("updater-malcolm", "updater-hedgehog"):
        label = "label=com.docker.compose.project=" + project
        ids = run("docker", "ps", "-aq", "--filter", label, check=True).stdout.split()
        if ids:
            run("docker", "rm", "-f", *ids, check=True)
            gone.append(f"{len(ids)} container(s) of {project}")
        for network in run("docker", "network", "ls", "-q", "--filter", label, check=True).stdout.split():
            run("docker", "network", "rm", network)
    images = [
        name
        for name in run("docker", "images", "--format", "{{.Repository}}:{{.Tag}}", check=True).stdout.split()
        if name.startswith("malcolm-updater:")
    ]
    if images:
        run("docker", "rmi", *images, check=True)
    return ", ".join(gone + [f"images {' '.join(images)}" if images else "no updater images"])


def ntp_restore():
    import ntp

    backup = ntp.CONF.with_name(ntp.CONF.name + ".malcolm-updater.bak")
    if backup.is_file():
        shutil.copy2(backup, ntp.CONF)
        backup.unlink()
        restored = "original ntp.conf restored"
    elif ntp.CONF.is_file() and ntp.BEGIN in ntp.CONF.read_text():
        lines, inside = [], False
        for line in ntp.CONF.read_text().splitlines():
            if line in (ntp.BEGIN, ntp.END):
                inside = line == ntp.BEGIN
            elif not inside:
                lines.append(line.removeprefix(ntp.DISABLED))  # undo a 'replace'
        ntp.CONF.write_text("\n".join(lines) + "\n")
        restored = "managed block removed"
    else:
        return "nothing to undo"
    if run("systemctl", "is-active", "--quiet", "ntpsec.service").returncode == 0:
        run("systemctl", "restart", "ntpsec.service", check=True)
    return restored


def main():
    import os
    import pwd

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--yes", action="store_true", help="really remove the updater")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Run as root (su -)")
    if not args.yes:
        raise SystemExit("This removes Malcolm Updater and its state from this host. Run again with --yes.")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    roots = [
        p for p in map(Path, ("/home/malcolm/Malcolm", "/home/sensor/Malcolm")) if (p / "config/process.env").is_file()
    ]
    try:
        config = json.loads(Path("/etc/malcolm-updater/priv.json").read_text())
    except FileNotFoundError:
        config = {}
    except (OSError, ValueError) as exc:
        print(f"/etc/malcolm-updater/priv.json unreadable ({exc}); traffic shaping is not removed")
        config = {}
    step("Units", units)
    step("Containers and images", containers)
    for root in roots:
        if "MALCOLM_PROFILE=malcolm" in (root / "config/process.env").read_text():
            import proxy_install

            if (
                proxy_install.managed_mounts((root / "docker-compose.yml").read_text())
                or (root / proxy_install.CONF).exists()
            ):
                step("nginx route", lambda root=root: proxy_install.uninstall(root))
    if shutil.which("ufw"):
        import firewall

        step("UFW rules", lambda: ", ".join(firewall.remove_tagged()) or "none labelled")
    if config.get("iface"):
        import shaping

        step("Traffic shaping", lambda: shaping.remove(config["iface"]))
    if Path("/etc/ntpsec/ntp.conf").is_file():
        step("ntpsec", ntp_restore)
    import tcp_lp

    if tcp_lp.MODULES.exists() or tcp_lp.SYSCTL.exists():
        step("TCP-LP", tcp_lp.disable)
    for root in roots:
        home = Path(pwd.getpwuid(root.stat().st_uid).pw_dir)
        for path in (
            root / "config/updater-host.env",
            root / "config/updater-client.env",
            home / ".local/share/malcolm-updater",
        ):
            if path.exists():
                step(f"Remove {path}", lambda path=path: shutil.rmtree(path) if path.is_dir() else path.unlink())
    for name in PATHS:
        path = Path(name)
        if path.exists() or path.is_symlink():
            step(
                f"Remove {path}",
                lambda path=path: shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink(),
            )
    if problems:
        print("\nNot everything was removed:\n  " + "\n  ".join(problems))
        raise SystemExit(1)
    print("\nMalcolm Updater removed. Malcolm/Hedgehog, the time zone and the ntpsec service state are unchanged.")


if __name__ == "__main__":
    main()
