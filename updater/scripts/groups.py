"""Hedgehog groups for the management UI (site, rollout ring, pilot).

Groups only label Hedgehogs for filtering and selection; approvals, windows and limits stay per
Hedgehog. Stored in ``host/groups.json`` as ``{"groups": {"Pilot": [fingerprint, ...]}}``, keyed by
certificate fingerprint like the rest of the host state. A missing file means no groups,
so installations from before 0.7.10 need no migration. Writes are serialised with a lock file and
published atomically.
"""

import fcntl
import json

from catalog import publish
import setup

PATH = setup.STATE / "host" / "groups.json"
MAX_GROUPS = 200


def load():
    """{group name: sorted list of fingerprints}."""
    try:
        data = json.loads(PATH.read_text())
    except FileNotFoundError:
        return {}
    groups = data.get("groups", {}) if isinstance(data, dict) else {}
    return {name: sorted(set(members)) for name, members in groups.items() if isinstance(members, list)}


def membership(groups=None):
    """{fingerprint: [group names]} for the sensor list."""
    result = {}
    for name, members in sorted((groups if groups is not None else load()).items(), key=lambda g: g[0].lower()):
        for fp in members:
            result.setdefault(fp, []).append(name)
    return result


def valid_name(value):
    """1-40 printable characters, no leading or trailing spaces."""
    if not isinstance(value, str) or not 0 < len(value) <= 40 or value != value.strip():
        raise ValueError("A group name has 1 to 40 characters")
    if not value.isprintable():
        raise ValueError("A group name cannot contain control characters")
    return value


def _change(edit):
    """Apply ``edit(groups)`` under the lock and store the result; returns the new groups."""
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with (PATH.parent / "groups.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        groups = load()
        edit(groups)
        publish(PATH, json.dumps(dict(groups=groups), sort_keys=True).encode())
    return groups


def create(name):
    def edit(groups):
        valid_name(name)
        if name in groups:
            raise ValueError("That group already exists")
        if len(groups) >= MAX_GROUPS:
            raise ValueError(f"At most {MAX_GROUPS} groups")
        groups[name] = []

    return _change(edit)


def rename(old, new):
    def edit(groups):
        valid_name(new)
        if old not in groups:
            raise ValueError("Unknown group")
        if new != old and new in groups:
            raise ValueError("That group already exists")
        groups[new] = groups.pop(old)

    return _change(edit)


def delete(name):
    """Remove the group only; the Hedgehogs, their approvals, windows and limits stay."""

    def edit(groups):
        if name not in groups:
            raise ValueError("Unknown group")
        del groups[name]

    return _change(edit)


def assign(fingerprints, add=(), remove=()):
    """Add the Hedgehogs to ``add`` and take them out of ``remove``; other groups are left as they are.

    This is the tri-state of the bulk dialog: a group that is in neither list keeps its partial
    membership.
    """

    def edit(groups):
        unknown = (set(add) | set(remove)) - set(groups)
        if unknown:
            raise ValueError("Unknown group: " + ", ".join(sorted(unknown)))
        if set(add) & set(remove):
            raise ValueError("A group cannot be added and removed at once")
        for name in add:
            groups[name] = sorted(set(groups[name]) | set(fingerprints))
        for name in remove:
            groups[name] = sorted(set(groups[name]) - set(fingerprints))

    return _change(edit)


def forget(fingerprint):
    """Drop a removed Hedgehog from every group."""

    def edit(groups):
        for name in groups:
            if fingerprint in groups[name]:
                groups[name].remove(fingerprint)

    if PATH.exists():
        _change(edit)
