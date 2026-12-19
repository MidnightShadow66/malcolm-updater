"""Resolve official release assets for Linux amd64 from live or offline GitHub metadata."""

import json
import datetime
import fcntl
import os
import time
import tempfile
import urllib.error
from contextlib import contextmanager
import re
import urllib.request
from pathlib import Path

REPO = "idaholab/Malcolm"
VERSION = r"[0-9]{2}\.[0-9]{2}\.[0-9]+"

# Cache GitHub metadata, not image content. All host web/worker calls run as
# the Malcolm installation user; no root writes to a user-owned cache.
TTL = 3600
API = f"https://api.github.com/repos/{REPO}/releases"


def cache_path():
    return Path.home() / ".cache/malcolm-updater/github"


@contextmanager
def cached_state():
    folder = cache_path()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = folder / "metadata.json"
        try:
            state = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        try:
            yield state
        finally:
            with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as out:
                json.dump(state, out, separators=(",", ":"))
                tmp = out.name
            os.replace(tmp, path)


class GithubUnavailable(ValueError):
    pass


def stamp(value):
    return datetime.datetime.fromtimestamp(value, datetime.timezone.utc).isoformat(timespec="seconds")


def github_get(url, state):
    now = time.time()
    if state.get("retry_at", 0) > now:
        raise GithubUnavailable(f"GitHub API rate limited; retry after {stamp(state['retry_at'])}")
    request = urllib.request.Request(
        url, headers={"User-Agent": "malcolm-updater/0.9.0", "Accept": "application/vnd.github+json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = json.load(response)
            if response.headers.get("X-RateLimit-Remaining") == "0":
                try:
                    state["retry_at"] = max(now + 1, float(response.headers["X-RateLimit-Reset"]) + 1)
                except (KeyError, ValueError):
                    state["retry_at"] = now + 60
            state.pop("secondary_failures", None)
            return raw, response.headers.get("Link", "")
    except urllib.error.HTTPError as exc:
        headers = exc.headers
        body = exc.read(8192).decode(errors="replace").lower()
        if exc.code in (403, 429) and (
            exc.code == 429
            or headers.get("X-RateLimit-Remaining") == "0"
            or headers.get("Retry-After")
            or "rate limit" in body
        ):
            primary = headers.get("X-RateLimit-Remaining") == "0"
            failures = 0 if primary else min(6, state.get("secondary_failures", 0) + 1)
            state["secondary_failures"] = failures
            delays = [now + 60 * 2 ** max(0, failures - 1)]
            if primary:
                try:
                    delays.append(float(headers.get("X-RateLimit-Reset", "")) + 1)
                except ValueError:
                    pass
            try:
                delays.append(now + int(headers.get("Retry-After", "")))
            except ValueError:
                pass
            state["retry_at"] = max(delays)
            raise GithubUnavailable(f"GitHub API rate limit reached; retry after {stamp(state['retry_at'])}") from None
        raise GithubUnavailable(f"GitHub API HTTP {exc.code}") from None
    except (OSError, ValueError) as exc:
        raise GithubUnavailable(f"GitHub API unavailable: {exc}") from None


def fresh(entry):
    return bool(entry and 0 <= time.time() - entry["fetched"] < TTL)


def online_metadata(tag):
    with cached_state() as state:
        records = state.setdefault("tags", {})
        entry = records.get(tag)
        if fresh(entry):
            return entry["record"]
        catalog = state.get("catalog")
        if tag != "latest" and fresh(catalog):
            for record in catalog["records"]:
                if record.get("tag_name") == "v" + tag:
                    return record
        endpoint = "latest" if tag == "latest" else "tags/v" + version(tag)
        raw, _ = github_get(API + "/" + endpoint, state)
        if not isinstance(raw, dict) or not isinstance(raw.get("assets"), list):
            raise GithubUnavailable("Invalid GitHub release metadata")
        records[tag] = {"fetched": time.time(), "record": raw}
        if tag == "latest":
            actual = raw.get("tag_name", "").removeprefix("v")
            if re.fullmatch(VERSION, actual):
                records[actual] = records[tag]
        return raw


def online_catalog():
    with cached_state() as state:
        entry = state.get("catalog")
        if fresh(entry):
            return entry["records"], dict(
                cached=True, stale=False, fetched=entry["fetched"], retry_at=state.get("retry_at", 0), message=""
            )
        try:
            url = API + "?per_page=100"
            records = []
            visited = set()
            while url:
                if url in visited or len(visited) >= 30:
                    raise GithubUnavailable("Invalid GitHub catalogue pagination")
                visited.add(url)
                page, links = github_get(url, state)
                if not isinstance(page, list):
                    raise GithubUnavailable("Invalid GitHub catalogue")
                records.extend(page)
                match = re.search(r'<(https://api\.github\.com/[^>]+)>; rel="next"', links)
                url = match[1] if match else None
                if (
                    url
                    and not url.startswith(API + "?")
                    and not re.fullmatch(r"https://api\.github\.com/repositories/[0-9]+/releases\?[^#]+", url)
                ):
                    raise GithubUnavailable("Unexpected GitHub catalogue URL")
            entry = dict(records=records, fetched=time.time())
            state["catalog"] = entry
            return records, dict(cached=False, stale=False, fetched=entry["fetched"], retry_at=0, message="")
        except GithubUnavailable as exc:
            if entry is None:
                raise
            return entry["records"], dict(
                cached=True, stale=True, fetched=entry["fetched"], retry_at=state.get("retry_at", 0), message=str(exc)
            )


def version(value):
    if not re.fullmatch(VERSION, value):
        raise ValueError("Expected a stable Malcolm release version")
    return value


def metadata(tag, offline):
    if tag != "latest":
        version(tag)
    if offline:
        files = sorted(Path(offline).glob("release-*.json"))
        for ref in sorted((Path(__file__).resolve().parents[1] / "references").glob("release-*.json")):
            rv = ref.stem.removeprefix("release-")
            if (Path(offline) / f"malcolm-{rv}-docker_install.zip").is_file():
                files.append(ref)
        candidates = []
        for path in files:
            raw = json.loads(path.read_text())
            if not isinstance(raw, dict):
                continue
            v = raw.get("tag_name", "").removeprefix("v")
            if (
                re.fullmatch(VERSION, v)
                and (tag == "latest" or v == tag)
                and not raw.get("prerelease")
                and not raw.get("draft")
            ):
                candidates.append((tuple(map(int, v.split("."))), raw))
        if not candidates:
            raise ValueError(f"Official GitHub release JSON missing for {tag} in {offline}")
        raw = max(candidates, key=lambda pair: pair[0])[1]
    else:
        raw = online_metadata(tag)
    v = version(raw["tag_name"].removeprefix("v"))
    if (tag != "latest" and tag != v) or raw.get("prerelease") or raw.get("draft"):
        raise ValueError("Unexpected GitHub release")
    return v, raw


def asset(v, item):
    name = item["name"]
    digest = item.get("digest") or ""
    if not re.fullmatch("sha256:[a-f0-9]{64}", digest) or not isinstance(item["size"], int) or item["size"] <= 0:
        raise ValueError("Missing SHA-256 or size: " + name)
    return dict(size=item["size"], sha256=digest[7:], url=f"https://github.com/{REPO}/releases/download/v{v}/{name}")


def zip_asset(v, raw):
    name = f"malcolm-{v}-docker_install.zip"
    matched = [a for a in raw["assets"] if a["name"] == name]
    if len(matched) != 1:
        raise ValueError("Missing or duplicate application ZIP: " + name)
    return {name: asset(v, matched[0])}


def resolve(tag, profile, offline=None, current=None, allow_registry=False):
    v, raw = metadata(tag, offline)
    assets = zip_asset(v, raw)
    pattern = image_pattern(profile, v)
    for item in raw["assets"]:
        name = item["name"]
        if re.fullmatch(pattern, name):
            if name in assets:
                raise ValueError("Dubbele asset: " + name)
            assets[name] = asset(v, item)
    names = sorted(
        (k for k in assets if is_image(k, profile)),
        key=lambda n: int(n.rsplit(".", 1)[1]) if n.rsplit(".", 1)[1].isdigit() else 0,
    )
    bases = {n.split(".tar.xz")[0] for n in names}
    if not names and allow_registry and not offline:
        if current and current != v:
            _, base = metadata(current, offline)
            assets.update(zip_asset(current, base))
        return v, assets
    if len(bases) != 1:
        raise ValueError(f"No unique official {profile} image archive for {v}")
    if not (len(names) == 1 and names[0].endswith(".xz")):
        if any(n.endswith(".xz") for n in names):
            raise ValueError("Mixed complete archive and archive parts")
        indices = [int(n.rsplit(".", 1)[1]) for n in names]
        if indices != list(range(1, len(names) + 1)):
            raise ValueError("Incomplete or unordered archive parts")
    if current and current != v:
        _, base = metadata(current, offline)
        assets.update(zip_asset(current, base))
    return v, assets


def image_pattern(profile, v=None):
    if profile not in ("malcolm", "hedgehog"):
        raise ValueError("Invalid profile")
    ver = re.escape(version(v)) if v is not None else VERSION
    stems = [rf"{profile}_[A-Za-z0-9_]+", rf"{profile}-{ver}", rf"{profile}_{ver}"]
    if profile == "hedgehog":
        stems.append(rf"malcolm-{ver}_hedgehog")
    return rf"(?:{'|'.join(stems)})_images\.tar\.xz(?:\.[0-9]+)?"


def is_image(name, profile):
    return bool(re.fullmatch(image_pattern(profile), name))


def distribution_name(name):
    # Preserve the existing signed transfer protocol filename contract.
    name = re.sub(r"^malcolm-([0-9.]+)_hedgehog_", r"hedgehog_\1_", name, count=1)
    return re.sub(r"^(hedgehog|malcolm)-", r"\1_", name, count=1)


def original(names):
    return re.sub(r"(?<=\.xz)\.\d+$", "", names[0])


def available(folder=None, details=False, report=False):
    if folder is None:
        records, status = online_catalog()
        tags = set()
        methods = {}
        for item in records:
            tag = item.get("tag_name", "")
            if item.get("prerelease") or item.get("draft") or not re.fullmatch("v" + VERSION, tag):
                continue
            v = tag[1:]
            if not any(a["name"] == f"malcolm-{v}-docker_install.zip" for a in item["assets"]):
                continue
            tags.add(v)
            if details:
                methods[v] = {
                    profile: (
                        "GitHub archive"
                        if any(re.fullmatch(image_pattern(profile, v), a["name"]) for a in item["assets"])
                        else "GHCR check required"
                    )
                    for profile in ("malcolm", "hedgehog")
                }
        ordered = sorted(tags, key=lambda v: tuple(map(int, v.split("."))), reverse=True)
        values = [dict(version=v, **methods[v]) for v in ordered] if details else ordered
        return dict(versions=values, **status) if report else values
    folder = Path(folder)
    values = sorted(
        (
            p.name
            for p in folder.iterdir()
            if p.is_dir()
            and not p.is_symlink()
            and re.fullmatch(VERSION, p.name)
            and (p / f"malcolm-{p.name}-docker_install.zip").is_file()
        ),
        key=lambda v: tuple(map(int, v.split("."))),
        reverse=True,
    )
    return dict(versions=values, cached=False, stale=False, fetched=None, retry_at=0, message="") if report else values


def web_catalog():
    import sys

    try:
        source = json.load(sys.stdin)["source"]
        print(json.dumps(available(Path(source) if source else None, details=not bool(source), report=True)))
    except (ValueError, OSError, KeyError) as exc:
        sys.exit(str(exc))


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('web-catalog',))
    parser.parse_args()
    web_catalog()
