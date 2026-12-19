"""TCP-LP for the sender on Malcolm (0.7.16).

"Yield to other traffic" asks the kernel for the ``lp`` (TCP Low Priority) congestion control on each
transfer connection (policy_server.low_priority). The sender runs without privileges, so the kernel only
grants that when the tcp_lp module is loaded and ``lp`` is in net.ipv4.tcp_allowed_congestion_control.
The installer arranges both, also for after a reboot (systemd-modules-load runs before systemd-sysctl);
uninstall.py undoes it. The default algorithm (net.ipv4.tcp_congestion_control) is never changed.
"""

from pathlib import Path
import subprocess

MODULES = Path("/etc/modules-load.d/malcolm-updater.conf")
SYSCTL = Path("/etc/sysctl.d/90-malcolm-updater.conf")
ALLOWED = Path("/proc/sys/net/ipv4/tcp_allowed_congestion_control")
KEY = "net.ipv4.tcp_allowed_congestion_control"


def allowed():
    return ALLOWED.read_text().split()


def available():
    """True when an unprivileged process may choose TCP-LP."""
    try:
        return "lp" in allowed()
    except OSError:
        return False


def enable():
    """Load tcp_lp and allow ``lp`` next to the current algorithms, now and at boot. Idempotent."""
    loaded = subprocess.run(["modprobe", "tcp_lp"], capture_output=True, text=True)
    if loaded.returncode:
        # Without the module the sysctl line would fail at every boot, so neither file is written.
        detail = loaded.stderr.strip() or f"modprobe exited with {loaded.returncode}"
        return f'not available ({detail}); "yield to other traffic" has no effect on this Malcolm'
    MODULES.write_text("# Malcolm Updater: TCP-LP for \"yield to other traffic\".\ntcp_lp\n")
    names = allowed()
    if "lp" not in names:
        names.append("lp")  # keep every algorithm that is already allowed
    SYSCTL.write_text(
        "# Malcolm Updater: lets its unprivileged sender choose TCP-LP; the default algorithm is unchanged.\n"
        f"{KEY} = {' '.join(names)}\n"
    )
    subprocess.run(["sysctl", "-q", "-p", str(SYSCTL)], check=True)
    return "allowed: " + " ".join(allowed())


def disable():
    """Remove both files, take ``lp`` out of the running list and try to unload the module."""
    ours = SYSCTL.exists()
    for path in (MODULES, SYSCTL):
        path.unlink(missing_ok=True)
    if ours and "lp" in (names := allowed()):
        subprocess.run(["sysctl", "-q", "-w", f"{KEY}={' '.join(n for n in names if n != 'lp')}"], check=True)
    # Fails while a connection still uses TCP-LP; the module is then unloaded at the next boot.
    unloaded = subprocess.run(["modprobe", "-r", "tcp_lp"], capture_output=True).returncode == 0
    return "allowed: " + " ".join(allowed()) + ("" if unloaded else " (tcp_lp still in use, stays loaded)")
