"""Non-destructive, persistent runtime validation for an upgraded Compose installation."""

import argparse
import fcntl
import json
import re
import subprocess
import time
from pathlib import Path

from application import compose as compose_command

IMAGE = re.compile(r'(?:ghcr\.io/)?(?:idaholab|cisagov)/malcolm/[^:]+:([0-9]+\.[0-9]+\.[0-9]+)')


def command(args, root, timeout=30):
    return subprocess.check_output(args, cwd=root, text=True, timeout=timeout, stderr=subprocess.DEVNULL)


def compose(root, profile, *args):
    return command([*compose_command(profile), *args], root)


def expected_services(config, profile, target):
    expected = {}
    for name, spec in config['services'].items():
        if spec.get('profiles') and profile not in spec['profiles']:
            continue
        replicas = spec.get('scale', spec.get('deploy', {}).get('replicas', 1))
        if type(replicas) is not int or replicas < 0:
            raise ValueError('Unsupported replica count: ' + name)
        if not replicas:
            continue
        ref = spec.get('image', '')
        match = IMAGE.fullmatch(ref)
        if '/malcolm/' in ref and (not match or match[1] != target):
            raise ValueError('Compose image does not match target: ' + name)
        if not ref:
            raise ValueError('Compose image missing: ' + name)
        expected[name] = (ref, replicas)
    if not expected or not any(IMAGE.fullmatch(x[0]) for x in expected.values()):
        raise ValueError('No expected Malcolm services found')
    return expected


def inspect_state(root, profile):
    ids = compose(root, profile, 'ps', '--all', '--quiet').split()
    return json.loads(command(['docker', 'inspect', *ids], root)) if ids else []


def health_budget(container):
    hc = container.get('Config', {}).get('Healthcheck') or {}
    if not hc or hc.get('Test') == ['NONE']:
        return 0
    return (
        hc.get('StartPeriod', 0)
        + max(1, hc.get('Retries', 3) or 3)
        * ((hc.get('Interval') or 30_000_000_000) + (hc.get('Timeout') or 30_000_000_000))
    ) / 1e9


def environment_expectations(config, services):
    """Use Compose's resolved environment without exposing values in reports."""
    result = {}
    for service in services:
        values = config['services'][service].get('environment') or {}
        if not isinstance(values, dict):
            raise ValueError('Compose environment is not resolved for service: ' + service)
        expected = {}
        for key, value in values.items():
            if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*', key):
                raise ValueError('Invalid Compose environment key for service: ' + service)
            if value is not None and not isinstance(value, str) and type(value) is not int:
                raise ValueError('Ambiguous Compose environment type: ' + service + ':' + key)
            expected[key] = str(value) if type(value) is int else value
        result[service] = expected
    return result


def environment_differences(expected, actual):
    """Return variable names only; tolerate image defaults absent from Compose."""
    if actual is None:
        actual = []
    if not isinstance(actual, list):
        return ['INVALID ENVIRONMENT INVENTORY']
    values, failures = {}, set()
    for assignment in actual:
        if not isinstance(assignment, str) or '=' not in assignment:
            failures.add('INVALID ENVIRONMENT ASSIGNMENT')
            continue
        key, value = assignment.split('=', 1)
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*', key):
            failures.add('INVALID ENVIRONMENT KEY')
        elif key in values:
            failures.add(key)
        else:
            values[key] = value
    for key, value in expected.items():
        if (value is None and key in values) or (value is not None and (key not in values or values[key] != value)):
            failures.add(key)
    return sorted(failures)


def assess(expected, containers, image_ids, environments=None):
    rows = []
    for name, (ref, replicas) in sorted(expected.items()):
        matches = [
            c
            for c in containers
            if c.get('Config', {}).get('Labels', {}).get('com.docker.compose.service') == name
            and not str(c.get('Config', {}).get('Labels', {}).get('com.docker.compose.oneoff', '')).lower() == 'true'
        ]
        if len(matches) != replicas:
            rows.append(
                dict(service=name, status='MISSING OR EXTRA REPLICAS', ok=False, expected=replicas, actual=len(matches))
            )
            continue
        for c in matches:
            st = c.get('State', {})
            h = st.get('Health', {}).get('Status')
            valid = c.get('Config', {}).get('Image') == ref and c.get('Image') == image_ids.get(ref)
            running = st.get('Running') and not st.get('Restarting') and not st.get('Paused')
            # Missing runtime health status is not a pass if an image/Compose healthcheck exists.
            has_check = bool(health_budget(c))
            environment = (
                environment_differences(environments[name], c.get('Config', {}).get('Env'))
                if environments is not None
                else []
            )
            ok = bool(valid and not environment and running and (h == 'healthy' or (h is None and not has_check)))
            status = (
                'WRONG IMAGE'
                if not valid
                else (
                    'NOT RUNNING'
                    if not running
                    else h.upper() if h else 'HEALTH UNKNOWN' if has_check else 'RUNNING (NO HEALTHCHECK)'
                )
            )
            if valid and running and environment:
                status = 'ENVIRONMENT MISMATCH'
            rows.append(
                dict(
                    service=name,
                    container=c.get('Name', '').lstrip('/'),
                    image=ref,
                    status=status,
                    ok=ok,
                    healthcheck=has_check,
                    environment_variables=environment,
                )
            )
    return rows


def logstash_probe(root, profile):
    base = [*compose_command(profile), 'exec', '-T', 'logstash', 'curl', '-fsS', '--max-time', '10']
    pipelines = json.loads(command(base + ['http://127.0.0.1:9600/_node/pipelines'], root))
    stats = json.loads(command(base + ['http://127.0.0.1:9600/_node/stats/events'], root))
    events = stats.get('events', {})
    names = sorted(pipelines.get('pipelines', {}))
    ok = pipelines.get('status') == 'green' and bool(names) and {'malcolm-input', 'malcolm-output'}.issubset(names)
    return dict(
        ok=ok,
        status=pipelines.get('status'),
        pipelines=names,
        events={k: events.get(k) for k in ('in', 'filtered', 'out')},
        event_processing='OBSERVED' if (events.get('out') or 0) > 0 else 'NOT OBSERVED',
    )


def opensearch_probe(root, profile):
    # Use Malcolm's own internal account and TLS configuration, never expose credentials.
    script = 'test -n "$OPENSEARCH_URL" && curl -fsS --max-time 10 --config "$OPENSEARCH_CREDS_CONFIG_FILE" "${OPENSEARCH_URL%/}/_cluster/health"'
    result = json.loads(command([*compose_command(profile), 'exec', '-T', 'logstash', 'sh', '-c', script], root))
    status = result.get('status')
    report = dict(
        ok=status in ('green', 'yellow') and not result.get('timed_out', False),
        status=status,
        active_primary_shards=result.get('active_primary_shards'),
        unassigned_shards=result.get('unassigned_shards'),
    )
    # Read-only index counts, not a synthetic write. Existing documents do not prove new ingestion.
    for key in ('MALCOLM_NETWORK_INDEX_PATTERN', 'MALCOLM_OTHER_INDEX_PATTERN'):
        count_script = (
            'pattern="${'
            + key
            + '}"; test -n "$pattern" && curl -fsS --globoff --max-time 10 --config "$OPENSEARCH_CREDS_CONFIG_FILE" "${OPENSEARCH_URL%/}/$pattern/_count?ignore_unavailable=true&allow_no_indices=true"'
        )
        try:
            count = json.loads(
                command(
                    [*compose_command(profile), 'exec', '-T', 'logstash', 'sh', '-c', count_script],
                    root,
                )
            )
            report[key] = dict(
                count=count['count'], failed_shards=count.get('_shards', {}).get('failed'), status='QUERY SUCCEEDED'
            )
        except (ValueError, KeyError, OSError, subprocess.SubprocessError):
            report[key] = dict(status='NOT VERIFIED')
    report['index_verification'] = 'Read-only document counts; new ingestion is not proven'
    return report


def netbox_probe(root, profile):
    # Query the configured API from the API service; use its existing environment,
    # do not print the token or endpoint. Disabled is a valid configuration.
    script = 'import json, os, urllib.request\nmode=os.environ.get("NETBOX_MODE", "disabled")\nif mode=="disabled": print(json.dumps({"ok":True,"status":"DISABLED"})); raise SystemExit(0)\nurl=(os.environ.get("NETBOX_URL") or "http://netbox:8080/netbox").rstrip("/")+"/api/status/"\nreq=urllib.request.Request(url)\ntoken=os.environ.get("NETBOX_TOKEN") if mode=="remote" else os.environ.get("SUPERUSER_API_TOKEN")\nif token: req.add_header("Authorization","Token "+token)\nwith urllib.request.urlopen(req,timeout=10) as response:\n    print(json.dumps({"ok":response.status==200,"status":"HTTP "+str(response.status)}))'
    return json.loads(command([*compose_command(profile), 'exec', '-T', 'api', 'python3', '-c', script], root))


def checkpoint(directory, phase, *, filename='installation-report.json', **fields):
    from application import write_state

    if filename not in ('installation-report.json', 'runtime-verification.json', 'recovery-verification.json'):
        raise ValueError('Invalid verification report name')
    path = Path(directory) / filename
    if path.is_symlink():
        raise ValueError('Verification report must not be a symlink')
    old = json.loads(path.read_text()) if path.exists() else {}
    value = {**old, **fields, 'phase': phase, 'updated_unix': time.time()}
    write_state(path, value)
    return value


def verify(root, profile, target, directory, timeout=900, *, report_name='installation-report.json'):
    if not 30 <= timeout <= 7200:
        raise ValueError('Startup timeout must be 30–7200 seconds')
    cfg = json.loads(compose(root, profile, 'config', '--format', 'json'))
    expected = expected_services(cfg, profile, target)
    environments = environment_expectations(cfg, expected)
    image_ids = {
        ref: command(['docker', 'image', 'inspect', '--format', '{{.Id}}', ref], root).strip()
        for ref in {v[0] for v in expected.values()}
    }
    start = time.monotonic()
    total = sum(v[1] for v in expected.values())
    while True:
        containers = inspect_state(root, profile)
        rows = assess(expected, containers, image_ids, environments)
        healthy = sum(r['ok'] for r in rows)
        probes = {}
        if healthy == total and all(r['ok'] for r in rows):
            for name, fn in [('logstash', logstash_probe), ('opensearch', opensearch_probe), ('netbox', netbox_probe)]:
                if profile != 'malcolm' or name not in expected:
                    continue
                try:
                    probes[name] = fn(root, profile)
                except (ValueError, OSError, subprocess.SubprocessError):
                    probes[name] = dict(ok=False, status='PROBE FAILED')
        success = (
            healthy == total
            and all(r['ok'] for r in rows)
            and all(v['ok'] for name, v in probes.items() if name != 'netbox')
        )
        elapsed = time.monotonic() - start
        pending_names = {r['service'] for r in rows if not r['ok']}
        budget = max(
            [
                timeout,
                *[
                    health_budget(c)
                    for c in containers
                    if c.get('Config', {}).get('Labels', {}).get('com.docker.compose.service') in pending_names
                ],
            ]
        )
        phase = 'RUNTIME VERIFIED' if success else 'VERIFYING SERVICES'
        checkpoint(
            directory,
            phase,
            filename=report_name,
            profile=profile,
            target=target,
            services=rows,
            healthy=healthy,
            total=total,
            probes=probes,
            elapsed_seconds=round(elapsed),
            timeout_seconds=budget,
        )
        print(f'{phase} ({healthy}/{total})', flush=True)
        if any(row['status'] == 'ENVIRONMENT MISMATCH' for row in rows):
            checkpoint(directory, 'RUNTIME ENVIRONMENT MISMATCH', filename=report_name)
            raise RuntimeError(
                'Running container environment differs from reviewed Compose; inspect the variable names in the runtime report. Containers were not restarted.'
            )
        if success:
            return
        if elapsed >= budget:
            checkpoint(directory, 'STARTUP TIMEOUT', filename=report_name)
            raise RuntimeError('Runtime verification timed out; inspect installation-report.json')
        time.sleep(5)


def start(root):
    # --quiet suppresses the indefinite log follower. No terminal prompts.
    subprocess.run(
        [str(root / 'scripts/start'), '--quiet'], cwd=root, stdin=subprocess.DEVNULL, check=True, timeout=900
    )


def configuration_context(directory, profile, target, *, root=None):
    """Use a bound schema 2 checkpoint; legacy recovery is explicitly limited."""
    from audit_review import AUDIT_DIRECTORY, read_text, safe_child
    from config_migration import load_plan, read_bytes, MAX_CONFIG

    def paths(record):
        if not isinstance(record, dict) or record.get('target') != target or record.get('profile') != profile:
            raise ValueError('Installation checkpoint does not match the selected release and profile')
        audit = safe_child(directory, record.get('audit', ''), is_directory=True)
        backup = safe_child(directory, record.get('backup', ''))
        if not AUDIT_DIRECTORY.fullmatch(audit.name) or not re.fullmatch(
            r'pre-upgrade-config-[A-Za-z0-9._-]+\.tar\.gz', backup.name
        ):
            raise ValueError('Invalid configuration checkpoint paths')
        return audit, backup

    def loaded(record, audit, backup, *, recovery=False):
        state = load_plan(audit, backup=backup)
        if state.get('target_version') != target or state.get('profile') != profile:
            raise ValueError('Configuration plan release or profile does not match its checkpoint')
        if record.get('plan_id') != state.get('plan_id'):
            raise ValueError('Configuration plan identity does not match its checkpoint')
        scope = 'configuration-only-recovery' if recovery else 'upgrade'
        if state.get('verification_scope') != scope:
            raise ValueError('Configuration plan scope does not match its checkpoint')
        if recovery and (
            record.get('schema') != 2 or (root is not None and record.get('root') != str(Path(root).resolve()))
        ):
            raise ValueError('Recovery checkpoint does not match this installation')
        return record, audit, backup, state

    report = directory / 'installation-report.json'
    legacy = None
    if report.exists() or report.is_symlink():
        old = json.loads(read_text(report))
        audit, backup = paths(old)
        header = json.loads(read_bytes(audit / 'migration-expectations.json', MAX_CONFIG))
        if isinstance(header, dict) and header.get('schema') == 1:
            legacy = old, audit, backup
        else:
            # Never hide corruption in a current plan behind an older recovery.
            return loaded(old, audit, backup)
    recovery = directory / 'configuration-recovery.json'
    if recovery.exists() or recovery.is_symlink():
        record = json.loads(read_text(recovery))
        audit, backup = paths(record)
        return loaded(record, audit, backup, recovery=True)
    if legacy is not None:
        old, audit, backup = legacy
        load_plan(audit, backup=backup)  # Emit the explicit legacy re-plan error.
    raise ValueError('No verified installation or configuration recovery checkpoint is available')


def verify_configuration(root, audit, backup, report_name):
    # The wrapper verifies version 2 bindings as well as every expected value.
    # It never invokes Malcolm status/start or restores a value.
    from application import verify_config_values

    verify_config_values(root, backup, audit, audit / report_name)


def run_verification(root, profile, target, directory, *, mode='all', retry_start=False, timeout=900):
    from permissions import preflight
    import release_status as rs

    if mode not in ('configuration', 'runtime', 'all') or (retry_start and mode != 'all'):
        raise ValueError('Retry Start requires full installation verification')
    if mode == 'runtime':
        # Runtime-only evidence is deliberately separate from installation
        # acceptance. Healthy containers cannot approve a configuration change.
        verify(root, profile, target, directory, timeout, report_name='runtime-verification.json')
        checkpoint(directory, 'RUNTIME VERIFIED', filename='runtime-verification.json', acceptance='NOT ASSESSED')
        print('Runtime verified. Configuration and installation acceptance were not changed.', flush=True)
        return

    old, audit, backup, state = configuration_context(directory, profile, target, root=root)
    if mode == 'configuration':
        verify_configuration(root, audit, backup, 'env-verification-manual.txt')
        print('Configuration verified. Runtime and installation acceptance were not changed.', flush=True)
        return

    if state.get('verification_scope') == 'configuration-only-recovery':
        if retry_start:
            raise ValueError('Historical configuration recovery does not authorize Retry Start')
        try:
            verify_configuration(root, audit, backup, 'env-verification-before-recovery.txt')
            verify(root, profile, target, directory, timeout, report_name='recovery-verification.json')
            verify_configuration(root, audit, backup, 'env-verification-after-recovery.txt')
        except BaseException:
            checkpoint(
                directory,
                'RECOVERY VERIFICATION FAILED',
                filename='recovery-verification.json',
                acceptance='HISTORICAL MIGRATION NOT ASSESSED',
                plan_id=state['plan_id'],
            )
            raise
        checkpoint(
            directory,
            'CONFIGURATION AND RUNTIME VERIFIED',
            filename='recovery-verification.json',
            acceptance='HISTORICAL MIGRATION NOT ASSESSED',
            plan_id=state['plan_id'],
        )
        print(
            'Configuration and runtime verified. Historical migration and updater continuity were not reassessed; original installation acceptance is unchanged.',
            flush=True,
        )
        return

    if old.get('migration_verified') is not True:
        raise ValueError('Full verification requires an explicit verified migration checkpoint')
    if retry_start and old.get('phase') not in (
        'CONFIGURATION MIGRATED',
        'STARTING SERVICES',
        'START FAILED',
        'VERIFYING SERVICES',
        'STARTUP TIMEOUT',
    ):
        raise ValueError('Retry requires a verified start checkpoint; use Verify Installation or local recovery')
    rs.update(directory, 'INSTALLING', error='', verified=False)
    try:
        verify_configuration(root, audit, backup, 'env-verification-before-recovery.txt')
        expected_services(json.loads(compose(root, profile, 'config', '--format', 'json')), profile, target)
        if retry_start:
            preflight(root)
            checkpoint(directory, 'STARTING SERVICES')
            try:
                start(root)
            except BaseException:
                checkpoint(directory, 'START FAILED')
                raise
        verify(root, profile, target, directory, timeout)
        verify_configuration(root, audit, backup, 'env-verification-after-recovery.txt')
        if 'updater_before' in old:
            from lifecycle import verify as verify_updater

            before = old['updater_before']
            verify_updater(root, profile, tuple(before) if before is not None else None)
        else:
            raise ValueError('Independent updater lifecycle snapshot is missing; complete local recovery verification')
    except BaseException:
        report = directory / 'installation-report.json'
        phase = json.loads(report.read_text()).get('phase') if report.exists() else 'FAILED'
        rs.update(directory, phase if phase in ('START FAILED', 'STARTUP TIMEOUT') else 'FAILED', verified=False)
        raise
    checkpoint(directory, 'INSTALLED', recovered=True)
    rs.update(directory, 'INSTALLED', error='', verified=True)


def main(argv=None):
    from application import detect_profile
    from audit_review import release_directory
    from release import version

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/home/malcolm/Malcolm'))
    parser.add_argument('--release', required=True)
    parser.add_argument('--mode', choices=('configuration', 'runtime', 'all'), default='all')
    parser.add_argument('--retry-start', action='store_true')
    parser.add_argument('--timeout', type=int, default=900)
    args = parser.parse_args(argv)
    if args.retry_start and args.mode != 'all':
        parser.error('--retry-start requires --mode all')
    root = args.root.resolve()
    target = version(args.release)
    profile = detect_profile(root)
    directory = release_directory(target, profile)
    with (root.parent / ('.' + root.name + '-upgrade.lock')).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run_verification(
            root, profile, target, directory, mode=args.mode, retry_start=args.retry_start, timeout=args.timeout
        )


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc))
