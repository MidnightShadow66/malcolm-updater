#!/usr/bin/env python3
"""Integration tests: Malcolm's sender (scripts/policy_server.py) and the Rust client as real processes, with
ephemeral test PKI. UPDATER_TEST_BINARY names the client binary (default: the debug build)."""
import hashlib
import json
import lzma
import os
from pathlib import Path
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import unittest

PROJECT = Path(__file__).resolve().parents[1]
BINARY = Path(os.environ.get("UPDATER_TEST_BINARY", PROJECT / "target/debug/malcolm-updater")).resolve()
SCRIPTS = PROJECT.parent / "scripts"
# 0.7.16 for the mixed-version tests (0.7.17 changed the protocol): its scripts/ and its client binary, e.g.
# from `git archive f0a1aa2`. Those tests are skipped without them, as in the package build.
OLD_SCRIPTS = os.environ.get("UPDATER_TEST_0716_SCRIPTS")
OLD_BINARY = os.environ.get("UPDATER_TEST_0716_BINARY")
needs_0716 = unittest.skipUnless(OLD_SCRIPTS and OLD_BINARY, "set UPDATER_TEST_0716_SCRIPTS and _BINARY")


class Relay:
    """TCP relay in front of the sender: counts the connections it carries and can cut the first one after
    ``cut_after`` bytes towards the client, as a dropped link would."""

    def __init__(self, target, cut_after=None):
        self.target, self.cut_after, self.connections = target, cut_after, 0
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.address = self.listener.getsockname()
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            server = socket.create_connection(self.target)
            cut, self.cut_after = self.cut_after, None
            threading.Thread(target=self.pump, args=(client, server, None), daemon=True).start()
            threading.Thread(target=self.pump, args=(server, client, cut), daemon=True).start()

    @staticmethod
    def pump(source, sink, cut):
        sent = 0
        try:
            while data := source.recv(65536):
                if cut is not None and sent + len(data) >= cut:
                    break
                sink.sendall(data)
                sent += len(data)
        except OSError:
            pass
        for end in (source, sink):
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self):
        self.listener.close()


class TransferTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.catalog = self.root / "catalog"
        self.receipts = self.root / "receipts"
        self.receipts.mkdir()
        (self.receipts / "locks").mkdir()
        self.children = []
        self.addCleanup(self.stop_children)
        self.openssl(
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-subj",
            "/CN=Test CA",
            "-days",
            "1",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-addext",
            "subjectKeyIdentifier=hash",
            "-keyout",
            "ca.key",
            "-out",
            "ca.pem",
        )
        for name, purpose in (("host", "serverAuth"), ("sensor", "clientAuth"), ("unknown", "clientAuth")):
            self.issue(name, purpose)
        self.openssl("genpkey", "-algorithm", "ED25519", "-out", "sign.key")
        self.public_key = self.openssl("pkey", "-in", "sign.key", "-pubout", "-outform", "DER")[-32:].hex()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.address = probe.getsockname()
        self.payload = lzma.compress(os.urandom(290_000))
        self.archive = self.root / "hedgehog_test_abcdef_images.tar.xz"
        self.archive.write_bytes(self.payload)
        import platform

        self.architecture = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
        self.release = self.command(
            "package",
            "--archive",
            self.archive,
            "--product",
            "hedgehog",
            "--architecture",
            self.architecture,
            "--expected-sha256",
            hashlib.sha256(self.payload).hexdigest(),
            "--key",
            self.root / "sign.key",
            "--version",
            "26.10.0",
            "--chunk-bytes",
            "65536",
        ).strip()
        self.command(
            "approve",
            "--manifest",
            self.release,
            "--sensor",
            "lab-1",
            "--certificate",
            self.root / "sensor.pem",
            "--expires",
            "2099-01-01T00:00:00+00:00",
        )
        self.host = self.start_host()

    def issue(self, name, purpose):
        self.openssl(
            "req",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-subj",
            f"/CN={name}",
            "-keyout",
            f"{name}.key",
            "-out",
            f"{name}.csr",
        )
        (self.root / "extensions").write_text(
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature\n"
            "subjectKeyIdentifier=hash\n"
            "authorityKeyIdentifier=keyid:always\n"
            f"extendedKeyUsage={purpose}\nsubjectAltName=DNS:{name}\n"
        )
        self.openssl(
            "x509",
            "-req",
            "-in",
            f"{name}.csr",
            "-CA",
            "ca.pem",
            "-CAkey",
            "ca.key",
            "-CAcreateserial",
            "-days",
            "1",
            "-extfile",
            "extensions",
            "-out",
            f"{name}.pem",
        )

    def openssl(self, *args):
        return subprocess.check_output(["openssl", *args], cwd=self.root, stderr=subprocess.PIPE)

    def command(self, *args):
        return subprocess.check_output(
            ["python3", PROJECT.parent / "scripts/catalog.py", "--root", self.catalog, *args], text=True
        )

    def launch(self, profile, identity, program=None, **settings):
        malcolm_profile = {"host": "malcolm", "client": "hedgehog"}[profile]
        env = dict(
            os.environ,
            UPDATER_RECEIPTS=str(self.receipts),
            MALCOLM_PROFILE=malcolm_profile,
            TLS_KEY=str(self.root / f"{identity}.key"),
            TLS_CERT=str(self.root / f"{identity}.pem"),
            TLS_CA=str(self.root / "ca.pem"),
            SIGNING_PUBLIC_KEY_HEX=self.public_key,
            **settings,
        )
        path = self.root / f"{profile}.log"
        command = program or (["python3", SCRIPTS / "policy_server.py"] if profile == "host" else [BINARY])
        with path.open("ab", buffering=0) as log:
            process = subprocess.Popen(command, env=env, stdout=log, stderr=log)
        self.children.append(process)
        return process

    def start_host(self, scripts=SCRIPTS):
        # Production always has settings.json (the web backend writes it); 0.7.0-0.7.7 deadlocked then.
        self.catalog.mkdir(exist_ok=True)
        settings = self.catalog / "settings.json"
        if not settings.exists():
            settings.write_text('{"timezone": "UTC", "share_pct": 50, "link_kbit": 0, "max_transfers": 32}')
        host = self.launch(
            "host",
            "host",
            ["python3", Path(scripts) / "policy_server.py"],
            UPDATER_LISTEN=f"{self.address[0]}:{self.address[1]}",
            UPDATER_DATA=str(self.catalog),
        )

        def listening():
            with socket.create_connection(self.address, timeout=0.1):
                return True

        self.wait(listening)
        return host

    def start_client(self, installed="26.06.0", identity="sensor", binary=BINARY, address=None, **options):
        address = address or self.address
        return self.launch(
            "client",
            identity,
            [binary],
            UPDATER_ADDRESS=f"{address[0]}:{address[1]}",
            UPDATER_SERVER_NAME="host",
            UPDATER_DATA=str(self.root / "state"),
            INSTALLED_VERSION=installed,
            POLL_SECONDS="1",
            **options,
        )

    def limit(self, rate=0, days=tuple(range(7)), start="00:00", end="24:00", mb_day=0):
        """A policy for the test sensor: one download window (default: always), paced by the sender at
        ``rate`` kbit/s, with an optional daily cap in MB."""
        window = dict(type="download", days=list(days), start=start, end=end, rate=rate, unit="kbit", mb=0)
        policy = dict(windows=[window], capacity_kbit=0, mb_day=mb_day, mb_month=0, billing_day=1, yield_traffic=True,
                      dscp=True, keep_previous=True, drop_archive=True)  # fmt: skip
        (self.catalog / "policies").mkdir(exist_ok=True)
        (self.catalog / "policies" / (self.fingerprint("sensor") + ".json")).write_text(json.dumps(policy))

    def stop_children(self):
        for child in reversed(self.children):
            self.stop(child)

    @staticmethod
    def stop(child):
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)

    def wait(self, check, timeout=20):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if check():
                    return
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        logs = {path.name: path.read_text() for path in self.root.glob("*.log")}
        self.fail(f"timed out: {logs}")

    def request(self, identity, **body):
        context = ssl.create_default_context(cafile=str(self.root / "ca.pem"))
        context.verify_flags |= ssl.VERIFY_X509_STRICT
        if identity:
            context.load_cert_chain(self.root / f"{identity}.pem", self.root / f"{identity}.key")
        with socket.create_connection(self.address, timeout=3) as sock:
            with context.wrap_socket(sock, server_hostname="host") as tls, tls.makefile("rb") as reader:
                raw = json.dumps(body).encode()
                tls.sendall(struct.pack(">I", len(raw)) + raw)
                length = reader.read(4)
                if not length:
                    raise EOFError("TLS peer closed before framing")
                return reader.read(struct.unpack(">I", length)[0])

    def test_certificate_binding_and_request_scope(self):
        self.assertEqual(self.request("unknown", operation="poll"), b"")
        with self.assertRaises((ssl.SSLError, ConnectionResetError, EOFError)):
            self.request(None, operation="poll")
        with self.assertRaises(EOFError):
            self.request("sensor", operation="chunk", manifest="0" * 64, index=0)
        self.assertIn("signature_hex", json.loads(self.request("sensor", operation="poll")))

    def test_enrollment_fetch_without_client_certificate(self):
        request_id = "a" * 64
        folder = self.catalog / "enrollment"
        folder.mkdir()
        response = json.dumps({"sensor": "sensor", "expires": int(time.time()) + 600}).encode()
        (folder / (request_id + ".json")).write_bytes(response)
        self.assertEqual(self.request(None, operation="enroll", id=request_id), response)
        self.assertEqual(self.request(None, operation="enroll", id="b" * 64), b"")

    def test_active_chunk_prevents_catalogue_deletion(self):
        import threading, fcntl

        fp = hashlib.sha256(self.openssl('x509', '-in', 'sensor.pem', '-outform', 'DER')).hexdigest()
        folder = self.catalog / 'policies'
        folder.mkdir(exist_ok=True)
        (folder / (fp + '.json')).write_text(json.dumps(dict(windows=[], kbit_s=128, mb_hour=0, mb_day=0, mb_week=0)))
        result = []
        errors = []

        def receive():
            try:
                result.append(self.request('sensor', operation='chunk', manifest=self.release, index=0))
            except Exception as exc:
                errors.append(exc)

        # The test client's existing 3 s socket timeout is per read, and the sender streams blocks.
        t = threading.Thread(target=receive, daemon=True)
        t.start()
        self.wait(lambda: (self.receipts / (fp + '-' + self.release + '.transfer.json')).is_file())
        with (self.receipts / 'locks' / self.release).open('rb') as lock:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        t.join(12)
        self.assertFalse(t.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result, [self.payload[:65536]])
        with (self.receipts / 'locks' / self.release).open('rb') as lock:
            # TLS can deliver the final byte before the worker releases its lock.
            self.wait(lambda: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB) is None, timeout=3)

    def test_resume_after_restart(self):
        # Malcolm paces at 512 kbit/s (about one 64 KiB chunk per second), so both sides can be stopped mid-way.
        self.limit(rate=512)
        client = self.start_client()
        state = self.root / "state" / self.release
        self.wait(lambda: json.loads((state / "offset.json").read_text()) >= 1)
        self.stop(client)
        self.stop(self.host)
        checkpoint = json.loads((state / "offset.json").read_text())
        before = len((self.root / "host.log").read_text().splitlines())
        (self.catalog / "policies" / (self.fingerprint("sensor") + ".json")).unlink()
        self.host = self.start_host()
        self.start_client()
        result = state / self.archive.name
        self.wait(result.is_file)
        self.assertEqual(result.read_bytes(), self.payload)
        events = [json.loads(line) for line in (self.root / "host.log").read_text().splitlines()[before:]]
        # Resumed at the checkpoint: verified chunks are not fetched again.
        self.assertEqual(
            [e["data"]["index"] for e in events if e["event"] == "chunk_served"], list(range(checkpoint, 5))
        )

    def test_client_ignores_retired_limit_settings(self):
        # updater-client.env of a Hedgehog before 0.7.16 may still hold these until the installer removes them.
        retired = dict(TRANSFER_BITS_PER_SECOND="8192", BYTES_PER_HOUR="1", BYTES_PER_DAY="1", BYTES_PER_MONTH="1")
        self.start_client(TRANSFER_WINDOW_UTC="00:00-00:01", **retired)
        result = self.root / "state" / self.release / self.archive.name
        self.wait(result.is_file, timeout=10)
        self.assertEqual(result.read_bytes(), self.payload)
        self.assertFalse((self.root / "state" / "budget.json").exists())

    def test_corruption_rejected(self):
        target = self.catalog / "releases" / self.release / self.archive.name
        with target.open("r+b") as out:
            out.write(b"corrupt")
        self.start_client()
        self.wait(lambda: "catalog chunk failed integrity check" in (self.root / "host.log").read_text())
        self.assertFalse((self.root / "state" / self.release / self.archive.name).exists())

    def test_manifest_signature_rejected(self):
        target = self.catalog / "releases" / self.release / "envelope.json"
        envelope = json.loads(target.read_text())
        envelope["signature_hex"] = "00" * 64
        target.write_text(json.dumps(envelope))
        with self.assertRaises(EOFError):
            self.request("sensor", operation="poll")

    def test_downgrade_rejected(self):
        self.start_client(installed="26.11.0")
        self.wait(lambda: "would downgrade" in (self.root / "client.log").read_text())
        self.assertFalse((self.root / "state" / self.release).exists())

    def test_preflight_classifies_patched_images_and_checks_disk(self):
        package = self.catalog / "releases" / self.release
        public = self.root / "sign.pub"
        public.write_bytes(self.openssl("pkey", "-in", "sign.key", "-pubout"))
        inventory = self.root / "inventory.json"
        tag = "ghcr.io/idaholab/malcolm/htadmin:26.10.0"
        inventory.write_text(
            json.dumps({tag: "sha256:6e493bff0db4a93a00833d506804e745c3bfc1e4e8966414b8bf49efc4c5d528"})
        )
        command = [
            "python3",
            str(PROJECT / "scripts/preflight.py"),
            "--package",
            str(package),
            "--public-key",
            str(public),
            "--product",
            "hedgehog",
            "--arch",
            self.architecture,
            "--installed",
            "26.06.0",
            "--docker-data-root",
            str(self.root),
            "--inventory",
            str(inventory),
            "--required-free-bytes",
        ]
        valid = json.loads(subprocess.check_output([*command, "1"]))
        self.assertEqual(valid["image_classification"][tag], "known_local_patch")
        self.assertFalse(valid["installation_authorized"])
        insufficient = subprocess.run([*command, str(2**80)], capture_output=True, text=True)
        self.assertNotEqual(insufficient.returncode, 0)
        self.assertIn("insufficient Docker filesystem capacity", insufficient.stderr)

    def test_missing_or_invalid_malcolm_profile(self):
        env = os.environ.copy()
        env.pop("MALCOLM_PROFILE", None)
        for profile, message in (
            (None, "missing MALCOLM_PROFILE"),
            ("unexpected", "MALCOLM_PROFILE must be malcolm or hedgehog"),
            ("malcolm", "on Malcolm the sender is policy_server.py"),  # the binary has no host mode since 0.7.16
        ):
            with self.subTest(profile=profile):
                if profile is not None:
                    env["MALCOLM_PROFILE"] = profile
                result = subprocess.run([BINARY], env=env, capture_output=True, text=True, timeout=3)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

    def test_staging_receipt_is_bound_to_sensor_and_download(self):
        self.start_client()
        self.wait(
            lambda: len(
                [p for p in self.receipts.glob("*.json") if not p.name.endswith((".progress.json", ".transfer.json"))]
            )
            == 1
        )
        (receipt,) = [
            p for p in self.receipts.glob("*.json") if not p.name.endswith((".progress.json", ".transfer.json"))
        ]
        record = json.loads(receipt.read_text())
        self.assertEqual(record["manifest"], self.release)
        self.assertEqual(record["sha256"], hashlib.sha256(self.payload).hexdigest())
        self.assertEqual(record["sensor"], "lab-1")
        self.assertEqual(
            self.request("unknown", operation="staged", manifest=self.release, sha256=record["sha256"]), b""
        )
        with self.assertRaises(EOFError):
            self.request("sensor", operation="staged", manifest=self.release, sha256="0" * 64)

    def test_approval_expiry(self):
        path = next((self.catalog / "approvals").glob("*.json"))
        grant = json.loads(path.read_text())
        grant["expires_unix"] = 1
        path.write_text(json.dumps(grant))
        self.assertEqual(self.request("sensor", operation="poll"), b"")

    def test_rate_256_kbit(self):
        # The rate of the Hedgehog's download window, enforced by Malcolm's sender.
        self.limit(rate=256)
        start = time.monotonic()
        self.start_client()
        self.wait((self.root / "state" / self.release / self.archive.name).is_file)
        self.assertGreaterEqual(time.monotonic() - start, len(self.payload) * 8 / 256000)

    # Receipt convergence (0.6.1). The sensor keeps its download state; Malcolm's view may lag or be lost.
    def fingerprint(self, identity):
        return hashlib.sha256(self.openssl("x509", "-in", f"{identity}.pem", "-outform", "DER")).hexdigest()

    def receipt(self, identity="sensor"):
        return self.receipts / (self.fingerprint(identity) + "-" + self.release + ".json")

    def served(self):
        events = [json.loads(line) for line in (self.root / "host.log").read_text().splitlines()]
        return [e["data"]["index"] for e in events if e["event"] == "chunk_served"]

    def staged_download(self):
        client = self.start_client()
        ack = self.root / "state" / self.release / "receipt-ack"
        self.wait(lambda: ack.is_file() and self.receipt().is_file())
        self.stop(client)
        self.assertEqual(self.served(), list(range(5)))
        return ack

    def test_receipt_reply_lost_before_ack(self):
        ack = self.staged_download()
        ack.unlink()
        self.start_client()
        self.wait(ack.is_file)
        self.assertEqual(json.loads(self.receipt().read_text())["sensor"], "lab-1")
        self.assertEqual(self.served(), list(range(5)))

    def test_malcolm_restore_loses_receipt_but_sensor_keeps_state(self):
        self.staged_download()
        self.receipt().unlink()
        self.start_client()
        self.wait(self.receipt().is_file, timeout=10)
        record = json.loads(self.receipt().read_text())
        self.assertEqual((record["manifest"], record["sensor"]), (self.release, "lab-1"))
        self.assertEqual(self.served(), list(range(5)))

    def test_new_enrollment_identity_with_kept_download_state(self):
        self.staged_download()
        self.issue("sensor2", "clientAuth")
        self.command(
            "approve",
            "--manifest",
            self.release,
            "--sensor",
            "lab-1",
            "--certificate",
            self.root / "sensor2.pem",
            "--expires",
            "2099-01-01T00:00:00+00:00",
        )
        self.start_client(identity="sensor2")
        self.wait(self.receipt("sensor2").is_file, timeout=10)
        self.assertEqual(json.loads(self.receipt("sensor2").read_text())["fingerprint"], self.fingerprint("sensor2"))
        self.assertEqual(self.served(), list(range(5)))

    def test_existing_receipt_is_not_rewritten_on_repeat_report(self):
        self.staged_download()
        before = self.receipt().read_bytes()
        client = self.start_client()
        time.sleep(2.5)
        self.stop(client)
        self.assertEqual(self.receipt().read_bytes(), before)

    def test_revoked_approval_is_not_reported_again(self):
        self.staged_download()
        self.receipt().unlink()
        (self.catalog / "approvals" / (self.fingerprint("sensor") + ".json")).unlink()
        client = self.start_client()
        time.sleep(2.5)
        self.stop(client)
        self.assertFalse(self.receipt().exists())

    # 0.7: enrollment window, download windows, sensor reports.
    def test_announce_only_while_window_open(self):
        import base64

        self.openssl(
            "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-out", self.root / "new.key"
        )
        csr = self.openssl("req", "-new", "-key", self.root / "new.key", "-subj", "/CN=hh-new").decode()
        raw = json.dumps(dict(sensor="hh-new", csr=csr, server="host", address="127.0.0.1", sensor_address="127.0.0.1",
                              nonce="2" * 32, expires=int(time.time()) + 600)).encode()  # fmt: skip
        encoded = base64.urlsafe_b64encode(raw).decode()
        window = self.catalog / "enrollment-window.json"
        window.write_text(json.dumps(dict(expires_unix=int(time.time()) + 600, networks=["10.0.0.0/8"])))
        self.assertEqual(self.request(None, operation="announce", request=encoded), b"")  # not from 127/8
        window.write_text(json.dumps(dict(expires_unix=int(time.time()) + 600, networks=["127.0.0.0/8"])))
        self.assertEqual(self.request(None, operation="announce", request=encoded), b"pending")
        record = json.loads((self.receipts / "pending" / (hashlib.sha256(raw).hexdigest() + ".json")).read_text())
        self.assertEqual((record["sensor"], record["observed"]), ("hh-new", "127.0.0.1"))
        self.assertRegex(record["verification"], r"^[0-9]{4} · [0-9]{4}$")
        window.write_text(json.dumps(dict(expires_unix=int(time.time()) - 1, networks=["127.0.0.0/8"])))
        self.assertEqual(self.request(None, operation="announce", request=encoded), b"")

    def test_download_waits_outside_download_window(self):
        today = time.gmtime().tm_wday
        closed = dict(type="download", days=[(today + 3) % 7], start="00:00", end="24:00", rate=0, unit="kbit", mb=0)
        policy = dict(windows=[closed], capacity_kbit=0, mb_day=0, mb_month=0, billing_day=1, yield_traffic=True,
                      dscp=True, keep_previous=True, drop_archive=True)  # fmt: skip
        (self.catalog / "policies").mkdir(exist_ok=True)
        (self.catalog / "policies" / (self.fingerprint("sensor") + ".json")).write_text(json.dumps(policy))
        client = self.start_client()
        time.sleep(2.5)
        self.stop(client)
        self.assertEqual(self.served(), [])
        self.assertFalse((self.root / "state" / self.release / "receipt-ack").exists())
        # 0.7.17: a pause until the window opens (three days ahead, so the 3600 s maximum), not an error.
        self.assertEqual(
            [e["data"] for e in self.events("transfer_paused")], [{"reason": "window", "retry_after": 3600}]
        )
        self.assertEqual(self.events("client_retry"), [])

    def test_agent_status_records_address_disk_and_clock(self):
        (self.catalog / "agents").mkdir(exist_ok=True)
        (self.catalog / "agents" / (self.fingerprint("sensor") + ".json")).write_text(json.dumps({"sensor": "lab-1"}))
        reply = self.request(
            "sensor",
            operation="agent_status",
            version="26.06.1",
            disk={"docker_free": 5, "x": 1},
            clock=time.time() + 90,
        )
        self.assertEqual(reply, b"ok")
        record = json.loads((self.receipts / (self.fingerprint("sensor") + ".agent.json")).read_text())
        self.assertEqual(record["address"], "127.0.0.1")
        self.assertEqual(record["disk"], {"docker_free": 5})
        self.assertGreater(record["clock_offset"], 80)

    # One connection per poll and pauses (0.7.17, protocol 2 over TLS ALPN), with 0.7.16 on either side.
    def republish(self, size, version, chunk_bytes=None):
        """Package and approve a new release of ``size`` random bytes for the test sensor (catalog default
        chunk size unless given); it replaces the approval made in setUp."""
        self.payload = os.urandom(size)
        self.archive = self.root / f"hedgehog_{version}_images.tar.xz"
        self.archive.write_bytes(self.payload)
        size_args = ["--chunk-bytes", str(chunk_bytes)] if chunk_bytes else []
        self.release = self.command(
            "package", "--archive", self.archive, "--product", "hedgehog", "--architecture", self.architecture,
            "--expected-sha256", hashlib.sha256(self.payload).hexdigest(), "--key", self.root / "sign.key",
            "--version", version, *size_args,
        ).strip()  # fmt: skip
        self.command("approve", "--manifest", self.release, "--sensor", "lab-1", "--certificate",
                     self.root / "sensor.pem", "--expires", "2099-01-01T00:00:00+00:00")  # fmt: skip
        return json.loads(bytes.fromhex(json.loads((self.catalog / "releases" / self.release / "envelope.json")
                                                   .read_text())["manifest_hex"]))  # fmt: skip

    def events(self, name, log="client.log"):
        lines = (self.root / log).read_text().splitlines() if (self.root / log).exists() else []
        return [e for e in map(json.loads, lines) if e["event"] == name]

    def download_through(self, relay, **client):
        """Stage the release through ``relay``; the staged archive must be the payload."""
        process = self.start_client(address=relay.address, **client)
        ack = self.root / "state" / self.release / "receipt-ack"
        self.wait(lambda: ack.is_file() and self.receipt().is_file(), timeout=60)
        connections = relay.connections
        self.stop(process)
        relay.close()
        staged = self.root / "state" / self.release / self.archive.name
        self.assertEqual(hashlib.sha256(staged.read_bytes()).hexdigest(), hashlib.sha256(self.payload).hexdigest())
        return connections

    def request_v2(self, *bodies, alpn=("malcolm-updater/2",)):
        """Requests on one connection that offers ``alpn``; the replies as (kind, body), and the chosen
        protocol. Protocol 1 replies have kind None."""
        context = ssl.create_default_context(cafile=str(self.root / "ca.pem"))
        context.load_cert_chain(self.root / "sensor.pem", self.root / "sensor.key")
        if alpn:
            context.set_alpn_protocols(list(alpn))
        replies = []
        with socket.create_connection(self.address, timeout=5) as sock:
            with context.wrap_socket(sock, server_hostname="host") as tls, tls.makefile("rb") as reader:
                chosen = tls.selected_alpn_protocol()
                for body in bodies:
                    raw = json.dumps(body).encode()
                    tls.sendall(struct.pack(">I", len(raw)) + raw)
                    header = reader.read(4)
                    if not header:
                        replies.append(None)  # the sender closed: protocol 1 answers one request
                        break
                    data = reader.read(struct.unpack(">I", header)[0])
                    replies.append((data[0], data[1:]) if chosen else (None, data))
        return chosen, replies

    def test_chunks_share_one_connection(self):
        relay = Relay(self.address)
        self.assertEqual(self.download_through(relay), 1)  # poll, 5 chunks and the staging report
        self.assertEqual(self.served(), list(range(5)))
        self.assertEqual(self.events("client_retry") + self.events("reconnect"), [])

    def test_sender_reads_requests_until_the_client_closes(self):
        chunk = dict(operation="chunk", manifest=self.release, index=0)
        chosen, replies = self.request_v2({"operation": "poll"}, chunk, dict(chunk, index=1))
        self.assertEqual(chosen, "malcolm-updater/2")
        self.assertEqual([kind for kind, _ in replies], [0, 0, 0])
        self.assertEqual(replies[1][1] + replies[2][1], self.payload[: 2 * 65536])
        self.wait(lambda: self.served() == [0, 1])

    def test_python_agent_and_old_clients_keep_one_request_per_connection(self):
        # The Python agent offers no ALPN; another name is not protocol 2 either. Both get bare replies.
        for alpn in ((), ("http/1.1",)):
            chosen, replies = self.request_v2({"operation": "poll"}, {"operation": "poll"}, alpn=alpn)
            self.assertIsNone(chosen)
            self.assertEqual(replies[0][0], None)
            self.assertIn(b"manifest_hex", replies[0][1])
            self.assertEqual(replies[1:], [None])

    def test_dropped_connection_mid_4_mib_chunk_resumes_silently(self):
        manifest = self.republish(10 * 1024 * 1024, "26.11.0")  # catalog default: 4 MiB chunks
        self.assertEqual(manifest["chunk_bytes"], 4194304)
        relay = Relay(self.address, cut_after=6 * 1024 * 1024)  # in the second chunk
        self.assertEqual(self.download_through(relay), 2)
        self.assertEqual(len(self.events("reconnect")), 1)
        self.assertEqual(self.events("client_retry"), [])
        self.assertEqual(self.served()[0], 0)
        self.assertEqual(self.served()[-2:], [1, 2])

    def test_256_kib_release_from_before_0717(self):
        manifest = self.republish(700_000, "26.11.0", chunk_bytes=262144)
        self.assertEqual(len(manifest["chunks"]), 3)
        self.assertEqual(self.download_through(Relay(self.address)), 1)
        self.assertEqual(self.served(), [0, 1, 2])

    def test_closed_window_is_a_pause_not_an_error(self):
        # The window opens at the next minute (within 15-75 s): one pause logged, no errors, no growing
        # backoff, and the download starts once retry_after has passed.
        now = time.gmtime()
        if now.tm_sec > 45:
            time.sleep(61 - now.tm_sec)
            now = time.gmtime()
        if now.tm_hour == 23 and now.tm_min == 59:
            self.skipTest("the next minute is tomorrow")
        opens = (now.tm_hour * 60 + now.tm_min + 1) * 60
        self.limit(start=f"{opens // 3600:02d}:{opens // 60 % 60:02d}")
        chunk = dict(operation="chunk", manifest=self.release, index=0)
        _, [(kind, body)] = self.request_v2(chunk)
        pause = json.loads(body)
        self.assertEqual((kind, pause["reason"]), (1, "window"))
        self.assertLessEqual(abs(pause["retry_after"] - (opens - (time.time() % 86400))), 2)
        client = self.start_client()
        self.wait(lambda: self.receipt().is_file(), timeout=pause["retry_after"] + 10)
        self.stop(client)
        paused = self.events("transfer_paused")
        self.assertEqual([e["data"]["reason"] for e in paused], ["window"])
        self.assertEqual(self.events("client_retry"), [])
        self.assertEqual(self.served(), list(range(5)))

    def test_pause_reasons_for_protocol_2_and_empty_reply_for_protocol_1(self):
        self.limit(mb_day=1)
        chunk = dict(operation="chunk", manifest=self.release, index=0)
        # 1 MB a day (the sender stops short of it, see transfer_policy.STOP_AT): 14 chunks, then the limit.
        _, replies = self.request_v2(*[dict(chunk, index=i % 5) for i in range(15)])
        self.assertEqual([kind for kind, _ in replies], [0] * 14 + [1])
        self.assertEqual(json.loads(replies[-1][1]), {"reason": "limit", "retry_after": 900})
        self.assertEqual(self.request_v2(chunk, alpn=())[1], [(None, b"")])
        # A slot held by another connection of the same sensor: busy, ask again soon.
        settings = self.catalog / "settings.json"
        settings.write_text(settings.read_text().replace('"max_transfers": 32', '"max_transfers": 1'))
        self.limit()
        context = ssl.create_default_context(cafile=str(self.root / "ca.pem"))
        context.load_cert_chain(self.root / "sensor.pem", self.root / "sensor.key")
        context.set_alpn_protocols(["malcolm-updater/2"])
        with context.wrap_socket(socket.create_connection(self.address), server_hostname="host") as holder:
            raw = json.dumps(chunk).encode()
            holder.sendall(struct.pack(">I", len(raw)) + raw)
            holder.recv(1)  # the first chunk has started: this connection now holds the slot
            _, [(kind, body)] = self.request_v2(chunk)
        self.assertEqual((kind, json.loads(body)), (1, {"reason": "busy", "retry_after": 5}))

    def test_approval_expiring_mid_chunk_ends_the_connection(self):
        # At 64 kbit/s a 64 KiB chunk takes 8 s; the approval ends after about 3. The sender stops sending
        # and closes at once, so the client is not left waiting for bytes that never come.
        import datetime as dt

        self.limit(rate=64)
        expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=3)).isoformat(timespec="seconds")
        self.command("approve", "--manifest", self.release, "--sensor", "lab-1", "--certificate",
                     self.root / "sensor.pem", "--expires", expires)  # fmt: skip
        started = time.monotonic()
        _, [(kind, body)] = self.request_v2(dict(operation="chunk", manifest=self.release, index=0))
        self.assertEqual(kind, 0)
        self.assertLess(len(body), 65536)
        self.assertLess(time.monotonic() - started, 8)

    def test_slow_window_rate_sends_within_the_read_timeout(self):
        # 2 kbit/s: an 8 KiB block took 33 s, beyond the client's 20 s read timeout. Now about every 2 s.
        self.limit(rate=2)
        probes = self.events("request_failed", "host.log")  # setUp's plain TCP check that the sender listens
        client = self.start_client()
        time.sleep(26)
        failed = self.events("request_failed", "host.log")
        self.stop(client)
        self.assertEqual(self.events("client_retry") + self.events("reconnect"), [])
        self.assertEqual(failed, probes)

    @needs_0716
    def test_0717_client_with_0716_sender(self):
        self.stop(self.host)
        self.host = self.start_host(OLD_SCRIPTS)
        relay = Relay(self.address)
        self.assertEqual(self.download_through(relay), 7)  # protocol 1: one connection per request
        self.assertEqual(self.events("client_retry") + self.events("reconnect"), [])
        self.assertEqual(self.served(), list(range(5)))

    @needs_0716
    def test_0716_client_with_0717_sender(self):
        self.assertEqual(self.download_through(Relay(self.address), binary=OLD_BINARY), 7)
        self.assertEqual(self.events("client_retry"), [])
        self.assertEqual(self.served(), list(range(5)))

    @needs_0716
    def test_0716_client_with_0716_sender(self):
        self.stop(self.host)
        self.host = self.start_host(OLD_SCRIPTS)
        self.assertEqual(self.download_through(Relay(self.address), binary=OLD_BINARY), 7)
        self.assertEqual(self.served(), list(range(5)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
