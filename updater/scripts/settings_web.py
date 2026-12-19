"""Settings, profiles, sensor policies and the enrollment window, for the management backend.

Everything here runs as the installation user. Files go to the catalog, which the sender reads
read-only: settings.json (time zone, uplink share, transfer slots), profiles/<name>.json,
policies/<fingerprint>.json and enrollment-window.json. Host changes that need root (NTP, time
zone, traffic shaping) go through the privileged helper.
"""

import ipaddress
import json
import re
import time
from pathlib import Path

from catalog import publish
from privileges import priv_call
import setup
import transfer_policy as policy

CATALOG = setup.STATE / "host" / "catalog"
SETTINGS = CATALOG / "settings.json"
PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._/-]{0,39}")
DEFAULTS = dict(
    timezone="UTC",
    share_pct=50,
    link_mode="port",
    link_kbit=0,
    max_transfers=32,
    shaping=False,
    ntp_servers=[],
    ntp_replace=False,
    serve_time=True,
    address="",
    ntp_for_sensors=[],
    enrollment_networks=[],
    window_minutes=30,
)


def load():
    try:
        stored = json.loads(SETTINGS.read_text())
    except FileNotFoundError:
        stored = {}
    return dict(DEFAULTS, **stored)


def _store(values):
    values["ntp_for_sensors"] = ([values["address"]] if values["serve_time"] and values["address"] else []) + values[
        "ntp_servers"
    ]
    publish(SETTINGS, json.dumps(values).encode())
    return values


TIME_UNKNOWN = dict(timezone="", synchronized=False, servers=[], ntpsec="unknown", peers=[])
FIREWALL_UNKNOWN = dict(active=False, rules=[], blocked={}, iface="", address="")


def repair_ntp(values, time_status):
    """Write the NTP block again when ntp.conf lost it or it is outdated; returns the time status.

    Something else may rewrite /etc/ntpsec/ntp.conf (in the test environment the block disappeared and ntpsec ran
    with an unreachable pool server). This runs with every host-fact refresh (Settings, and the
    firewall check every 60 s); ntpsec is restarted only when the block actually changes.
    """
    from ntp import block

    if values["ntp_servers"] and time_status.get("block") != block(values["ntp_servers"]):
        priv_call("ntp-apply", servers=values["ntp_servers"], replace=values["ntp_replace"], timeout=120)
        time_status = priv_call("ntp-status")
    return time_status


def refresh_host_facts():
    """Copy facts the sender needs from the host (time zone, address, port speed) into settings.

    Each helper call is independent: a failure is reported in ``errors`` and the stored values stay,
    so the Settings page never comes up empty because one source is unavailable.
    """
    values, errors = load(), []
    time_status, fw = dict(TIME_UNKNOWN), dict(FIREWALL_UNKNOWN)
    try:
        time_status = priv_call("ntp-status")
        values["timezone"] = time_status["timezone"] or values["timezone"]
        time_status = repair_ntp(values, time_status)
    except (OSError, ValueError) as exc:
        errors.append(f"Time status unavailable: {exc}")
    try:
        fw = priv_call("fw-status")
        values["address"] = fw["address"]
    except (OSError, ValueError) as exc:
        errors.append(f"Firewall status unavailable: {exc}")
    if values["link_mode"] == "port":
        try:
            values["link_kbit"] = priv_call("link-speed")["kbit"] or 0
        except (OSError, ValueError) as exc:
            errors.append(f"Port speed unavailable: {exc}")
    _store(values)
    return values, time_status, fw, errors


def save(item):
    """Validate and apply the Settings page: uplink, time, enrollment networks, slots."""
    values = load()
    share = item.get("share_pct", values["share_pct"])
    slots = item.get("max_transfers", values["max_transfers"])
    if type(share) is not int or not 1 <= share <= 100 or type(slots) is not int or not 1 <= slots <= 128:
        raise ValueError("Share 1-100% and 1-128 simultaneous transfers")
    mode = item.get("link_mode", values["link_mode"])
    if mode not in ("port", "manual"):
        raise ValueError("Link capacity is the port speed or set manually")
    if mode == "manual":
        manual = item.get("link_kbit")
        if type(manual) is not int or not 1000 <= manual <= 100_000_000:
            raise ValueError("Manual link capacity: 1000 to 100000000 kbit/s")
        values["link_kbit"] = manual
    networks = [
        str(ipaddress.IPv4Network(n.strip(), strict=True))
        for n in item.get("enrollment_networks", values["enrollment_networks"])
    ]
    minutes = item.get("window_minutes", values["window_minutes"])
    if minutes not in (15, 30, 120):
        raise ValueError("Join window: 15, 30 or 120 minutes")
    values.update(
        share_pct=share,
        max_transfers=slots,
        link_mode=mode,
        shaping=bool(item.get("shaping", values["shaping"])),
        enrollment_networks=networks,
        window_minutes=minutes,
        serve_time=bool(item.get("serve_time", values["serve_time"])),
    )
    servers = [s.strip() for s in item.get("ntp_servers", values["ntp_servers"]) if s.strip()]
    replace = bool(item.get("ntp_replace", values["ntp_replace"]))
    # Only a changed time configuration touches ntpsec; saving the uplink must not restart it.
    if (servers, replace) != (values["ntp_servers"], values["ntp_replace"]):
        priv_call("ntp-apply", servers=servers, replace=replace, timeout=120)
        values.update(ntp_servers=servers, ntp_replace=replace)
    zone = item.get("timezone") or values["timezone"]
    if zone != values["timezone"]:
        priv_call("tz-set", timezone=zone)
        values["timezone"] = zone
    _store(values)
    for _ in range(10):  # a queued time zone change takes about a second
        values = refresh_host_facts()[0]
        if values["timezone"] == zone:
            break
        time.sleep(0.5)
    if values["shaping"] and values["link_kbit"]:
        priv_call(
            "tc-apply",
            link_kbit=values["link_kbit"],
            ceil_kbit=max(1000, values["link_kbit"] * values["share_pct"] // 100),
        )
    else:
        priv_call("tc-remove")
    return values


def overview():
    """Settings page data: stored values plus live time and firewall state."""
    values, time_status, fw, errors = refresh_host_facts()
    return dict(settings=values, time=time_status, firewall=fw, window=window(), errors=errors)


def trust_profile():
    """The profile a new Hedgehog needs: Malcolm's name, the address sensors use, and the CA."""
    helper = json.loads(Path("/etc/malcolm-updater/priv.json").read_text())
    return dict(
        server=setup.name(setup.os.uname().nodename),
        address=str(ipaddress.IPv4Address(helper["address"])),
        ca=(setup.STATE / "host/tls/ca.pem").read_text(),
    )


def window():
    try:
        current = json.loads((CATALOG / "enrollment-window.json").read_text())
    except FileNotFoundError:
        return dict(open=False, networks=load()["enrollment_networks"])
    remaining = int(current["expires_unix"] - time.time())
    return dict(open=remaining > 0, seconds=max(0, remaining), networks=current["networks"])


def set_window(open_window):
    """Open the enrollment window for the configured networks, or close it."""
    values = load()
    if open_window:
        if not values["enrollment_networks"]:
            raise ValueError("Set the networks allowed to ask to join first (Settings → Joining)")
        record = dict(
            expires_unix=int(time.time()) + 60 * values["window_minutes"], networks=values["enrollment_networks"]
        )
    else:
        record = dict(expires_unix=0, networks=[])
    publish(CATALOG / "enrollment-window.json", json.dumps(record).encode())
    return window()


def profiles():
    """Built-in profiles (Always, 4G/5G, Satellite) first, then stored ones; a stored profile with a
    built-in name overrides it."""
    found = dict(policy.BUILTIN)
    for path in sorted((CATALOG / "profiles").glob("*.json")):
        name, stored = policy.profile_name(path), json.loads(path.read_text())
        if "link" not in stored and name in policy.BUILTIN:
            # Overrides saved before 0.7.15 have no link type: keep the built-in one's icon.
            stored["link"] = policy.BUILTIN[name].get("link", "")
        found[name] = stored
    return found


TCP_LP_WARNING = (
    'TCP-LP is not available on this Malcolm; "yield to other traffic" has no effect. '
    "Reinstall the updater or load tcp_lp."
)


def tcp_lp_warning():
    """The TCP-LP warning (0.7.16) while the sender cannot choose TCP-LP and a Hedgehog asks for it.

    None while ``lp`` is allowed or no policy in use has "yield to other traffic" on. Otherwise the text and
    the profiles concerned. In use, as for deleting a profile: a stored policy refers to it; "Always" also
    when there are more enrolled Hedgehogs than stored policies. Hedgehogs with their own windows and limits
    count, but have no profile card. Informational only: nothing is blocked.
    """
    import tcp_lp

    if tcp_lp.available():
        return None
    known = profiles()
    stored = [json.loads(p.read_text()) for p in (CATALOG / "policies").glob("*.json")]
    used = {s["profile"] for s in stored if set(s) == {"profile"}}
    if len(list((setup.STATE / "host" / "sensors").glob("*.pem"))) > len(stored):
        used.add("Always")
    names = sorted(n for n in used if policy.effective({"profile": n}, known)["yield_traffic"])
    own = any(policy.effective(s, known)["yield_traffic"] for s in stored if set(s) != {"profile"})
    return dict(text=TCP_LP_WARNING, profiles=names) if names or own else None


def save_profile(name, body):
    if not PROFILE_NAME.fullmatch(name) or name.startswith("."):
        raise ValueError("Profile names: letters, digits, space, . _ - /; at most 40 characters")
    (CATALOG / "profiles").mkdir(mode=0o755, exist_ok=True)
    publish(CATALOG / "profiles" / policy.profile_file(name), json.dumps(policy.validate(body, profile=True)).encode())
    return profiles()


def delete_profile(name):
    """Delete a profile; for a built-in name this resets it to its default."""
    path = CATALOG / "profiles" / policy.profile_file(name)
    if name in policy.BUILTIN:
        if not path.exists():
            raise ValueError(f"{name} is a built-in profile and already has its default settings")
    else:
        used = [p for p in (CATALOG / "policies").glob("*.json") if json.loads(p.read_text()) == {"profile": name}]
        if used:
            raise ValueError(f"{len(used)} Hedgehogs still follow this profile")
    path.unlink(missing_ok=True)
    return profiles()


def assign(fingerprints, body):
    """Give sensors a profile (``{"profile": name}``) or the same custom policy."""
    if set(body) == {"profile"}:
        if body["profile"] not in profiles():
            raise ValueError("Unknown profile")
        stored = body
    else:
        stored = policy.validate(body)
    (CATALOG / "policies").mkdir(mode=0o755, exist_ok=True)
    for fp in fingerprints:
        publish(CATALOG / "policies" / (fp + ".json"), json.dumps(stored).encode())
    return dict(count=len(fingerprints))
