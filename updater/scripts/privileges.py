"""Who runs what: the installation user for all normal work, root only through the privileged helper.

The Malcolm or Hedgehog installation directory is owned by its installation user (PUID, usually 1000).
Every updater process except ``privhelper.py`` runs as that user. Code that may still be started as root
(an operator using ``su``, or the one-time installer) wraps commands with :func:`as_user`, so the work
itself never runs as root. Root-only operations go through :func:`priv_call` to the helper socket.
"""

import json
import os
import pwd
import socket
from pathlib import Path

HELPER_SOCKET = Path("/run/malcolm-updater-priv/priv.sock")
ROOTS = (Path("/home/malcolm/Malcolm"), Path("/home/sensor/Malcolm"))


def installation_root():
    """Return the single existing Malcolm/Hedgehog installation directory."""
    roots = [p for p in ROOTS if (p / "config/process.env").is_file()]
    if len(roots) != 1:
        raise ValueError("Expected exactly one Malcolm or Hedgehog installation")
    return roots[0]


def installation_user(root=None):
    """The owner of the installation directory; refuses a root-owned installation."""
    user = pwd.getpwuid((Path(root) if root else installation_root()).stat().st_uid)
    if user.pw_uid == 0:
        raise ValueError("The Malcolm directory is owned by root; check the installation user")
    return user


def as_user(command, root=None, env=None):
    """Prefix ``command`` so it runs as the installation user.

    Already running as that user: the command is returned unchanged. Running as root: ``runuser``
    (util-linux, always present) switches user without depending on a sudo policy. Any other user is
    refused, because it could not reach the installation's files and Docker anyway.
    """
    user = installation_user(root)
    if os.geteuid() == user.pw_uid:
        return list(command)
    if os.geteuid() != 0:
        raise PermissionError(f"Run as {user.pw_name} or root")
    prefix = ["/usr/sbin/runuser", "-u", user.pw_name, "--"]
    if env:
        prefix += ["/usr/bin/env", *(f"{k}={v}" for k, v in env.items())]
    return prefix + list(command)


def priv_call(operation, timeout=60, **arguments):
    """Send one request to the privileged helper and return its JSON answer.

    The helper accepts a fixed set of operations and validates every argument itself; this function
    only frames the request. Errors from the helper are raised as ValueError with its message.
    """
    request = json.dumps(dict(op=operation, **arguments)).encode()
    if len(request) > 65536:
        raise ValueError("Helper request too large")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(HELPER_SOCKET))
        sock.sendall(request + b"\n")
        sock.shutdown(socket.SHUT_WR)
        data = b"".join(iter(lambda: sock.recv(65536), b""))
    reply = json.loads(data or b"{}")
    if "error" in reply:
        raise ValueError(reply["error"])
    return reply
