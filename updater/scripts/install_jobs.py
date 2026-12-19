"""Publish a fixed, signed installation request for a registered pull agent."""

import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import time
import urllib.request

from agent_wire import MAX_ZIP, VERSION, envelope
from catalog import publish
import release
import storage_config


def publish_job(menu, sensor, fp, mid, manifest, grant, operator):
    if grant["expires_unix"] <= time.time():
        raise ValueError("Renew download approval before approving installation")
    receipt_dir = menu.HOST / "receipts"
    observed = menu.load(receipt_dir / (fp + ".agent.json"))
    current, target = observed["version"], manifest["version"]
    if time.time() - observed["at"] > 600:
        raise ValueError("The Hedgehog has not reported its version recently")
    if current is None:
        raise ValueError("The Hedgehog stack is not running; start it on the Hedgehog first")
    if not VERSION.fullmatch(current) or not VERSION.fullmatch(target):
        raise ValueError("Unsupported application version")
    if tuple(map(int, current.split("."))) >= tuple(map(int, target.split("."))):
        raise ValueError("The Hedgehog already runs this version or a newer release")
    output = menu.CATALOG / "installation-decisions" / f"{fp}-{mid}.job"
    if output.exists():
        previous = json.loads(bytes.fromhex(menu.load(output)["manifest_hex"]))
        state = receipt_dir / f"{fp}-{mid}.job.json"
        status = menu.load(state) if state.exists() else {}
        if status.get("id") == previous["id"] and status["result"] == "started":
            raise ValueError("Installation already started")
        if status.get("id") != previous["id"] and previous["expires"] > time.time():
            return

    # Resolve assets using the same offline source or online release metadata
    # as the release preparation. Sign only the verified contents.
    from privileges import as_user

    # The release cache location is per installation user; resolve it as that user.
    cache = Path(
        subprocess.check_output(
            as_user(
                ["python3", "-c", "from storage_config import cache_root; print(cache_root())"],
                Path("/home/malcolm/Malcolm"),
            ),
            cwd=Path(storage_config.__file__).parent,
            text=True,
            timeout=10,
        ).strip()
    )
    prepared = cache / target / "hedgehog"
    plan = menu.load(prepared / "release-plan.json")
    offline = Path(plan["offline"]) if plan.get("offline") else None
    assets = {}
    folder = menu.CATALOG / "install-assets"
    folder.mkdir(mode=0o755, exist_ok=True)
    for version in (current, target):
        name = f"malcolm-{version}-docker_install.zip"
        if version == target:
            meta = plan["assets"][name]
            source = (prepared / name).open("rb")
        else:
            _, metadata = release.metadata(version, offline)
            meta = release.zip_asset(version, metadata)[name]
            source = (offline / name).open("rb") if offline else urllib.request.urlopen(meta["url"], timeout=30)
        with source:
            data = source.read(MAX_ZIP + 1)
        if (
            not 0 < len(data) <= MAX_ZIP
            or len(data) != meta["size"]
            or hashlib.sha256(data).hexdigest() != meta["sha256"]
        ):
            raise ValueError("Invalid installation ZIP: " + name)
        assets[version] = dict(size=len(data), sha256=meta["sha256"])
        path = folder / meta["sha256"]
        if not path.exists():
            publish(path, data)
    import transfer_policy
    from settings_web import profiles

    stored = menu.CATALOG / "policies" / (fp + ".json")
    retention = transfer_policy.effective(menu.load(stored) if stored.exists() else None, profiles())
    job = dict(
        id=secrets.token_hex(16),
        sensor=sensor,
        fingerprint=fp,
        manifest=mid,
        source=current,
        target=target,
        sha256=manifest["sha256"],
        zips=assets,
        operator=operator,
        expires=min(grant["expires_unix"], int(time.time()) + 86400),
        # Retention on the sensor after a verified installation, from the sensor's policy.
        keep_previous=retention["keep_previous"],
        drop_archive=retention["drop_archive"],
    )
    publish(output, envelope(job, menu.HOST / "private/release.key"))
