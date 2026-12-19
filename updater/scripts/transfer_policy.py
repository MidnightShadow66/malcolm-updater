"""Per-sensor transfer policy: download/install windows, rates and data caps (schema 2).

A sensor's policy file (catalog/policies/<fingerprint>.json) is either ``{"profile": "<name>"}`` or a
full custom policy. Profiles live in catalog/profiles/<name>.json; "Always" is built in and is the
default: downloads and installations at any time, no sensor limits (Malcolm's uplink share applies).

Windows are wall-clock times in Malcolm's time zone (settings ``timezone``), so "22:00" stays 22:00
across daylight-saving changes. A window that ends at or before its start runs past midnight and
belongs to its start day. Rates are kbit/s or a percentage of the sensor's link capacity (measured or
set). Caps count payload plus 4% protocol overhead and stop at 90% of the configured value.
Schema-1 policies from 0.6 (UTC windows, kbit_s, MB per hour/day/week) are converted on read.
"""

import datetime as dt
import re
import sqlite3
from zoneinfo import ZoneInfo

CLOCK = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
OVERHEAD, STOP_AT = 1.04, 0.90
ALL_DAYS = list(range(7))
ALWAYS = dict(
    windows=[
        dict(type="download", days=ALL_DAYS, start="00:00", end="24:00", rate=0, unit="kbit", mb=0),
        dict(type="install", days=ALL_DAYS, start="00:00", end="24:00", rate=0, unit="kbit", mb=0),
    ],
    capacity_kbit=0,
    mb_day=0,
    mb_month=0,
    billing_day=1,
    yield_traffic=True,
    dscp=True,
    keep_previous=True,
    drop_archive=True,
)

# Link types a profile can carry (0.7.15). Only a label with an icon in the management UI: the
# Hedgehogs following the profile show it. A Hedgehog with its own windows and limits has none.
LINK_TYPES = ("LAN", "Fibre", "DSL/Cable", "4G/5G", "Satellite", "Radio link")

# Built-in profiles: always on, no sensor limits; the link capacity is what % rates refer to.
# A profile stored under the same name in catalog/profiles overrides the built-in one.
BUILTIN = {
    "Always": ALWAYS,
    "4G/5G": dict(ALWAYS, capacity_kbit=150_000, link="4G/5G"),
    "Satellite": dict(ALWAYS, capacity_kbit=100_000, link="Satellite"),
}


def profile_file(name):
    """File name for a profile; '/' (as in 4G/5G) and other unsafe characters are percent-encoded."""
    from urllib.parse import quote

    return quote(name, safe=" ._-") + ".json"


def profile_name(path):
    from urllib.parse import unquote

    return unquote(path.stem)


def minutes(value, end=False):
    if end and value == "24:00":
        return 1440
    if not CLOCK.fullmatch(value):
        raise ValueError(f"Expected HH:MM, got {value!r}")
    return int(value[:2]) * 60 + int(value[3:])


def _count(value, upper=10**9):
    if type(value) is not int or not 0 <= value <= upper:
        raise ValueError("Expected a whole number of zero or more")
    return value


def validate(policy, profile=False):
    """Check a full policy (schema 2) and return a normalised copy.

    Only a profile keeps its optional ``link`` type; a Hedgehog's own policy drops it, so a customised
    Hedgehog shows no link icon instead of one that may no longer describe its windows and limits.
    """
    if set(policy) - {"link"} != set(ALWAYS):
        raise ValueError("Invalid policy fields")
    link = policy.get("link", "")
    if link not in ("", *LINK_TYPES):
        raise ValueError("Unknown link type")
    policy = {k: v for k, v in policy.items() if k != "link"}
    windows = policy["windows"]
    if not isinstance(windows, list) or len(windows) > 32:
        raise ValueError("At most 32 windows")
    clean = []
    for w in windows:
        if set(w) != {"type", "days", "start", "end", "rate", "unit", "mb"} or w["type"] not in ("download", "install"):
            raise ValueError("Invalid window")
        days = sorted(set(w["days"])) if isinstance(w["days"], list) else None
        if not days or any(type(d) is not int or not 0 <= d <= 6 for d in days):
            raise ValueError("A window needs one or more days (0 = Monday)")
        if minutes(w["start"]) == minutes(w["end"], end=True):
            raise ValueError("A window cannot start and end at the same time")
        if w["unit"] not in ("kbit", "%") or (w["unit"] == "%" and not 0 <= w["rate"] <= 100):
            raise ValueError("Rate unit must be kbit or % (0-100)")
        clean.append(dict(w, days=days, rate=_count(w["rate"]), mb=_count(w["mb"])))
    if not 1 <= policy["billing_day"] <= 28 or type(policy["billing_day"]) is not int:
        raise ValueError("The month must start on day 1 to 28")
    for key in ("yield_traffic", "dscp", "keep_previous", "drop_archive"):
        if type(policy[key]) is not bool:
            raise ValueError(f"{key} must be true or false")
    return dict(
        policy,
        windows=clean,
        capacity_kbit=_count(policy["capacity_kbit"], 100_000_000),
        mb_day=_count(policy["mb_day"]),
        mb_month=_count(policy["mb_month"]),
        **({"link": link} if profile else {}),  # stored also when empty: "no icon" is a choice
    )


def from_schema1(old):
    """0.6 policy (UTC windows, kbit_s, MB caps) → schema 2, windows converted to the given zone later."""
    windows = [
        dict(type="download", days=ALL_DAYS, start=w[:5], end=w[6:], rate=old["kbit_s"], unit="kbit", mb=0)
        for w in old["windows"]
    ] or [dict(ALWAYS["windows"][0], rate=old["kbit_s"])]
    windows.append(dict(ALWAYS["windows"][1]))
    return dict(ALWAYS, windows=windows, mb_day=old["mb_day"], mb_month=old["mb_week"] * 4)


def effective(policy, profiles):
    """Resolve a stored policy (profile reference, schema 2 or schema 1) to a full policy."""
    profiles = {**BUILTIN, **profiles}
    if not policy:
        return profiles["Always"]
    if set(policy) == {"profile"}:
        return profiles.get(policy["profile"]) or profiles["Always"]
    if "kbit_s" in policy:
        return from_schema1(policy)
    return validate(policy)


def active_window(policy, kind, now):
    """The first window of ``kind`` covering ``now`` (aware datetime in Malcolm's zone), with its start date."""
    current = now.hour * 60 + now.minute
    for index, w in enumerate(policy["windows"]):
        if w["type"] != kind:
            continue
        start, end = minutes(w["start"]), minutes(w["end"], end=True)
        if start < end:
            if now.weekday() in w["days"] and start <= current < end:
                return index, w, now.date()
        elif now.weekday() in w["days"] and current >= start:
            return index, w, now.date()
        elif (now.weekday() - 1) % 7 in w["days"] and current < end:
            return index, w, now.date() - dt.timedelta(days=1)
    return None


def next_window_start(policy, kind, now):
    """When the next window of ``kind`` opens after ``now`` (aware, Malcolm's zone), within a week; or None.

    For the sender's pause reply (0.7.17): a Hedgehog outside its download window asks again then.
    """
    starts = []
    for w in policy["windows"]:
        if w["type"] != kind:
            continue
        hour, minute = divmod(minutes(w["start"]), 60)
        for offset in range(8):
            day = now.date() + dt.timedelta(days=offset)
            if day.weekday() in w["days"]:
                start = dt.datetime.combine(day, dt.time(hour, minute), tzinfo=now.tzinfo)
                if start > now:
                    starts.append(start)
                    break
    return min(starts, default=None)


def rate_kbit(window, capacity_kbit):
    """Window rate in kbit/s; 0 means no sensor limit. A percentage needs a known capacity."""
    if not window["rate"]:
        return 0
    if window["unit"] == "kbit":
        return window["rate"]
    return max(64, capacity_kbit * window["rate"] // 100) if capacity_kbit else 1000


def month_start(local, billing_day):
    first = local.date().replace(day=billing_day)
    if local.day < billing_day:
        first = (first.replace(day=1) - dt.timedelta(days=1)).replace(day=billing_day)
    return first


def reserve(database, fingerprint, policy, size, now, window=None):
    """Charge ``size`` bytes against day, month and window caps; False when a cap would be passed."""
    charge = int(size * OVERHEAD)
    periods = [("day", now.date().isoformat(), policy["mb_day"])]
    periods.append(("month", month_start(now, policy["billing_day"]).isoformat(), policy["mb_month"]))
    if window:
        index, w, started = window
        periods.append((f"window{index}", started.isoformat(), w["mb"]))
    with sqlite3.connect(database, timeout=15) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS usage2 (fp TEXT, unit TEXT, period TEXT, bytes INTEGER, PRIMARY KEY(fp, unit))"
        )
        totals = []
        for unit, period, cap_mb in periods:
            row = db.execute("SELECT period, bytes FROM usage2 WHERE fp=? AND unit=?", (fingerprint, unit)).fetchone()
            total = (row[1] if row and row[0] == period else 0) + charge
            if cap_mb and total > cap_mb * 1_000_000 * STOP_AT:
                db.rollback()
                return False
            totals.append((fingerprint, unit, period, total))
        db.executemany("INSERT OR REPLACE INTO usage2 VALUES (?,?,?,?)", totals)
    return True


def usage(database, fingerprint):
    """Current counters for the UI: {unit: {"period": ..., "bytes": ...}}."""
    try:
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5) as db:
            rows = db.execute("SELECT unit, period, bytes FROM usage2 WHERE fp=?", (fingerprint,)).fetchall()
    except sqlite3.Error:
        return {}
    return {unit: dict(period=period, bytes=total) for unit, period, total in rows}


def local_now(zone):
    return dt.datetime.now(ZoneInfo(zone or "UTC"))
