"""Install or upgrade the updater on Malcolm or Hedgehog. Run as root (via su) for each installation or upgrade;
on a Hedgehog the agent re-runs it as the installation user to finish enrollment.

After this, every updater process runs as the installation user (the owner of the Malcolm directory),
except ``malcolm-updater-priv`` (see privhelper.py). The installer therefore hands ownership of
``/var/lib/malcolm-updater/<role>`` to that user, renders the systemd units for it, writes the helper's
root-owned configuration and optionally configures time (ntpsec block, time zone).
"""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

APP = Path(__file__).resolve().parents[1]
STATE = Path("/var/lib/malcolm-updater")


def run(*args, data=None):
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, check=True).stdout


def ssl(*args, data=None):
    return run("openssl", *args, data=data)


def write(path, data, mode=0o644):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        os.fchmod(f.fileno(), mode)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def key(path, algorithm):
    if not path.exists():
        args = ["-algorithm", algorithm]
        if algorithm == "EC":
            args += ["-pkeyopt", "ec_paramgen_curve:prime256v1"]
        write(path, ssl("genpkey", *args), 0o600)


def name(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,99}", value):
        raise ValueError("Invalid DNS name")
    return value


def issue(csr, identity, purpose, pki):
    with tempfile.NamedTemporaryFile(mode="w") as ext:
        ext.write(
            f"basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage={purpose}\nsubjectAltName=DNS:{identity}\nauthorityKeyIdentifier=keyid:always\nsubjectKeyIdentifier=hash\n"
        )
        ext.flush()
        return ssl(
            "x509",
            "-req",
            "-CA",
            pki / "ca.pem",
            "-CAkey",
            pki / "ca.key",
            "-set_serial",
            "0x" + os.urandom(16).hex(),
            "-days",
            "365",
            "-extfile",
            ext.name,
            data=csr,
        )


def request(private, identity):
    return ssl("req", "-new", "-key", private, "-subj", "/CN=" + identity)


def enroll(pki, sensor, csr):
    ssl("req", "-verify", "-noout", data=csr)
    public = ssl("req", "-pubkey", "-noout", data=csr)
    cert = STATE / "host/sensors" / (sensor + ".pem")
    if cert.exists():
        if ssl("x509", "-in", cert, "-pubkey", "-noout") != public:
            raise ValueError("Sensor name is already associated with a different key")
    else:
        write(cert, issue(csr, sensor, "clientAuth", pki))
    return cert.read_text()


def chown_tree(top, uid, gid):
    """Give the updater's own state tree to the installation user, without following symlinks."""
    for folder, dirs, files in os.walk(top, followlinks=False):
        for name in [*dirs, *files]:
            os.lchown(os.path.join(folder, name), uid, gid)
    os.lchown(top, uid, gid)


def default_route():
    """Interface and IPv4 address of the default route: where sensors normally reach Malcolm."""
    route = json.loads(run("ip", "-4", "-j", "route", "show", "default") or b"[]")
    if not route:
        raise ValueError("No default route; specify the address sensors use with --address")
    iface = route[0]["dev"]
    addresses = json.loads(run("ip", "-4", "-j", "addr", "show", "dev", iface))
    return iface, addresses[0]["addr_info"][0]["local"]


def interface_of(address):
    """The interface holding ``address`` on this host."""
    for item in json.loads(run("ip", "-4", "-j", "addr", "show")):
        if any(info.get("local") == address for info in item.get("addr_info", [])):
            return item["ifname"]
    raise ValueError(f"Address {address} is not configured on this host")


def install_units(role, user, address):
    """Helper configuration (root-owned) and units; the agent/web units run as ``user``."""
    import ipaddress

    if role == "host":
        ipaddress.IPv4Address(address)
        iface = interface_of(address)
    else:
        iface, address = "", ""
    Path("/etc/malcolm-updater").mkdir(mode=0o755, exist_ok=True)
    config = dict(role="malcolm" if role == "host" else "hedgehog", user=user.pw_name, iface=iface, address=address)
    write(Path("/etc/malcolm-updater/priv.json"), json.dumps(config).encode(), 0o644)
    units = Path("/etc/systemd/system")
    for unit in ("malcolm-updater-priv.service", "malcolm-updater-host.service", "malcolm-updater-host.path"):
        write(units / unit, (APP / "systemd" / unit).read_bytes())
    if role == "client":
        import grp

        template = (APP / "systemd/malcolm-updater-sensor.service.in").read_text()
        unit = template.replace("@USER@", user.pw_name).replace("@GROUP@", grp.getgrgid(user.pw_gid).gr_name)
        write(units / "malcolm-updater-sensor.service", unit.encode())
        write(units / "malcolm-updater-sensor.timer", (APP / "systemd/malcolm-updater-sensor.timer").read_bytes())
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", "malcolm-updater-host.path"], check=True)
    subprocess.run(["systemctl", "enable", "--now", "malcolm-updater-priv.service"], check=True)
    subprocess.run(["systemctl", "restart", "malcolm-updater-priv.service"], check=True)
    return config


def stop_legacy_units(component):
    for unit, action in (
        (f"malcolm-updater-{component}.timer", ("disable", "--now")),
        (f"malcolm-updater-{component}.service", ("stop",)),
    ):
        result = subprocess.run(
            ["systemctl", "show", "--property=LoadState", "--value", unit],
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        )
        if result.stdout.strip() != "not-found":
            subprocess.run(["systemctl", *action, unit], check=False)


def start_updater(compose, env, *, host):
    command = compose + ["up", "-d", "--pull", "never"]
    if host:
        subprocess.run(command, env=env, check=True)
        return
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    if result.returncode:
        sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
        result.check_returncode()


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path)
    parser.add_argument("--address", help="Reachable IPv4 address or DNS name of Malcolm")
    parser.add_argument("--installed-version")
    parser.add_argument("--issue", type=Path, help="CSR from the trusted sensor")
    parser.add_argument("--sensor")
    parser.add_argument("--accept", type=Path, help="Response from the trusted Malcolm host")
    parser.add_argument("--ntp", help="Comma-separated NTP servers for the managed ntpsec block")
    parser.add_argument("--ntp-replace", action="store_true", help="Disable other server/pool lines in ntp.conf")
    parser.add_argument("--timezone", help="IANA time zone for this host, e.g. Europe/Amsterdam")
    return parser.parse_args()


def malcolm_root(args):
    """The Malcolm directory: --root, else the one existing default for either profile."""
    roots = (
        [args.root]
        if args.root
        else [
            p
            for p in map(Path, ("/home/malcolm/Malcolm", "/home/sensor/Malcolm"))
            if (p / "config/process.env").is_file()
        ]
    )
    if len(roots) != 1:
        raise ValueError("Specify the existing Malcolm directory with --root")
    return roots[0].resolve()


def host_keys(base, tls, pki, private, identity):
    """Malcolm's catalogue folders, CA, server certificate and release signing key; returns the public
    signing key (hex). Existing keys and certificates are kept."""
    from cache_permissions import main as repair_cache

    repair_cache()
    # 0.7.14 kept a link type per Hedgehog; from 0.7.15 the profile carries it.
    for obsolete in ("links.json", "links.lock"):
        (STATE / "host" / obsolete).unlink(missing_ok=True)
    for path in (
        "catalog/releases",
        "catalog/approvals",
        "catalog/installation-decisions",
        "catalog/enrollment",
        "catalog/agents",
        "catalog/install-assets",
        "receipts",
        "sensors",
    ):
        (base / path).mkdir(parents=True, exist_ok=True)
    (base / "receipts/locks").mkdir(mode=0o755, exist_ok=True)
    stop_legacy_units("feeds")
    key(pki / "ca.key", "EC")
    if not (pki / "ca.pem").exists():
        write(
            pki / "ca.pem",
            ssl(
                "req",
                "-new",
                "-x509",
                "-key",
                pki / "ca.key",
                "-subj",
                "/CN=Malcolm Updater CA",
                "-days",
                "3650",
                "-addext",
                "basicConstraints=critical,CA:TRUE,pathlen:0",
                "-addext",
                "keyUsage=critical,keyCertSign,cRLSign",
                "-addext",
                "subjectKeyIdentifier=hash",
            ),
        )
    write(tls / "ca.pem", (pki / "ca.pem").read_bytes())
    if not (tls / "server.pem").exists():
        write(tls / "server.pem", issue(request(private, identity), identity, "serverAuth", pki))
    key(pki / "release.key", "ED25519")
    return ssl("pkey", "-in", pki / "release.key", "-pubout", "-outform", "DER")[-32:].hex()


def issue_response(args, base, tls, pki, identity, public):
    """On Malcolm: certify a Hedgehog's request and write the response it accepts."""
    sensor = name(args.sensor or args.issue.stem)
    address = name(args.address or identity)
    result = dict(
        sensor=sensor,
        address=address,
        server=identity,
        signing=public,
        ca=(tls / "ca.pem").read_text(),
        cert=enroll(pki, sensor, args.issue.read_bytes()),
    )
    output = base / "sensors" / (sensor + ".json")
    write(output, json.dumps(result).encode())
    return output


def accept_response(args, root, tls, private, identity, cfg):
    """On a Hedgehog: check Malcolm's response against this sensor and its key, and store the certificate.
    Returns (signing key, Malcolm's address, server name); sets args.installed_version if it was not given."""
    result = json.loads(args.accept.read_text())
    if result["sensor"] != identity:
        raise ValueError("Response intended for a different sensor")
    public = result["signing"]
    if not re.fullmatch("[0-9a-f]{64}", public):
        raise ValueError("Invalid manifest key")
    address = name(result["address"])
    server = name(result["server"])
    if not args.installed_version:
        from application import Abort, configured_version, detect_current_version

        try:
            args.installed_version = detect_current_version(root)[0]
        except Abort:
            # Joining does not need a running stack; the agent reports the running version later.
            args.installed_version = configured_version(root)
            print("Hedgehog stack not running; using the release in the Compose file:", args.installed_version)
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.installed_version or ""):
        raise ValueError("Specify the current application version with --installed-version")
    cert = result["cert"].encode()
    if ssl("x509", "-pubkey", "-noout", data=cert) != ssl("pkey", "-in", private, "-pubout"):
        raise ValueError("Certificate belongs to a different key")
    with tempfile.NamedTemporaryFile() as ca:
        ca.write(result["ca"].encode())
        ca.flush()
        ssl(
            "verify",
            "-x509_strict",
            "-purpose",
            "sslclient",
            "-verify_hostname",
            identity,
            "-CAfile",
            ca.name,
            data=cert,
        )
    if cfg.exists():
        raise ValueError("Sensor configuration already exists. Run again without --accept.")
    write(tls / "ca.pem", result["ca"].encode())
    write(tls / "sensor.pem", cert)
    return public, address, server


def write_config(cfg, role, public, client=None):
    """updater-<role>.env from the example; ``client`` is (address, server, installed version) on a Hedgehog."""
    content = (
        (APP / "config" / f"updater-{role}.example.env")
        .read_text()
        .replace("REPLACE_WITH_ED25519_RAW_PUBLIC_KEY_HEX", public)
    )
    if client:
        address, server, installed = client
        content = content.replace("192.0.2.10", address).replace("updater.example.test", server)
        content = re.sub(r"^INSTALLED_VERSION=.*$", "INSTALLED_VERSION=" + installed, content, flags=re.M)
    write(cfg, content.encode(), 0o600)


def load_image(cfg, config, base, owner, profile, host):
    """Validate the Compose project and load the updater image, refusing any other image.
    Returns the compose command and its environment."""
    version = (APP / "VERSION").read_text().strip()
    env = dict(
        os.environ,
        UPDATER_CONFIG_DIR=str(config),
        UPDATER_IMAGE=f"malcolm-updater:{version}-local",
        UPDATER_UID=str(owner.pw_uid),
        UPDATER_GID=str(owner.pw_gid),
    )
    compose = ["docker", "compose", "--env-file", str(cfg), "-p", "updater-" + profile]
    compose += ["-f", str(APP / "compose" / (profile + ".yml"))]
    from host_runtime import override

    if host:
        (base / "catalog/policies").mkdir(mode=0o755, exist_ok=True)
    compose.extend(["-f", str(override(APP, base, host))])
    subprocess.run(compose + ["config", "--quiet"], env=env, check=True)
    subprocess.run(["docker", "load", "-i", APP / "updater.tar"], check=True)
    info = json.loads(run("docker", "image", "inspect", env["UPDATER_IMAGE"]))[0]
    expected_layer = (APP / "LAYER-ID").read_text().strip()
    if (
        info.get("RootFS", {}).get("Layers") != [expected_layer]
        or info.get("Architecture") != "amd64"
        or info.get("Os") != "linux"
        or info["Config"].get("User") != "10001:10001"
        or info["Config"].get("Entrypoint") != ["/usr/local/bin/malcolm-updater"]
    ):
        raise ValueError("Loaded updater image differs from the expected image")
    return compose, env


def retire_content_updater(host):
    """Remove what the content updater (before 0.4.17) left: its container, scripts and units.
    Content data and snapshots stay."""
    if not host:
        stop_legacy_units("activate")
        # Remove only the obsolete content container from this updater project.
        ids = (
            run(
                "docker",
                "ps",
                "-aq",
                "--filter",
                "label=com.docker.compose.project=updater-hedgehog",
                "--filter",
                "label=com.docker.compose.service=content",
            )
            .decode()
            .split()
        )
        if ids:
            subprocess.run(["docker", "rm", "-f", *ids], check=True)
    for obsolete_script in (
        'content.py',
        'content_client.py',
        'content_web.py',
        'native_feeds.py',
        'zeek_feeds.py',
        'activate.py',
    ):
        (APP / 'scripts' / obsolete_script).unlink(missing_ok=True)
    for relative in (
        'config/updater-feeds.example.json',
        'activation/clamav.sh',
        'activation/suricata.sh',
        'activation/yara.sh',
        'activation/zeek-stix.sh',
        'source/tests/policy_content.py',
    ):
        (APP / relative).unlink(missing_ok=True)
    for unit in (
        'malcolm-updater-feeds.service',
        'malcolm-updater-feeds.timer',
        'malcolm-updater-activate.service',
        'malcolm-updater-activate.timer',
    ):
        (APP / 'systemd' / unit).unlink(missing_ok=True)
        (Path('/etc/systemd/system') / unit).unlink(missing_ok=True)
    subprocess.run(['systemctl', 'daemon-reload'], check=True)


def check_preconditions(args, root, privileged):
    """The profile in process.env and the installation user, after refusing what this run may not do."""
    profiles = re.findall(r"^MALCOLM_PROFILE=(.*)$", (root / "config/process.env").read_text(), re.M)
    if profiles not in (["malcolm"], ["hedgehog"]):
        raise ValueError("Invalid MALCOLM_PROFILE in process.env")
    host = profiles == ["malcolm"]
    from privileges import installation_user

    owner = installation_user(root)
    if not privileged and (host or os.geteuid() != owner.pw_uid):
        raise ValueError("Run as root, or on a Hedgehog as its installation user")
    if (args.issue and not host) or (args.accept and host):
        raise ValueError("Command applies to the other profile")
    if Path("/opt/malcolm-updater-deb/deployment").exists():
        raise ValueError("Existing 0.2.x installation detected. Use a clean VM for this release.")
    return profiles[0], owner


def set_time(args):
    """Time zone and NTP servers given to the installer (root)."""
    if not (args.timezone or args.ntp):
        return
    import ntp

    if args.timezone:
        ntp.set_timezone(args.timezone)
    if args.ntp:
        ntp.apply([s.strip() for s in args.ntp.split(",") if s.strip()], args.ntp_replace)


def main():
    args = parse_args()
    if os.uname().machine != "x86_64":
        raise ValueError("Requires Linux amd64")
    # Root for the first installation and upgrades. On a Hedgehog the agent re-runs this as the
    # installation user to finish enrollment or refresh the download client; root-only steps
    # (units, ownership, legacy cleanup, time) are then skipped because they were done before.
    privileged = os.geteuid() == 0
    root = malcolm_root(args)
    config = root / "config"
    profile, owner = check_preconditions(args, root, privileged)
    host = profile == "malcolm"
    os.umask(0o022)
    role = "host" if host else "client"
    base = STATE / role
    tls = base / "tls"
    pki = base / "private"
    for path in (base, tls, pki):
        path.mkdir(parents=True, exist_ok=True)
    pki.chmod(0o700)
    lock = (pki / "lock").open("a")  # held until the process ends
    fcntl.flock(lock, fcntl.LOCK_EX)
    identity = name(os.uname().nodename)
    private = tls / (("server" if host else "sensor") + ".key")
    key(private, "EC")
    if privileged:
        os.chown(private, owner.pw_uid, owner.pw_gid)
    private.chmod(0o400)
    cfg = config / f"updater-{role}.env"
    client = None
    if host:
        public = host_keys(base, tls, pki, private, identity)
        if args.issue:
            print(issue_response(args, base, tls, pki, identity, public))
            return
    else:
        (base / "state").mkdir(exist_ok=True)
        if args.accept:
            public, address, server = accept_response(args, root, tls, private, identity, cfg)
            client = (address, server, args.installed_version)
        elif not cfg.exists():
            out = base / (identity + ".csr")
            write(out, request(private, identity))
            if privileged:
                # First step of a new enrollment: the agent finishes it later as the installation user,
                # so hand over the state tree and install its units now.
                chown_tree(base, owner.pw_uid, owner.pw_gid)
                install_units(role, owner, "")
            print("Provide this public request to the Malcolm administrator:", out)
            return
    if not cfg.exists():
        write_config(cfg, role, public, client)
    if not host:
        retire_client_limits(cfg, base / "state")
    from permissions import repair_updater_env

    repair_updater_env(root)
    run("docker", "compose", "version")
    # 0.6.x used a fixed container UID 10001; from 0.7 the whole state tree belongs to the installation user.
    if privileged:
        chown_tree(base, owner.pw_uid, owner.pw_gid)
    compose, env = load_image(cfg, config, base, owner, profile, host)
    if privileged:
        install_units(role, owner, (args.address or helper_address(cfg)) if host else "")
    if privileged and host:
        import tcp_lp

        print("TCP-LP for the sender:", tcp_lp.enable())
    if privileged:
        set_time(args)
    start_updater(compose, env, host=host)
    if privileged:
        retire_content_updater(host)
    subprocess.run(compose + ["ps"], env=env, check=True)


# Limits the download client had of its own until 0.7.16; Malcolm's sender enforces windows, rates and caps.
RETIRED_CLIENT_KEYS = (
    "TRANSFER_BITS_PER_SECOND",
    "BYTES_PER_HOUR",
    "BYTES_PER_DAY",
    "BYTES_PER_MONTH",
    "TRANSFER_WINDOW_UTC",
)


def retire_client_limits(cfg, state):
    """Drop the retired keys (also commented out) from updater-client.env, keeping every other line, and
    the client's byte counter budget.json."""
    old = cfg.read_text()
    pattern = r"^#?\s*(?:" + "|".join(RETIRED_CLIENT_KEYS) + r")=.*\n?"
    new = re.sub(pattern, "", old, flags=re.M)
    if new != old:
        write(cfg, new.encode(), 0o600)  # owner and mode are repaired right after
    (state / "budget.json").unlink(missing_ok=True)


def helper_address(cfg):
    """Malcolm address sensors connect to: UPDATER_BIND_IP if set to a real address, else the default route."""
    values = dict(line.split("=", 1) for line in cfg.read_text().splitlines() if "=" in line and line[0] != "#")
    bind = values.get("UPDATER_BIND_IP", "")
    if bind and bind != "192.0.2.10" and not bind.startswith("0."):
        return bind
    return default_route()[1]


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError, KeyError) as exc:
        raise SystemExit(str(exc))
