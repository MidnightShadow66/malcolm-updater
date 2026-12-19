"""UFW allow-list for the updater's ports. Runs inside the privileged helper (root).

Malcolm runs Docker with ``"iptables": false`` and the sender in the host network, so UFW's INPUT
chain filters the updater's port (TCP 8448) directly. This module keeps one UFW rule per allowed source:

    ufw allow in on <iface> proto tcp from <source> to <address> port 8448 comment 'malcolm-updater:<label>'

Only rules whose comment starts with ``malcolm-updater:`` are managed. Other rules are never changed,
with one exception: an untagged rule for exactly the same port and source as a desired rule is
*adopted*: adding the tagged rule relabels it in place (UFW reports "Rule updated"), so a manually opened
sensor keeps its access without interruption. The same source on another interface or address is
replaced. Existing rules are read from ``/etc/ufw/user.rules``, where UFW records every rule as a
``### tuple ###`` line with a hex-encoded comment.
"""

import ipaddress
import re
import subprocess
from pathlib import Path

USER_RULES = Path("/etc/ufw/user.rules")
PREFIX = "malcolm-updater:"
OPENED = {("tcp", "8448")}
# Earlier versions also opened UDP 123 per sensor (label ntp:); reading that port lets reconcile and
# remove_tagged delete those rules. Malcolm's own firewall already allows NTP.
PORTS = OPENED | {("udp", "123")}
LABEL = re.compile(r"(?:sensor|window):[A-Za-z0-9][A-Za-z0-9.-]{0,99}")
IFACE = re.compile(r"[A-Za-z0-9_.-]{1,15}")
TUPLE = re.compile(
    r"^### tuple ### (?P<action>allow|deny|reject|limit) (?P<proto>tcp|udp|any) (?P<port>\S+) (?P<dst>\S+) "
    r"(?P<sport>\S+) (?P<src>\S+) (?P<dir>in|out)(?:_(?P<iface>\S+))?(?: comment=(?P<comment>[0-9a-f]*))?$"
)


def source(value):
    """Accept one IPv4 address or IPv4 network; never 'any' or a default route."""
    network = ipaddress.IPv4Network(value, strict=True)
    if network.prefixlen < 8:  # a typo must not open the port to the Internet
        raise ValueError(f"Source network too broad: {value}")
    return str(network.network_address) if network.prefixlen == 32 else str(network)


def existing():
    """Parse the IPv4 rules UFW currently holds for the updater's ports."""
    rules = []
    for line in USER_RULES.read_text().splitlines():
        match = TUPLE.match(line)
        if not match or match["dir"] != "in" or (match["proto"], match["port"]) not in PORTS:
            continue
        comment = bytes.fromhex(match["comment"] or "").decode(errors="replace")
        src = match["src"] if match["src"] != "0.0.0.0/0" else "any"
        rules.append(
            dict(
                action=match["action"],
                proto=match["proto"],
                port=match["port"],
                src=src.removesuffix("/32"),
                dst=match["dst"].removesuffix("/32"),
                iface=match["iface"],
                comment=comment,
            )
        )
    return rules


def _spec(rule, iface, address):
    """The UFW rule words shared by 'allow' and 'delete allow'."""
    words = ["in"]
    if iface:
        words += ["on", iface]
    dst = address if address and address != "0.0.0.0/0" else "any"
    return words + ["proto", rule["proto"], "from", rule["src"], "to", dst, "port", rule["port"]]


def _ufw(*words):
    subprocess.run(["/usr/sbin/ufw", *words], check=True, stdout=subprocess.DEVNULL, timeout=60)


def reconcile(desired, iface, address):
    """Make the tagged rules equal to ``desired``; adopt untagged duplicates. Returns a change report.

    ``desired`` items: ``{"proto": "tcp", "port": "8448", "src": "198.51.100.22", "label": "sensor:hh-1"}``.
    """
    if not IFACE.fullmatch(iface):
        raise ValueError("Invalid interface name")
    address = str(ipaddress.IPv4Address(address))
    wanted = {}
    for item in desired:
        rule = dict(proto=item["proto"], port=str(item["port"]), src=source(item["src"]))
        if (rule["proto"], rule["port"]) not in OPENED or not LABEL.fullmatch(item["label"]):
            raise ValueError("Rule outside the updater's ports or with an invalid label")
        wanted[(rule["proto"], rule["port"], rule["src"])] = dict(rule, comment=PREFIX + item["label"])
    report = dict(added=[], removed=[], adopted=[])
    current = [r for r in existing() if r["action"] == "allow"]
    for key, rule in wanted.items():
        same_spec = [r for r in current if _key(r) == key and r["iface"] == iface and r["dst"] == address]
        if not same_spec:
            _ufw("allow", *_spec(rule, iface, address), "comment", rule["comment"])
            report["added"].append(rule["comment"] + " " + rule["src"])
        elif same_spec[0]["comment"] != rule["comment"]:
            # UFW treats an identical rule with another comment as an update ("Rule updated"),
            # so this relabels in place: an untagged manual rule is adopted without a gap.
            _ufw("allow", *_spec(rule, iface, address), "comment", rule["comment"])
            report["adopted" if not same_spec[0]["comment"].startswith(PREFIX) else "added"].append(rule["src"])
    for rule in current:
        tagged = rule["comment"].startswith(PREFIX)
        in_place = rule["iface"] == iface and rule["dst"] == address
        if _key(rule) in wanted and not in_place:
            # Same source and port on another interface or address: the new rule replaces it.
            _ufw("--force", "delete", "allow", *_spec(rule, rule["iface"], rule["dst"]))
            report["removed" if tagged else "adopted"].append(rule["comment"] + " " + rule["src"])
        elif tagged and _key(rule) not in wanted:
            _ufw("--force", "delete", "allow", *_spec(rule, rule["iface"], rule["dst"]))
            report["removed"].append(rule["comment"] + " " + rule["src"])
    return report


def remove_tagged():
    """Delete every rule the updater labelled (uninstall); untagged rules are left alone."""
    removed = []
    for rule in existing():
        if rule["action"] == "allow" and rule["comment"].startswith(PREFIX):
            _ufw("--force", "delete", "allow", *_spec(rule, rule["iface"], rule["dst"]))
            removed.append(rule["comment"] + " " + rule["src"])
    return removed


def _key(rule):
    return (rule["proto"], rule["port"], rule["src"])


def status():
    """UFW state, the updater-related rules, and sources blocked on the updater's ports in 24 hours."""
    active = subprocess.run(["/usr/sbin/ufw", "status"], capture_output=True, text=True, timeout=30).stdout
    try:
        log = subprocess.run(
            ["/usr/bin/journalctl", "-k", "--since=-24h", "-o", "short-iso", "--no-pager", "-q", "--grep", "UFW BLOCK"],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        log = ""  # the list of blocked sources is informational only
    blocked = {}
    for line in log.splitlines():
        src, proto, port = (re.search(p, line) for p in (r" SRC=(\S+)", r" PROTO=(\S+)", r" DPT=(\d+)"))
        if src and proto and port and (proto[1].lower(), port[1]) in PORTS:
            entry = blocked.setdefault(src[1], dict(count=0, last=""))
            entry["count"] += 1
            entry["last"] = line.split(" ", 1)[0]
    return dict(active=active.startswith("Status: active"), rules=existing(), blocked=blocked)
