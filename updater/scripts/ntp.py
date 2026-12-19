"""Time source management for Malcolm and Hedgehog (ntpsec). Runs inside the privileged helper (root).

Both Malcolm and Hedgehog use ntpsec with ``/etc/ntpsec/ntp.conf``. The updater owns one marked block
in that file and nothing else::

    # BEGIN malcolm-updater (managed, do not edit)
    server 192.0.2.1 iburst
    # END malcolm-updater

``server``/``pool`` lines outside the block stay, unless ``replace`` is requested; then they are
commented out (prefixed with ``#malcolm-updater-disabled:``) so the change can be undone. The first
change keeps a copy of the original file next to it. ``timedatectl`` does not know ntpsec, so
synchronisation is read from the kernel flag (``NTPSynchronized``) and peers from ``ntpq``.

Starting ntpsec and setting the time zone go over D-Bus to systemd/timedated, which (without polkit)
require CAP_SYS_ADMIN of a root caller. The privileged helper is deliberately confined without it, so
it sets ``REQUEST`` and queues the change in a root-only file; ``malcolm-updater-host.path`` then
starts ``malcolm-updater-host.service``, which runs this module as a script to apply the queue. The
installer runs unconfined and applies changes directly.
"""

import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

CONF = Path("/etc/ntpsec/ntp.conf")
BEGIN, END = "# BEGIN malcolm-updater (managed, do not edit)", "# END malcolm-updater"
DISABLED = "#malcolm-updater-disabled: "
HOSTNAME = re.compile(
    r"(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,62}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}[A-Za-z0-9])?)*"
)
ZONE = re.compile(r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}")
QUEUE = Path("/run/malcolm-updater-priv/host-request.json")
REQUEST = None  # set to QUEUE by the privileged helper; None applies changes directly


def server(value):
    """An IPv4 address or a DNS name; nothing that could carry extra ntp.conf options."""
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError:
        if HOSTNAME.fullmatch(value):
            return value
        raise ValueError(f"Invalid NTP server: {value!r}") from None


def zone(value):
    """A time zone name that exists in the system zone database."""
    if not ZONE.fullmatch(value) or ".." in value or not (Path("/usr/share/zoneinfo") / value).is_file():
        raise ValueError(f"Unknown time zone: {value!r}")
    return value


def _systemctl(*args):
    result = subprocess.run(["/usr/bin/systemctl", *args], capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise ValueError(f"systemctl {' '.join(args)}: {result.stderr.strip() or result.returncode}")


def _execute(change):
    """Apply a change: ``timezone`` (name) and/or ``ntpsec`` (true: enable and restart ntpsec)."""
    if change.get("timezone"):
        subprocess.run(["/usr/bin/timedatectl", "set-timezone", zone(change["timezone"])], check=True, timeout=30)
    if change.get("ntpsec") is True:
        _systemctl("enable", "ntpsec.service")
        _systemctl("restart", "ntpsec.service")


def _host_change(**change):
    """Apply ``change`` now, or merge it into the queue when running in the helper. True if queued."""
    if REQUEST is None:
        _execute(change)
        return False
    try:
        queued = json.loads(REQUEST.read_text())
    except FileNotFoundError:
        queued = {}
    queued.update(change)
    staging = REQUEST.with_suffix(".tmp")
    staging.write_text(json.dumps(queued))
    os.replace(staging, REQUEST)
    return True


def run_queue(path):
    """malcolm-updater-host.service: apply and remove queued changes, including ones added meanwhile."""
    while path.is_file():
        change = json.loads(path.read_text())
        path.unlink()
        _execute(change)


def block(servers):
    """The managed block for ``servers``, as lines.

    The block also lowers ``tos minsane`` to the number of servers (at most 3). Debian's and
    Malcolm's default ``tos minclock 4 minsane 3`` makes ntpsec wait for three agreeing servers, so
    with one or two configured NTP servers it never synchronises (reach 377 but never selected).
    A later ``tos`` line overrides the earlier one, and the block is last.
    """
    return [BEGIN, *(f"server {s} iburst" for s in servers), f"tos minsane {min(3, len(servers))}", END]


def apply(servers, replace=False):
    """Write the managed block with ``servers`` and (re)start ntpsec. An empty list removes the block."""
    servers = [server(s) for s in servers][:8]
    if not CONF.is_file() or CONF.is_symlink():
        raise ValueError("ntpsec is not installed (/etc/ntpsec/ntp.conf missing)")
    original = CONF.read_text()
    backup = CONF.with_name(CONF.name + ".malcolm-updater.bak")
    if not backup.exists():
        shutil.copy2(CONF, backup)
    lines, inside = [], False
    for line in original.splitlines():
        if line == BEGIN:
            inside = True
        elif line == END:
            inside = False
        elif not inside:
            if line.startswith(DISABLED) and not replace:
                line = line[len(DISABLED) :]  # undo an earlier 'replace'
            elif replace and re.match(r"\s*(server|pool)\s", line):
                line = DISABLED + line
            lines.append(line)
    while lines and not lines[-1].strip():
        lines.pop()
    if servers:
        lines += ["", *block(servers)]
    info = CONF.stat()
    with tempfile.NamedTemporaryFile("w", dir=CONF.parent, delete=False) as out:
        out.write("\n".join(lines) + "\n")
        os.fchmod(out.fileno(), info.st_mode & 0o777)
        os.fchown(out.fileno(), info.st_uid, info.st_gid)
    os.replace(out.name, CONF)
    return dict(status(), pending=_host_change(ntpsec=True))


def set_timezone(name):
    """Set the host time zone; the name must exist in the system zone database."""
    pending = _host_change(timezone=zone(name))
    return dict(status(), timezone=name, pending=pending) if pending else status()


def status():
    """Time zone, kernel synchronisation flag, managed servers, ntpsec state and peers."""
    show = subprocess.run(
        ["/usr/bin/timedatectl", "show", "-p", "Timezone", "-p", "NTPSynchronized"],
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout
    values = dict(line.split("=", 1) for line in show.splitlines() if "=" in line)
    managed, lines, inside = [], [], False
    if CONF.is_file():
        for line in CONF.read_text().splitlines():
            inside = inside or line == BEGIN
            if inside:
                lines.append(line)
                if line.startswith("server "):
                    managed.append(line.split()[1])
            inside = inside and line != END
    active = subprocess.run(["/usr/bin/systemctl", "is-active", "ntpsec.service"], capture_output=True, text=True)
    try:
        peers = subprocess.run(["/usr/bin/ntpq", "-pn"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        peers = ""  # ntpsec not installed or not answering; the state above says which
    return dict(
        timezone=values.get("Timezone", "UTC"),
        synchronized=values.get("NTPSynchronized") == "yes",
        servers=managed,
        block=lines,  # the managed block as written now; compared with block() to repair it
        ntpsec=active.stdout.strip() or "unknown",
        peers=[line for line in peers.splitlines()[2:] if line.strip()],
    )


if __name__ == "__main__":
    import sys

    run_queue(Path(sys.argv[1]))
