"""Mount the Debian host's packaged Python runtime read-only into the sender container."""

import json
from pathlib import Path
import re
import subprocess


def override(app, base, host):
    from setup import write

    dest = base / "runtime-compose.json"
    if not host:
        write(dest, b'{"services":{}}')
        return dest
    subprocess.run(
        ["/usr/bin/python3", "-I", "-c", "import ssl, sqlite3, sys; sys.exit(sys.version_info < (3,11))"], check=True
    )
    python = Path("/usr/bin/python3").resolve(strict=True)
    std = Path(
        subprocess.check_output(
            [python, "-I", "-c", "import sysconfig; print(sysconfig.get_path('stdlib'))"], text=True
        ).strip()
    )
    openssl = Path("/usr/bin/openssl")
    modules = [*std.glob("lib-dynload/*.so")]
    libs = set()
    for binary in [python, openssl, *modules]:
        output = subprocess.check_output(["ldd", binary], text=True)
        if "not found" in output:
            if binary in (python, openssl):
                raise ValueError(f"Incomplete dependencies for {binary}")
        libs.update(re.findall(r"(?:=>\s+|^\s*)(/\S+)\s+\(", output, re.M))
    # The zone database lets the sender evaluate transfer windows in Malcolm's local time zone.
    paths = {str(python), str(std), str(openssl), "/usr/share/zoneinfo", *libs}
    volumes = [
        dict(type="bind", source=str(Path(p).resolve(strict=True)), target=p, read_only=True) for p in sorted(paths)
    ]
    for name in (
        "policy_server.py",
        "transfer_policy.py",
        "catalog.py",
        "transfer_guard.py",
        "agent_wire.py",
        "enrollment_code.py",
    ):
        volumes.append(dict(type="bind", source=str(app / "scripts" / name), target="/app/" + name, read_only=True))
    service = {"entrypoint": [str(python), "-B", "-E", "-s", "/app/policy_server.py"], "volumes": volumes}
    data = {"services": {"updater": service}}
    write(dest, json.dumps(data).encode())
    return dest
