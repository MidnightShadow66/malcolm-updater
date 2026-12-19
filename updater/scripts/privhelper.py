"""The only long-running updater process with root rights. Small on purpose.

It listens on ``/run/malcolm-updater-priv/priv.sock`` (mode 0660, group of the installation user) and
accepts exactly one JSON request per connection from root or the installation user, verified with
SO_PEERCRED. Each operation validates its own arguments; there is no shell and no generic command.

Operations (Malcolm role): ``fw-apply``, ``fw-status``, ``tc-apply``, ``tc-remove``, ``link-speed``, plus the time
operations below. Hedgehog role: only ``ntp-apply``, ``ntp-status`` and ``tz-set``. The interface and
address the sensors connect to come from ``/etc/malcolm-updater/priv.json``, written by the installer
as root, never from a request.
"""

import json
import os
import pwd
import socket
import stat
import struct
import sys
from pathlib import Path

import firewall
import ntp
import shaping
from privileges import HELPER_SOCKET

CONFIG = Path("/etc/malcolm-updater/priv.json")


def load_config():
    info = CONFIG.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError(f"{CONFIG} must be a regular root-owned file, not writable by others")
    config = json.loads(CONFIG.read_text())
    if config["role"] not in ("malcolm", "hedgehog"):
        raise ValueError("Invalid helper role")
    return config


def handle(request, config):
    op = request.get("op")
    if op == "ntp-apply":
        servers, replace = request["servers"], request.get("replace", False)
        if not isinstance(servers, list) or type(replace) is not bool:
            raise ValueError("Invalid NTP request")
        return ntp.apply(servers, replace)
    if op == "ntp-status":
        return ntp.status()
    if op == "tz-set":
        return ntp.set_timezone(str(request["timezone"]))
    if config["role"] != "malcolm":
        raise ValueError("Operation not available on a Hedgehog")
    if op == "fw-apply":
        if not isinstance(request.get("rules"), list) or len(request["rules"]) > 2000:
            raise ValueError("Invalid rule list")
        return firewall.reconcile(request["rules"], config["iface"], config["address"])
    if op == "fw-status":
        return dict(firewall.status(), iface=config["iface"], address=config["address"])
    if op == "tc-apply":
        link = request.get("link_kbit") or shaping.link_speed(config["iface"])
        if not link:
            raise ValueError("Link speed unknown for this interface; enter the capacity manually")
        return shaping.apply(config["iface"], int(link), int(request["ceil_kbit"]))
    if op == "tc-remove":
        return shaping.remove(config["iface"])
    if op == "link-speed":
        return dict(iface=config["iface"], kbit=shaping.link_speed(config["iface"]))
    raise ValueError("Unknown operation")


def serve():
    config = load_config()
    ntp.REQUEST = ntp.QUEUE  # confined: ntpsec/time zone changes go through malcolm-updater-host
    allowed = {0, pwd.getpwnam(config["user"]).pw_uid}
    group = pwd.getpwnam(config["user"]).pw_gid
    if HELPER_SOCKET.exists() or HELPER_SOCKET.is_symlink():
        if not stat.S_ISSOCK(HELPER_SOCKET.lstat().st_mode):
            raise ValueError("Refusing to replace a non-socket path")
        HELPER_SOCKET.unlink()
    os.umask(0o177)  # the socket is created 0600, never briefly open before its chown and chmod
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(HELPER_SOCKET))
        os.chown(HELPER_SOCKET, 0, group)
        HELPER_SOCKET.chmod(0o660)
        listener.listen(8)
        # One request at a time: operations are short and must not interleave (UFW, ntp.conf, tc).
        while True:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(30)
                try:
                    _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid not in allowed:
                        raise PermissionError("Caller not allowed")
                    data = b""
                    while not data.endswith(b"\n") and len(data) <= 65536:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        data += chunk
                    reply = handle(json.loads(data), config)
                except Exception as exc:  # report every failure to the caller; the helper keeps running
                    reply = dict(error=str(exc) or type(exc).__name__)
                try:
                    conn.sendall(json.dumps(reply).encode())
                except OSError:
                    pass


if __name__ == "__main__":
    if os.geteuid() != 0:
        sys.exit("privhelper must run as root")
    serve()
