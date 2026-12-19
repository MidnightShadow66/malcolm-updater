"""Administrator bridge, run by webserver.py as the Malcolm installation user.

Long jobs run in a tmux session so they survive page reloads and browser disconnects. Results and
the decision log persist in the updater's web state directory.
"""

import fcntl
import json
import re
import os
import secrets
from pathlib import Path
import subprocess
import sys
import time
import tempfile
import web_questions as questions

import overview
from fleet import ROOT
from application import detect_profile
from privileges import installation_user

STATE = Path("/run/malcolm-updater-proxy/jobs")
SESSION = "update"
VALID = {"5", "6", "7", "8", "9", "10", "11", "12", "13"}
# Jobs that take a release (and timeout and source) from options.json.
RELEASE_JOBS = ("5", "6", "8", "9", "10", "11", "12", "13")
RESULTS = Path("/var/lib/malcolm-updater/web/results")


def tmux(*args, check=True):
    return subprocess.run(
        ["/usr/bin/tmux", "-f", "/dev/null", "-S", str(STATE / "tmux"), *args],
        text=True,
        capture_output=True,
        check=check,
    )


def pane():
    return tmux("capture-pane", "-p", "-J", "-S", "-120", "-t", SESSION, check=False).stdout.rstrip()


def release_ready(tag):
    """Whether Malcolm's release ``tag`` is prepared and READY TO INSTALL (release_status.py)."""
    command = [sys.executable, '-B', str(Path(__file__).with_name('release_status.py')), 'ready', tag]
    return subprocess.run(command).returncode == 0


def fingerprints(names):
    """Sensor names → certificate fingerprints; unknown names are refused."""
    certs = {p.stem: p for p in (overview.menu.HOST / "sensors").glob("*.pem")}
    if not isinstance(names, list) or any(n not in certs for n in names):
        raise ValueError("Unknown Hedgehog in selection")
    return [overview.menu.fingerprint(certs[n]) for n in names]


def record(kind, user="updater-admin", **detail):
    """Append a decision to the persistent audit (decisions.jsonl). Steps the updater takes by itself on
    an earlier decision are recorded with ``user="automatic"`` and that decision's id."""
    with (RESULTS / "decisions.jsonl").open("a") as out:
        out.write(json.dumps(dict(kind=kind, user=user, time_unix=time.time(), **detail)) + "\n")
        out.flush()
        os.fsync(out.fileno())


def audit_detail(command, item, result):
    """What the audit keeps of a management action: names and decisions, never codes or secrets."""
    keep = {
        "release-grant": ("sensors", "manifest", "hours"),
        "release-grant-install": ("sensors", "manifest", "hours"),
        "release-install": ("sensors", "manifest"),
        "sensor-revoke": ("sensors",),
        "sensor-remove": ("sensor",),
        "sensor-address": ("sensor", "address"),
        "sensor-enroll": ("allow_from",),
        "pending-approve": ("id", "allow_from"),
        "pending-reject": ("id",),
        "profile-save": ("name",),
        "profile-delete": ("name",),
        "policy-assign": ("sensors",),
        "group-create": ("name",),
        "group-rename": ("old", "new"),
        "group-delete": ("name",),
        "group-assign": ("sensors", "add", "remove"),
        "settings-save": (),
    }.get(command, ())
    detail = {k: item[k] for k in keep if k in item}
    if isinstance(result, dict):
        for key in ("sensor", "done", "skipped"):
            if key in result:
                detail[key] = result[key]
    return detail


def management_log(limit=300):
    """Newest operator decisions first, as lines for the Activity page."""
    try:
        lines = (RESULTS / "decisions.jsonl").read_text().splitlines()[-limit:]
    except FileNotFoundError:
        return []
    out = []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(entry.pop("time_unix", 0)))
        what = entry.pop("action", None) or entry.pop("kind", "")
        entry.pop("kind", None)
        user = entry.pop("user", "")
        out.append(f"{stamp}  {user}  {what}  " + json.dumps(entry, separators=(", ", ": "))[1:-1])
    return out


class Stopped(Exception):
    """Prepare & install stopped; the message says in which phase and why."""


def prepare_and_install(options, ready=release_ready):
    """Job 13, *Prepare & install*: prepare Malcolm's release and install it only when the
    preparation ends READY TO INSTALL, the gate *Install Malcolm Release* uses. Malcolm has no install
    window, so the installation starts at once. The installation's own configuration audit still stops it
    on FAILED. The decision log shows each automatic step and where the combined action stopped.
    """
    decision, release = options["decision"], options["release"]
    phase = "preparation"
    try:
        overview.menu.application_action("prepare-host", options["source"], release, approved=True)
        if not ready(release):
            raise ValueError("the release is not READY TO INSTALL after preparation")
        phase = "installation"
        record("automatic", user="automatic", action="install-malcolm", release=release, decision=decision)
        overview.menu.application_action("host", options["source"], release, approved=True)
    except (subprocess.CalledProcessError, ValueError, OSError) as exc:
        # Expected stops: a failed step (exit code, as the audit's FAILED) or a refused precondition.
        reason = f"exit {exc.returncode}" if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        record("automatic", user="automatic", action="prepare-install-stopped", release=release, decision=decision,
               phase=phase, reason=reason)  # fmt: skip
        raise Stopped(f"Prepare & install stopped during the {phase}: {reason}") from exc
    except BaseException as exc:
        # Anything else is not a normal stop: logged with where it happened, then reported as an error.
        record("automatic", user="automatic", action="prepare-install-stopped", release=release, decision=decision,
               phase=phase, reason=type(exc).__name__)  # fmt: skip
        raise


def clock():
    """Malcolm's own time for the page header: zone name, abbreviation and UTC offset from the host."""
    time.tzset()
    zone = "UTC"
    localtime = os.path.realpath("/etc/localtime")
    if "/zoneinfo/" in localtime:
        zone = localtime.split("/zoneinfo/", 1)[1]
    now = time.time()
    return dict(
        epoch=now,
        zone=zone,
        abbrev=time.strftime("%Z", time.localtime(now)),
        offset=time.strftime("%z", time.localtime(now)),
    )


def run_action(job):
    """The work of job ``job``, run inside the tmux session; options.json holds its options."""
    options = json.loads((STATE / "options.json").read_text()) if job in RELEASE_JOBS else None
    if job in ("9", "10", "11", "12"):
        cmd = [
            sys.executable,
            '-B',
            str(Path(__file__).with_name('runtime_validation.py')),
            '--release',
            options['release'],
            '--timeout',
            str(options['timeout']),
        ]
        cmd.extend(['--mode', {'11': 'configuration', '12': 'runtime'}.get(job, 'all')])
        if job == '10':
            cmd.append('--retry-start')
        subprocess.run(cmd, check=True)
    elif job in ("5", "6", "8", "13"):
        os.environ["MALCOLM_UPDATER_STARTUP_TIMEOUT"] = str(options.get("timeout", 900))
        if job == "13":
            prepare_and_install(options)
        else:
            overview.menu.application_action(
                {"5": "host", "6": "prepare-sensors", "8": "prepare-host"}[job],
                options["source"],
                options["release"],
                approved=True,
            )
    elif job == "7":
        overview.menu.application_action("install-sensors", approved=True)
    else:
        overview.ACTIONS[job][1]()
    if job in ('5', '9', '10', '13'):
        from proxy_install import managed_mounts, refresh_group, self_test, probe_from_nginx

        if managed_mounts((ROOT / 'docker-compose.yml').read_text()):
            if job in ('5', '10', '13'):
                refresh_group(ROOT)
            self_test()
            probe_from_nginx(ROOT)


def run_job(job):
    """Run job ``job`` in the tmux session. Every outcome ends as a status in last.json, never as an error."""
    os.environ['MALCOLM_UPDATER_WEB'] = '1'
    qdir = Path((STATE / 'question-dir').read_text())
    os.environ['MALCOLM_UPDATER_QUESTION_DIR'] = str(qdir)
    try:
        run_action(job)
        status = "Action completed"
    except subprocess.CalledProcessError as exc:
        status = f"Action stopped (exit {exc.returncode}). See the cause in the job output."
        print(status, flush=True)
    except Stopped as exc:
        status = str(exc)  # Prepare & install: where the combined action stopped
        print(status, flush=True)
    except (Exception, KeyboardInterrupt) as exc:
        status = f"Action failed: {exc}"
        print(status, flush=True)
    (RESULTS / "last.json.tmp").write_text(json.dumps(dict(result=status, output=pane(), running=False)))
    (RESULTS / "last.json.tmp").replace(RESULTS / "last.json")
    # The question directory only ever holds flat files; never follow links out of it.
    for path in qdir.iterdir():
        if path.is_file() or path.is_symlink():
            path.unlink(missing_ok=True)
    try:
        qdir.rmdir()
    except OSError:
        pass


def write_job_options(job):
    """Validate the options for starting ``job`` (stdin) and write options.json; return them."""
    from release import version

    options = json.loads(sys.stdin.read(4097))
    tag = options["release"].strip().removeprefix("v") or "latest"
    if tag != "latest":
        version(tag)
    if job == "5":
        if tag == "latest":
            raise ValueError("Select a prepared release")
        if not release_ready(tag):
            raise ValueError('Release not fully prepared or modified; prepare it again')
    if job == "13" and tag == "latest":
        raise ValueError("Select a release")
    if job in ('9', '10', '11', '12') and tag == 'latest':
        raise ValueError('Select the installed release')
    timeout = options.get('timeout', 900)
    if type(timeout) is not int or not 30 <= timeout <= 7200:
        raise ValueError('Startup timeout must be 30–7200 seconds')
    src = options.get("source", "") if job not in ('9', '10', '11', '12') else ''
    if src and (not Path(src).is_absolute() or not Path(src).is_dir()):
        raise ValueError("Offline directory missing")
    options = dict(release=tag, source=src, timeout=timeout)
    if job == "13":
        options["decision"] = secrets.token_hex(16)
    (STATE / "options.json").write_text(json.dumps(options))
    return options


def start_job(job):
    """Start job ``job`` in a new tmux session; the caller holds the lock and no job is running."""
    options = write_job_options(job) if job in RELEASE_JOBS else {}
    tag = options.get("release")
    if job in ('5', '10', '13'):
        from permissions import repair_updater_env

        repair_updater_env(ROOT)
    qdir = Path(tempfile.mkdtemp(prefix='question-', dir=STATE))
    (STATE / 'question-dir').write_text(str(qdir))
    # Old decision IDs are only retained until a new job starts; the audit remains.
    for path in RESULTS.glob('answered-*'):
        path.unlink()
    from application import write_state

    write_state(RESULTS / "last.json", dict(result="Action started", running=True, output=""))
    if job == "13":  # logged with the job start, after the checks and preparations that can refuse it
        record("management", action="prepare-install", release=tag, decision=options["decision"])
    record('job-start', job=job, release=tag)
    tmux(
        "new-session",
        "-d",
        "-s",
        SESSION,
        "-x",
        "115",
        "-y",
        "32",
        "/usr/bin/python3",
        "-u",
        str(Path(__file__).resolve()),
        "run",
        job,
    )


def answer_question():
    """Forward the administrator's answer (stdin) to the running job's open question, exactly once."""
    item = json.loads(sys.stdin.read(4097))
    qdir = Path((STATE / "question-dir").read_text())
    question = questions.pending(qdir)
    if not question or item.get('id') != question['id']:
        raise ValueError('Question is no longer active')
    marker = RESULTS / ('answered-' + question['id'])
    if marker.exists():
        raise ValueError('Decision already submitted')
    questions.validate(question, item.get('action'), item.get('value'))  # refuses an invalid answer
    # Claim before forwarding; a crash fails closed rather than submitting twice.
    with marker.open('x') as out:
        out.write(item['action'])
    record(question['kind'], id=question['id'], action=item['action'])
    owner = qdir.stat()
    questions.write_json(
        qdir / ('answer-' + question['id'] + '.json'),
        dict(id=question['id'], action=item['action'], value=item.get('value')),
        (owner.st_uid, owner.st_gid),
    )


def require_idle(active):
    if active:
        raise ValueError("Another management action is running")


# Commands of one word, each handled as handler(command, active) under the lock.


def compression_settings(command, active):
    import compression

    cfg = compression.settings()
    print(json.dumps(dict(settings=cfg, effective=compression.effective(cfg))))


def compression_save(command, active):
    require_idle(active)
    import compression

    cfg = compression.save_settings(json.loads(sys.stdin.read(4097)))
    record('compression-settings', settings=cfg)
    print(json.dumps(dict(settings=cfg, effective=compression.effective(cfg))))


def storage(command, active):
    from storage_web import inventory

    print(json.dumps(inventory()))


def release_delete(command, active):
    require_idle(active)
    from storage_web import delete

    print(json.dumps(delete(json.loads(sys.stdin.read(4097)))))


def sensor_decision(command, active):
    """Release and sensor decisions (release_web.action); they do not touch the running Malcolm job."""
    from release_web import action

    item = {} if command == "targets" else json.loads(sys.stdin.read(65537))
    # One id for a combined approval and the automatic installations that follow from it.
    decision = secrets.token_hex(16) if command == "release-grant-install" else None
    result = action(command, item, decision)
    if command not in ("targets", "sensor-preview"):
        extra = dict(decision=decision) if decision else {}
        record("management", action=command, **audit_detail(command, item, result), **extra)
    print(json.dumps(result))


def automatic_installations():
    """Internal, once a minute from webserver.py; not reachable over HTTP (not in READ or WRITE).

    Decision log lines are single appends, so they need no lock of their own."""
    from auto_install import step

    errors = step(overview.menu, lambda event: record("automatic", user="automatic", **event))
    if errors:
        raise ValueError("; ".join(errors))


def sensor_list(command, active):
    from sensors_web import sensors

    print(json.dumps(sensors()))


def enrollment(command, active):
    import onboard
    from settings_web import window

    print(json.dumps(dict(pending=onboard.pending(), window=window())))


def settings(command, active):
    from settings_web import overview as settings_overview

    print(json.dumps(settings_overview()))


def settings_change(command, active):
    """Settings, enrollment window and transfer profiles; a change of who may connect updates the firewall."""
    import access
    import settings_web as sw

    item = json.loads(sys.stdin.read(65537) or "{}")
    result = {
        "settings-save": lambda: sw.save(item),
        "window-open": lambda: sw.set_window(True),
        "window-close": lambda: sw.set_window(False),
        "profile-save": lambda: sw.save_profile(item["name"], item["policy"]),
        "profile-delete": lambda: sw.delete_profile(item["name"]),
        "policy-assign": lambda: sw.assign(fingerprints(item["sensors"]), item["policy"]),
    }[command]()
    if command in ("settings-save", "window-open", "window-close"):
        access.reconcile()
    record("management", action=command, **audit_detail(command, item, result))
    print(json.dumps(result))


def group_change(command, active):
    """List the groups, or change them first."""
    import groups

    item = {} if command == "groups" else json.loads(sys.stdin.read(65537) or "{}")
    if command == "group-create":
        groups.create(item["name"])
    elif command == "group-rename":
        groups.rename(item["old"], item["new"])
    elif command == "group-delete":
        groups.delete(item["name"])
    elif command == "group-assign":
        groups.assign(fingerprints(item["sensors"]), item.get("add", []), item.get("remove", []))
    if command != "groups":
        record("management", action=command, **audit_detail(command, item, None))
    print(json.dumps(dict(groups=sorted(groups.load(), key=str.lower))))


def decision_log(command, active):
    print(json.dumps(management_log()))


def trust_profile(command, active):
    from settings_web import trust_profile as profile

    print(json.dumps(profile()))


def transfer_profiles(command, active):
    from settings_web import profiles

    print(json.dumps(profiles()))


def status(command, active):
    """The page's polling view: releases, Hedgehogs, the running job's output, progress and open question."""
    from settings_web import tcp_lp_warning

    previous = json.loads((RESULTS / "last.json").read_text()) if (RESULTS / "last.json").exists() else {}
    output = pane() if active else previous.get("output", "")
    question = (
        questions.pending((STATE / "question-dir").read_text())
        if active and (STATE / "question-dir").exists()
        else None
    )
    if question and (RESULTS / ('answered-' + question['id'])).exists():
        question = None
    if not active and previous.get("running"):
        previous["result"] = "Action interrupted; inspect Malcolm and the upgrade files."
    pattern = r"^(Downloading image archive|Importing archive|Importing local archive|Verifying cache|Verifying SHA-256|Application file [A-Za-z0-9_.-]+): ([0-9.]+)% \(([0-9.]+) / ([0-9.]+) MB\)$"
    matches = re.findall(pattern, output or "", re.M) if active else []
    try:
        releases = json.loads(
            subprocess.check_output(
                [
                    sys.executable,
                    '-B',
                    str(Path(__file__).with_name('release_status.py')),
                    'list',
                    'active' if active else 'idle',
                ],
                text=True,
            )
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"release states unavailable: {exc}", file=sys.stderr, flush=True)
        releases = []
    print(
        json.dumps(
            dict(
                release_states=releases,
                rows=overview.rows(),
                active=active,
                output=output,
                transfer=matches[-1] if matches else None,
                result=previous.get("result"),
                question=question,
                clock=clock(),
                tcp_lp=tcp_lp_warning(),
            )
        )
    )


SENSOR_DECISIONS = (
    "targets",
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
)
SETTINGS_CHANGES = ("settings-save", "window-open", "window-close", "profile-save", "profile-delete", "policy-assign")
GROUP_COMMANDS = ("groups", "group-create", "group-rename", "group-delete", "group-assign")
COMMANDS = {
    "compression-settings": compression_settings,
    "compression-save": compression_save,
    "storage": storage,
    "release-delete": release_delete,
    **dict.fromkeys(SENSOR_DECISIONS, sensor_decision),
    "sensors": sensor_list,
    "enrollment": enrollment,
    "settings": settings,
    **dict.fromkeys(SETTINGS_CHANGES, settings_change),
    **dict.fromkeys(GROUP_COMMANDS, group_change),
    "management-log": decision_log,
    "trust-profile": trust_profile,
    "profiles": transfer_profiles,
    "status": status,
}


def main(args):
    if os.geteuid() != installation_user(ROOT).pw_uid or detect_profile(ROOT) != "malcolm":
        raise ValueError("Run as the Malcolm installation user on a Malcolm host")
    os.umask(0o077)
    STATE.mkdir(mode=0o700, exist_ok=True)
    RESULTS.mkdir(mode=0o700, exist_ok=True)
    # Refuse a state directory another user prepared or can read.
    if RESULTS.is_symlink() or RESULTS.stat().st_uid != os.geteuid() or RESULTS.stat().st_mode & 0o077:
        raise ValueError("Invalid persistent state directory")
    if len(args) == 2 and args[0] == "run" and args[1] in VALID:
        run_job(args[1])
        return
    if args == ["auto-install"]:
        # Outside the bridge lock: signing may fetch a ZIP from GitHub, and the UI must not wait for it.
        # auto_install takes the manifest and Hedgehog locks itself; its own lock keeps passes apart.
        with (STATE / "auto-install.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            automatic_installations()
        return
    if args == ["releases"]:  # read-only and possibly slow (network): without the job lock
        from release import available

        source = json.loads(sys.stdin.read(4097))["source"]
        print(json.dumps(available(Path(source) if source else None)))
        return
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        active = tmux("has-session", "-t", SESSION, check=False).returncode == 0
        if len(args) == 1 and args[0] in COMMANDS:
            COMMANDS[args[0]](args[0], active)
        elif len(args) == 2 and args[0] == "start" and args[1] in VALID and not active:
            start_job(args[1])
        elif args == ["decision"] and active:
            answer_question()
        else:
            raise ValueError("Invalid action or session state changed")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        sys.exit(str(e))
