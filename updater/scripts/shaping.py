"""Lowest priority for update traffic on Malcolm's management interface. Runs in the privileged helper.

Opt-in (Settings → Malcolm uplink). An HTB root qdisc gives all other traffic class 1:10 with the full
link rate and priority 0; traffic from source port 8448 goes to class 1:20 with priority 7, a small
guaranteed rate and a ceiling. Other traffic therefore always goes first, and updates only use
bandwidth that is left over, up to the ceiling. Removing restores the kernel's default qdisc. Only a
root qdisc this module created (HTB with handle 1: and class 1:20) is ever replaced or removed.
"""

import json
import subprocess

from firewall import IFACE


def _tc(*args, check=True):
    return subprocess.run(["/usr/sbin/tc", *args], capture_output=True, text=True, check=check, timeout=30)


def _ours(iface):
    qdiscs = json.loads(_tc("-j", "qdisc", "show", "dev", iface).stdout or "[]")
    root = next((q for q in qdiscs if q.get("root")), {})
    if root.get("kind") != "htb" or root.get("handle") != "1:":
        return False
    classes = json.loads(_tc("-j", "class", "show", "dev", iface).stdout or "[]")
    return any(c.get("handle") == "1:20" for c in classes)


def apply(iface, link_kbit, ceil_kbit):
    """Install or update the two classes. ``ceil_kbit`` caps updates; other traffic is never limited."""
    if not IFACE.fullmatch(iface):
        raise ValueError("Invalid interface name")
    if not (type(link_kbit) is int and type(ceil_kbit) is int and 1000 <= ceil_kbit <= link_kbit <= 100_000_000):
        raise ValueError("Expected 1000 <= ceiling <= link rate (kbit/s)")
    qdiscs = json.loads(_tc("-j", "qdisc", "show", "dev", iface).stdout or "[]")
    root = next((q for q in qdiscs if q.get("root")), {})
    if root.get("kind") not in (None, "noqueue", "pfifo_fast", "fq_codel", "fq", "mq") and not _ours(iface):
        raise ValueError(f"Interface {iface} already has a custom root qdisc ({root.get('kind')}); not changing it")
    guaranteed = max(100, ceil_kbit // 100)
    _tc("qdisc", "replace", "dev", iface, "root", "handle", "1:", "htb", "default", "10")
    _tc("class", "replace", "dev", iface, "parent", "1:", "classid", "1:1", "htb", "rate", f"{link_kbit}kbit")
    _tc("class", "replace", "dev", iface, "parent", "1:1", "classid", "1:10", "htb", "rate", f"{link_kbit}kbit",
        "ceil", f"{link_kbit}kbit", "prio", "0")  # fmt: skip
    _tc("class", "replace", "dev", iface, "parent", "1:1", "classid", "1:20", "htb", "rate", f"{guaranteed}kbit",
        "ceil", f"{ceil_kbit}kbit", "prio", "7")  # fmt: skip
    for parent, handle in (("1:10", "10:"), ("1:20", "20:")):
        _tc("qdisc", "replace", "dev", iface, "parent", parent, "handle", handle, "fq_codel")
    _tc("filter", "replace", "dev", iface, "parent", "1:", "protocol", "ip", "prio", "1", "u32",
        "match", "ip", "protocol", "6", "0xff", "match", "ip", "sport", "8448", "0xffff", "flowid", "1:20")  # fmt: skip
    return dict(iface=iface, link_kbit=link_kbit, ceil_kbit=ceil_kbit)


def remove(iface):
    """Remove the shaping, but only if this module installed it."""
    if IFACE.fullmatch(iface) and _ours(iface):
        _tc("qdisc", "del", "dev", iface, "root")
    return dict(iface=iface, removed=True)


def link_speed(iface):
    """Port speed in kbit/s from sysfs, or None when the driver does not report it (e.g. virtio)."""
    try:
        mbit = int(open(f"/sys/class/net/{iface}/speed").read())
    except (OSError, ValueError):
        return None
    return mbit * 1000 if mbit > 0 else None
