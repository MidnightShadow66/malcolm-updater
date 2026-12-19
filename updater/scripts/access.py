"""Which sources may reach Malcolm's updater ports, derived from the enrolled sensors.

TCP 8448 is allowed from each enrolled sensor's address (the address set at enrollment, or for a
0.6 sensor the address the sender last observed) and, while an enrollment window is open, from the
window's networks. UDP 123 needs no rule: Malcolm's own firewall already allows it. A sensor with
no known address gets no rule, so an existing manual rule for it is left as it is. The privileged
helper applies the list (firewall.reconcile). Called after every enrollment change and once a minute.
"""

import json
import os
import re
import sys
import time

import setup

HOST = setup.STATE / "host"


def addresses():
    """{sensor name: (fingerprint, address or '')} for every enrolled sensor."""
    from overview import menu

    folder = HOST / "sensors"
    # An unreadable folder would glob as empty and close the firewall for every sensor: fail instead.
    if not folder.is_dir() or not os.access(folder, os.R_OK | os.X_OK):
        raise PermissionError(f"Cannot read {folder}; firewall left unchanged")
    result = {}
    for cert in sorted(folder.glob("*.pem")):
        fp = menu.fingerprint(cert)
        address = ""
        for path in (HOST / "catalog/agents" / (fp + ".json"), HOST / "receipts" / (fp + ".agent.json")):
            try:
                address = json.loads(path.read_text()).get("address", "")
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                print(f"{path} unreadable, no address from it: {exc}", file=sys.stderr, flush=True)
                continue
            if address:
                break
        result[cert.stem] = (fp, address)
    return result


def desired():
    from settings_web import window

    rules = []
    for name, (_, address) in addresses().items():
        if address:
            rules.append(dict(proto="tcp", port=8448, src=address, label="sensor:" + name))
    state = window()
    if state["open"]:
        for network in state["networks"]:
            rules.append(dict(proto="tcp", port=8448, src=network, label="window:" + re.sub(r"[./]", "-", network)))
    return rules


def reconcile():
    from privileges import priv_call

    report = priv_call("fw-apply", rules=desired(), timeout=120)
    if any(report.values()):
        print(json.dumps(dict(event="firewall_changed", time=int(time.time()), **report)), file=sys.stderr, flush=True)
    return report


if __name__ == "__main__":
    # Run once a minute by the web backend: keep the sender's view of the host current (time zone,
    # Malcolm's address, port speed), then make the firewall match the enrolled sensors.
    from settings_web import refresh_host_facts

    try:
        refresh_host_facts()
    except (OSError, ValueError) as exc:
        print(f"host facts not refreshed: {exc}", file=sys.stderr, flush=True)
    print(json.dumps(reconcile()))
