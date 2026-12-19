"""Authenticated updater backend, exposed only via Malcolm nginx over a Unix socket.

Runs as the Malcolm installation user (systemd ``malcolm-updater-web.service``), never as root.
The socket's group is the nginx worker group, which the unit adds as a supplementary group.
"""

import hashlib
import hmac
import secrets
import time
import threading
import http.server
import json
import mimetypes
import os
from pathlib import Path
import re
import socketserver
import subprocess

from privileges import as_user

APP = Path(__file__).resolve().parents[1]
READ = {
    "releases",
    "status",
    "targets",
    "storage",
    "compression-settings",
    "audit-review",
    "sensors",
    "enrollment",
    "settings",
    "profiles",
    "trust-profile",
    "groups",
    "management-log",
}
WRITE = {
    "release-grant",
    "release-grant-install",
    "release-install",
    "sensor-preview",
    "sensor-enroll",
    "sensor-revoke",
    "sensor-remove",
    "sensor-address",
    "pending-approve",
    "pending-reject",
    "decision",
    "release-delete",
    "compression-save",
    "settings-save",
    "window-open",
    "window-close",
    "profile-save",
    "profile-delete",
    "policy-assign",
    "group-create",
    "group-rename",
    "group-delete",
    "group-assign",
}

STATE = Path("/var/lib/malcolm-updater/web")
sessions = {}
lock = threading.Lock()
attempts = []
# Short-lived cache for 'status' and 'targets' only, shared by authenticated sessions. Never cache
# authorization or mutation decisions; writes clear it. The bridge still validates every write.
cache = {}
cache_lock = threading.Lock()
cache_generation = 0
read_locks = {key: threading.Lock() for key in ('status', 'targets')}


def invalidate():
    global cache_generation
    with cache_lock:
        cache.clear()
        cache_generation += 1


last_warning = {}  # per bridge command or periodic task: the warning text last written to the journal


def warn_once(source, text):
    """Write ``text`` to the journal unless ``source`` reported exactly the same last time.

    The UI polls every few seconds; an unreadable file must not fill the journal.
    """
    if text and last_warning.get(source) != text:
        print(f"{source}: {text}", flush=True)
    last_warning[source] = text


def journal_warnings(args, result):
    """A successful bridge call may still report a problem on stderr; keep it in the journal."""
    if result.returncode == 0:
        warn_once(args[0], result.stderr.decode(errors="replace").strip()[-2000:])


def bridge_result(args, cmd, data):
    key = args[0] if len(args) == 1 and args[0] in read_locks and not data else None
    if key is None:
        mutating = args[0] in WRITE or args[0] == 'start'
        if mutating:
            invalidate()
        try:
            result = subprocess.run(cmd, cwd=APP / 'scripts', input=data.encode(), capture_output=True, timeout=3650)
            journal_warnings(args, result)
            return result
        finally:
            if mutating:
                invalidate()
    with read_locks[key]:
        with cache_lock:
            entry = cache.get(key)
            generation = cache_generation
            if entry and time.monotonic() < entry[0]:
                return entry[1]
        result = subprocess.run(cmd, cwd=APP / 'scripts', input=b'', capture_output=True, timeout=20)
        journal_warnings(args, result)
        if result.returncode == 0:
            try:
                value = json.loads(result.stdout)
                ttl = (3 if value.get('active') else 20) if key == 'status' else 15
                with cache_lock:
                    if generation == cache_generation:
                        cache[key] = (time.monotonic() + ttl, result)
            except (ValueError, TypeError, AttributeError):
                pass
        return result


def login(name, password):
    with lock:
        now = time.monotonic()
        # At most 10 sign-in attempts a minute in total (not per client: all arrive through nginx).
        attempts[:] = [v for v in attempts if now - v < 60]
        if len(attempts) >= 10:
            return None
        attempts.append(now)
        cfg = json.loads((STATE / "account.json").read_text())
        computed = hashlib.scrypt(password.encode(), salt=bytes.fromhex(cfg["salt"]), n=16384, r=8, p=1)
        if name != "updater-admin" or not hmac.compare_digest(computed.hex(), cfg["hash"]):
            return None
        token = secrets.token_urlsafe(32)
        for key in list(sessions):
            if sessions[key] <= now:
                del sessions[key]
        sessions[token] = float("inf")  # valid until sign-out or a restart of the backend
        return token


class Handler(http.server.BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(30)
        super().setup()

    def log_message(self, *args):
        pass

    def reply(self, status, data, mime="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.close_connection = True
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def valid_host(self):
        # The Origin check compares against Host, so Host must be a plain host[:port].
        return re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", self.headers.get("Host", "")) is not None

    def do_GET(self):
        if not self.valid_host():
            return self.reply(403, b"Unknown host")
        name = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}.get(self.path)
        if not name:
            return self.reply(404, b"")
        self.reply(200, (APP / "web" / name).read_bytes(), mimetypes.guess_type(name)[0] + "; charset=utf-8")

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        # CSRF: a cross-site request cannot send both a same-origin Origin and the custom X-Updater header.
        if (
            not self.valid_host()
            or self.path != "/api"
            or self.headers.get("Origin") != "https://" + self.headers["Host"]
            or self.headers.get("X-Updater") != "1"
        ):
            return self.reply(403, b"Origin rejected")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 65536:  # bulk selections and full policies fit; anything larger is refused
                raise ValueError("Invalid input")
            body = json.loads(self.rfile.read(n))
            args = body["args"]
            data = body.get("input") or ""
            if not isinstance(args, list) or not args or not all(isinstance(x, str) for x in args):
                raise ValueError("Invalid action")
            token = self.headers.get("X-Updater-Session", "")
            admin = sessions.get(token, 0) > time.monotonic()
            if args == ["login"]:
                if not isinstance(data, dict):
                    return self.reply(400, b"Sign-in required")
                value = login(data.get("user", ""), data.get("password", ""))
                return self.reply(200, value.encode()) if value else self.reply(403, b"Sign-in denied or rate limited")
            if args == ["logout"]:
                sessions.pop(token, None)
                return self.reply(200, b"")
            # Independent updater authentication remains mandatory behind Malcolm nginx.
            if not admin:
                if args == ["status"]:
                    return self.reply(
                        200,
                        json.dumps(
                            dict(admin=False, rows=[], release_states=[], active=False, output="", question=None)
                        ).encode(),
                    )
                return self.reply(403, b"Administrator sign-in required")
            read = len(args) == 1 and args[0] in READ
            write = (len(args) == 1 and args[0] in WRITE) or (
                len(args) == 2 and args[0] == "start" and args[1] in {"5", "6", "7", "8", "9", "10", "11", "12", "13"}
            )
            if not read and not (admin and write):
                return self.reply(403, b"Administrator access required")
            cmd = ["/usr/bin/python3", "-B", str(APP / "scripts/webbridge.py"), *args]
            if args == ["releases"]:
                cmd = as_user(["/usr/bin/python3", "-I", "-B", str(APP / "scripts/release.py"), "web-catalog"])
            if args == ["audit-review"]:
                cmd = as_user(["/usr/bin/python3", "-B", str(APP / "scripts/audit_review.py"), "--web"])
            result = bridge_result(args, cmd, data)
            if args == ["status"] and result.returncode == 0:
                status = json.loads(result.stdout)
                status["admin"] = admin
                if isinstance(status.get("clock"), dict):
                    status["clock"]["epoch"] = time.time()  # the status itself may come from the cache
                if not admin:
                    status["output"] = ""
                    status["question"] = None
                return self.reply(200, json.dumps(status).encode())
            self.reply(
                200 if not result.returncode else 400, result.stdout if not result.returncode else result.stderr[-2000:]
            )
        except (BrokenPipeError, ConnectionResetError):
            return
        except (KeyError, TypeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
            try:
                self.reply(400, str(exc).encode())
            except (BrokenPipeError, ConnectionResetError):
                pass


def every_minute(label, command, timeout):
    """Run ``command`` once a minute for ever; the caller starts one thread per periodic task.

    A failure or a timeout is logged and the next run still comes, so one task never stops another.
    The tasks keep no state of their own: after a restart they go on from the files.
    """
    while True:
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
            if result.returncode:
                print(f"{label} failed: " + result.stderr.strip()[-500:], flush=True)
            else:  # events and warnings of a successful run
                warn_once(label, result.stderr.strip()[-2000:])
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"{label} failed: {exc}", flush=True)
        time.sleep(60)


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, address, handler):
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(address, handler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


if __name__ == "__main__":
    import stat

    path = Path('/run/malcolm-updater-proxy/web.sock')
    gid = int((STATE / 'proxy-gid').read_text())
    if gid < 0:
        raise ValueError('Invalid nginx worker GID')
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise ValueError('Refusing to overwrite non-socket path')
        path.unlink()
    os.umask(0o177)  # the socket is created 0600, never briefly open before its chown and chmod

    # Re-apply the allow-list (sensor address changes, window expiry, reboots).
    firewall = ["/usr/bin/python3", "-B", str(APP / "scripts/access.py")]
    # Sign installations that follow a Download & install approval.
    installs = ["/usr/bin/python3", "-B", str(APP / "scripts/webbridge.py"), "auto-install"]
    for task in (("firewall reconcile", firewall, 180), ("auto-install", installs, 600)):
        threading.Thread(target=every_minute, args=task, daemon=True).start()
    with Server(str(path), Handler) as server:
        os.chown(path, -1, gid)  # allowed: the unit grants this group as a supplementary group
        path.chmod(0o660)
        server.serve_forever()
