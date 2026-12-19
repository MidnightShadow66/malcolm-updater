"""Bounded, version-bound configuration planning and read-only verification.

Malcolm executes its own migrations. This module predicts them, compares that
prediction with reviewed native code in isolation, and rejects unexplained drift.
Private expectations contain values; public reports deliberately never do.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tarfile
import tempfile

SCHEMA = 2
MAX_PASSES = 8
MAX_FILE = 4 * 1024 * 1024
MAX_CONFIG = 32 * 1024 * 1024
RULE_SECTIONS = {
    'renamed_environment_variable_files',
    'copied_environment_variables',
    'removed_environment_variables',
    'relocated_files',
}
KEY = re.compile(r'[A-Za-z_][A-Za-z0-9_.-]*\Z')
ENV_NAME = re.compile(r'[A-Za-z0-9_-]+\Z')


class MigrationError(ValueError):
    """An explanation safe to display without configuration values."""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def digest(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def relative_name(name):
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_./-]+', name):
        raise MigrationError('Unsupported configuration path; review locally.')
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or path.as_posix() != name or name == '.':
        raise MigrationError('Unsafe relative path in configuration evidence.')
    return name


def safe_path(root, name):
    relative_name(name)
    root = Path(root).absolute()
    if root.is_symlink():
        raise MigrationError('Symlink in configuration root.')
    path = root
    for part in PurePosixPath(name).parts:
        path = path / part
        if path.is_symlink():
            raise MigrationError('Symlink in configuration path: ' + name)
    return path


def read_bytes(path, limit=MAX_FILE):
    path = Path(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise MigrationError('Configuration input is not a bounded regular file: ' + path.name)
        data = handle.read(limit + 1)
        if len(data) > limit:
            raise MigrationError('Configuration input exceeds its size limit: ' + path.name)
        return data


def write_private(path, data):
    path = Path(path)
    if path.is_symlink() or path.parent.is_symlink():
        raise MigrationError('Symlink in audit output.')
    descriptor, temporary = tempfile.mkstemp(prefix='.audit-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(data.encode() if isinstance(data, str) else data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def parse_env(text, label='ENV input'):
    """Parse one-line assignments without interpolation or secret-bearing errors."""
    from dotenv import dotenv_values
    from dotenv.parser import parse_stream

    records = {}
    try:
        bindings = list(parse_stream(io.StringIO(text)))
    except Exception:
        raise MigrationError('Cannot parse ENV input: ' + label) from None
    for binding in bindings:
        if binding.error or (
            binding.key is not None
            and (
                not KEY.fullmatch(binding.key)
                or binding.value is None
                or binding.key in records
                or len(binding.original.string.strip().splitlines()) != 1
            )
        ):
            raise MigrationError(
                f'Unsupported or duplicate ENV assignment: {label}, line {binding.original.line}; values withheld.'
            )
        if binding.key is not None:
            if '${' in binding.value or '\x00' in binding.value:
                raise MigrationError('Interpolation or NUL requires local review: ' + label + ':' + binding.key)
            records[binding.key] = binding.value
    parsed = dict(dotenv_values(stream=io.StringIO(text), interpolate=False))
    if parsed != records:
        raise MigrationError('Ambiguous ENV parser result: ' + label)
    return parsed


def env_name(value):
    # This first-item behavior is intentional in the reviewed Malcolm function.
    if isinstance(value, list):
        if not value:
            raise MigrationError('Empty filename list in migration rules.')
        for item in value:
            if not isinstance(item, str) or not ENV_NAME.fullmatch(item):
                raise MigrationError('Invalid ENV filename in migration rules.')
        value = value[0]
    if not isinstance(value, str) or not ENV_NAME.fullmatch(value):
        raise MigrationError('Invalid ENV filename in migration rules.')
    return 'config/' + value.replace('_', '-') + '.env'


def validate_relocation(name, value):
    relative_name(name)
    destinations = value if isinstance(value, list) else [value]
    if not destinations:
        raise MigrationError('Empty relocation destination list.')
    for destination in destinations:
        relative_name(destination)
        if name == destination or name.startswith(destination + '/') or destination.startswith(name + '/'):
            raise MigrationError('Overlapping relocation paths.')


def validate_mapping(rule):
    """A value mapping {SOURCE_KEY: {old value: new value}} as native applies it."""
    source_key, mapping = next(iter(rule.items()))
    if not isinstance(source_key, str) or not KEY.fullmatch(source_key) or not isinstance(mapping, dict):
        raise MigrationError('Invalid value mapping.')
    # YAML 1.2 scalar types are converted exactly as native str().
    # Null, collections and aliases with colliding string forms are ambiguous.
    if any(
        type(k) not in (str, bool, int, float) or type(v) not in (str, bool, int, float) for k, v in mapping.items()
    ):
        raise MigrationError('Unsupported value type in migration mapping.')
    if len({str(k) for k in mapping}) != len(mapping):
        raise MigrationError('Ambiguous value mapping after scalar conversion.')
    if any('${' in str(v) or '\n' in str(v) or '\r' in str(v) for v in mapping.values()):
        raise MigrationError('Unsupported interpolated or multiline mapping.')


def validate_copies(value):
    """{source file: {destination key: source key or value mapping}} for one destination file."""
    if not isinstance(value, dict):
        raise MigrationError('Invalid variable copy section.')
    for source, keys in value.items():
        env_name(source)
        if not isinstance(keys, dict):
            raise MigrationError('Invalid variable copy rule.')
        for key, rule in keys.items():
            if not isinstance(key, str) or not KEY.fullmatch(key):
                raise MigrationError('Invalid destination variable name.')
            if isinstance(rule, str):
                if not KEY.fullmatch(rule):
                    raise MigrationError('Invalid source variable name.')
            elif isinstance(rule, dict) and len(rule) == 1:
                validate_mapping(rule)
            else:
                raise MigrationError('Unknown variable copy rule.')


def validate_actions(actions):
    """Check the release's env-var-actions rules against the schema native supports; return them."""
    if not isinstance(actions, dict) or set(actions) - RULE_SECTIONS:
        raise MigrationError('Unknown migration schema; preparation stopped before application changes.')
    for section, rules in actions.items():
        if not isinstance(rules, dict):
            raise MigrationError('Invalid migration section: ' + section)
        for name, value in rules.items():
            if section == 'relocated_files':
                validate_relocation(name, value)
                continue
            env_name(name)
            if section == 'renamed_environment_variable_files':
                env_name(value)
            elif section == 'removed_environment_variables':
                if not isinstance(value, list) or not all(isinstance(k, str) and KEY.fullmatch(k) for k in value):
                    raise MigrationError('Invalid variable removal rule.')
            else:
                validate_copies(value)
    return actions


def parse_rules(text):
    from ruamel.yaml import YAML

    try:
        actions = YAML(typ='safe', pure=True).load(text)
    except Exception:
        raise MigrationError('Invalid or duplicate migration YAML; values withheld.') from None
    return validate_actions({} if actions is None else actions)


def validate_inventory(inventory):
    if not isinstance(inventory, dict):
        raise MigrationError('Invalid ENV inventory.')
    for name, values in inventory.items():
        relative_name(name)
        if not name.endswith('.env') or not isinstance(values, dict):
            raise MigrationError('Invalid ENV inventory entry.')
        for key, value in values.items():
            if not isinstance(key, str) or not KEY.fullmatch(key) or not isinstance(value, str) or '${' in value:
                raise MigrationError('Unsupported ENV inventory value; values withheld.')


def apply_renames(current, actions, event):
    for destination, source in actions.get('renamed_environment_variable_files', {}).items():
        dest, src = env_name(destination), env_name(source)
        if src in current and dest not in current:
            current[dest] = current.pop(src)
            event('RENAMED FILE', dest, source_file=src)


def apply_copies(current, original, templates, actions, legacy, event):
    for destination, sources in actions.get('copied_environment_variables', {}).items():
        dest = env_name(destination)
        created = dest not in current
        if created and dest in templates:
            current[dest] = copy.deepcopy(templates[dest])
            event('NEW FILE', dest)
        dest_snapshot = dict(current.get(dest, {}))
        for source, keys in sources.items():
            src = env_name(source)
            source_snapshot = dict(current.get(src, {} if legacy else templates.get(src, {})))
            writes = {}
            for key, rule in keys.items():
                source_key, mapping = (rule, None) if isinstance(rule, str) else next(iter(rule.items()))
                if source_key not in source_snapshot:
                    continue
                value = source_snapshot[source_key]
                if mapping is not None:
                    mapped = {str(k): str(v) for k, v in mapping.items()}
                    if value not in mapped:
                        continue
                    value = mapped[value]
                    if legacy and not value:
                        raise MigrationError(
                            f"The target migration skips an empty-value mapping for {src}:{source_key}. Review this release before installing."
                        )
                elif key in dest_snapshot:
                    # A new file's release default must not hide a value the operator set in the source file.
                    if created and src in original and source_key in original[src] and value != dest_snapshot[key]:
                        raise MigrationError(
                            f'Release default shadows an existing source assignment: {src}:{source_key} -> {dest}:{key}. Review before upgrading.'
                        )
                    continue
                writes[key] = value
                if current.get(dest, {}).get(key) != value or key not in current.get(dest, {}):
                    event(
                        'MIGRATED',
                        dest,
                        key,
                        source_file=src,
                        source_key=source_key,
                        reason='Official value mapping' if mapping is not None else 'Official variable copy',
                    )
            if writes:
                current.setdefault(dest, {}).update(writes)


def apply_removals(current, actions, event):
    for name, keys in actions.get('removed_environment_variables', {}).items():
        name = env_name(name)
        removed = set(current.get(name, {})) & set(keys)
        for key in sorted(removed):
            del current[name][key]
            event('RETIRED', name, key, reason='Official removal rule')
        # Native deletes the file only when a removal actually happened.
        if removed and not any(k != 'K8S_SECRET' for k in current[name]):
            del current[name]
            event('RETIRED FILE', name)


def add_defaults(current, templates, event):
    for name, values in sorted(templates.items()):
        if name not in current:
            current[name] = copy.deepcopy(values)
            event('NEW FILE', name)
        else:
            for key, value in values.items():
                if key not in current[name]:
                    current[name][key] = value
                    event('NEW DEFAULT', name, key, reason='Target release example')


def plan_model(original, templates, actions, *, native_semantics="26.10"):
    """Predict native ordered passes; reject cycles and source values shadowed by defaults."""
    validate_inventory(original)
    validate_inventory(templates)
    validate_actions(actions)
    legacy = native_semantics == "26.06-26.09"
    current = copy.deepcopy(original)
    snapshots = []
    events = []
    seen = {canonical(current)}

    def event(action, file, key='', **details):
        item = dict(action=action, file=file, key=key, **details)
        if item not in events:
            events.append(item)

    # Native applies the four steps in this order on every pass, until nothing changes.
    for _ in range(MAX_PASSES):
        before = copy.deepcopy(current)
        apply_renames(current, actions, event)
        apply_copies(current, original, templates, actions, legacy, event)
        apply_removals(current, actions, event)
        add_defaults(current, templates, event)
        snapshots.append(copy.deepcopy(current))
        if current == before:
            break
        serialized = canonical(current)
        if serialized in seen:
            raise MigrationError('Migration cycle detected; installation remains unchanged.')
        seen.add(serialized)
    else:
        raise MigrationError('Migration does not converge within the reviewed pass limit.')
    for name, values in original.items():
        for key, value in values.items():
            if key in current.get(name, {}) and current[name][key] == value:
                event(
                    'PRESERVED' if key in templates.get(name, {}) else 'PRESERVED CUSTOM',
                    name,
                    key,
                    reason='Existing assignment; runtime support of custom keys is not inferred',
                )
    return dict(
        expected=current,
        snapshots=snapshots,
        events=events,
        absent=sorted(set(original) - set(current)),
        passes=len(snapshots),
    )


def backup_env_bytes(backup):
    result = {}
    total = 0
    seen = set()
    if Path(backup).is_symlink():
        raise MigrationError('Configuration backup must not be a symlink.')
    with tarfile.open(backup, 'r:*') as archive:
        for member in archive:
            relative_name(member.name)
            if member.name in seen:
                raise MigrationError('Duplicate path in configuration backup.')
            seen.add(member.name)
            if not member.name.endswith('.env'):
                continue
            if not member.isfile() or member.size > MAX_FILE:
                raise MigrationError('Unsupported ENV member in configuration backup.')
            total += member.size
            if total > MAX_CONFIG:
                raise MigrationError('Configuration backup exceeds its ENV size limit.')
            result[member.name] = archive.extractfile(member).read()
    if not result:
        raise MigrationError('No ENV files in configuration backup.')
    return result


def inventory(root, extra=()):
    root = Path(root)
    config = safe_path(root, 'config')
    names = set(extra)
    if config.is_dir():
        for base, directories, files in os.walk(config, followlinks=False):
            for name in directories:
                safe_path(root, (Path(base) / name).relative_to(root).as_posix())
            for name in files:
                if name.endswith('.env'):
                    names.add((Path(base) / name).relative_to(root).as_posix())
    names.update(p.name for p in root.glob('*.env'))
    result = {}
    total = 0
    for name in sorted(names):
        path = safe_path(root, name)
        if path.exists():
            data = read_bytes(path)
            total += len(data)
            if total > MAX_CONFIG:
                raise MigrationError('ENV inventory exceeds size limit.')
            result[name] = data
    return result


def source_input_fingerprints(root):
    from migration_native import source_bindings

    root = Path(root)
    hashes = dict(source_bindings(root)['files'])
    for path in sorted(safe_path(root, 'config').glob('*.env.example')):
        name = path.relative_to(root).as_posix()
        hashes[name] = hashlib.sha256(read_bytes(safe_path(root, name))).hexdigest()
    rules = safe_path(root, 'config/env-var-actions.yml')
    if rules.exists():
        hashes['config/env-var-actions.yml'] = digest(rules)
    return hashes


def target_inputs(root):
    from migration_native import source_bindings

    root = Path(root)
    # Calling the extractor validates each reviewed native AST before simulation.
    native = source_bindings(root)
    bindings = {}
    for name in native.get('files', native.get('source_files', {})):
        bindings[name] = digest(safe_path(root, name))
    if not bindings:
        # Kept explicit so a changed oracle API cannot silently weaken binding.
        raise MigrationError('Native source binding manifest is incomplete.')
    templates = {}
    config = safe_path(root, 'config')
    for path in sorted(config.glob('*.env.example')):
        name = path.relative_to(root).as_posix()
        data = read_bytes(safe_path(root, name))
        bindings[name] = hashlib.sha256(data).hexdigest()
        templates[name.removesuffix('.example')] = parse_env(data.decode('utf-8'), name)
    if not templates:
        raise MigrationError('Target release has no configuration examples.')
    rules = safe_path(root, 'config/env-var-actions.yml')
    if not rules.is_file():
        raise MigrationError('Target migration rules missing; explicit reviewed rules required.')
    data = read_bytes(rules)
    bindings['config/env-var-actions.yml'] = hashlib.sha256(data).hexdigest()
    return templates, parse_rules(data.decode('utf-8')), bindings, native


def compose_fingerprints(root):
    from compose_merge import load

    hashes = {}
    for path in sorted(Path(root).glob('*compose*.y*ml')):
        try:
            data = load(read_bytes(safe_path(root, path.name)).decode('utf-8'))
            hashes[path.name] = hashlib.sha256(canonical(data)).hexdigest()
        except Exception as exc:  # parser errors may quote values: only the type is logged
            print(f"{path.name}: {type(exc).__name__}", file=sys.stderr, flush=True)
            raise MigrationError('Cannot bind reviewed Compose configuration: ' + path.name) from None
    return hashes


def validate_compose_env_sources(root, expected, profile=''):
    """Every referenced required ENV file must be in the audited inventory."""
    from compose_merge import load

    main = safe_path(root, 'docker-compose.yml')
    if not main.exists():
        return  # Standalone model tests; application preflight requires Compose.
    data = load(read_bytes(main).decode('utf-8'))
    for service, config in data.get('services', {}).items():
        if profile and config.get('profiles') and profile not in config['profiles']:
            continue
        files = config.get('env_file', [])
        files = [files] if isinstance(files, (str, dict)) else files
        if not isinstance(files, list):
            raise MigrationError('Unsupported env_file structure for service: ' + service)
        for entry in files:
            required = True
            if isinstance(entry, dict):
                if set(entry) - {'path', 'required'} or type(entry.get('required', True)) is not bool:
                    raise MigrationError('Unsupported env_file options for service: ' + service)
                name, required = entry.get('path'), entry.get('required', True)
            else:
                name = entry
            if not isinstance(name, str):
                raise MigrationError('Unsupported env_file path for service: ' + service)
            name = name[2:] if name.startswith('./') else name
            relative_name(name)
            if name not in expected and required:
                raise MigrationError('Compose references an unaudited required ENV file: ' + name)


def identity(path):
    if not path.exists():
        return None
    info = path.stat()
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise MigrationError('Relocation target is not a regular file or directory.')
    return [info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)]


def plan_relocations(root, target, actions):
    result = []
    rules = actions.get('relocated_files', {})
    if rules and root is None:
        raise MigrationError('Relocations require a live path inventory before preparation.')
    destinations = [v[0] if isinstance(v, list) else v for v in rules.values()]
    if any(
        src == dst or src.startswith(dst + '/') or dst.startswith(src + '/') for src in rules for dst in destinations
    ):
        raise MigrationError('Chained or overlapping relocation rules require a separate reviewed migration.')
    virtual = {}
    for source, destination in rules.items():
        destination = destination[0] if isinstance(destination, list) else destination
        src, dst = safe_path(root, source), safe_path(root, destination)
        source_id = virtual.get(source, identity(src))
        target_id = virtual.get(destination, identity(dst))
        row = dict(source=source, target=destination, source_identity=source_id, target_identity=target_id)
        if source_id is None:
            row.update(action='NOT REQUIRED', reason='Source does not exist')
        elif target_id is not None or safe_path(target, destination).exists():
            if src.is_dir() and not any(src.iterdir()):
                row.update(
                    action='SKIPPED EMPTY SOURCE', reason='Official destination exists; empty legacy directory retained'
                )
            else:
                raise MigrationError(
                    f'Relocation collision requires review: {source} -> {destination}; data is not moved automatically.'
                )
        else:
            parent = dst.parent
            while not parent.exists():
                parent = parent.parent
            if parent.stat().st_dev != source_id[0]:
                raise MigrationError(
                    f'Cross-filesystem relocation requires a separate data migration: {source} -> {destination}'
                )
            row.update(action='MOVE', reason='Official native move; identity must survive')
            virtual[source], virtual[destination] = None, source_id
        result.append(row)
    return result


def compare_inventory(actual, expected):
    failures = []
    matched = 0
    for name in sorted(set(actual) | set(expected)):
        if name not in actual:
            failures.append('MISSING FILE: ' + name)
            continue
        if name not in expected:
            failures.append('UNPLANNED FILE: ' + name)
            continue
        for key in sorted(set(actual[name]) | set(expected[name])):
            if key not in actual[name]:
                failures.append(f'MISSING: {name}:{key}')
            elif key not in expected[name]:
                failures.append(f'UNPLANNED VARIABLE: {name}:{key}')
            elif actual[name][key] != expected[name][key]:
                failures.append(f'UNEXPECTEDLY MODIFIED: {name}:{key}')
            else:
                matched += 1
    return failures, matched


def public_plan(state):
    summary = {}
    for item in state['events']:
        summary[item['action']] = summary.get(item['action'], 0) + 1
    return dict(
        schema=SCHEMA,
        plan_id=state['plan_id'],
        status='PREPARED',
        source_version=state.get('source_version', ''),
        target_version=state.get('target_version', ''),
        profile=state.get('profile', ''),
        native_validation={'status': 'MATCHED', 'passes': state['passes']},
        summary=summary,
        actions=state['events'],
        relocations=[{k: row[k] for k in ('source', 'target', 'action', 'reason')} for row in state['relocations']],
    )


def save_plan(directory, state):
    directory = Path(directory)
    state.pop('plan_id', None)
    state['plan_id'] = hashlib.sha256(canonical(state)).hexdigest()
    data = canonical(state) + b'\n'
    if len(data) > MAX_CONFIG:
        raise MigrationError('Migration evidence exceeds its bounded plan size; split or review configuration locally.')
    write_private(directory / 'migration-expectations.json', data)
    write_private(directory / 'migration-expectations.sha256', hashlib.sha256(data).hexdigest() + '\n')
    public = public_plan(state)
    write_private(directory / 'migration-plan.json', json.dumps(public, indent=2) + '\n')
    lines = [
        'CONFIGURATION MIGRATION PLAN: PREPARED',
        'Schema: 2',
        'Plan ID: ' + state['plan_id'],
        f'Native simulation: MATCHED ({state["passes"]} passes, including stability check)',
        'Values omitted. Only the native Malcolm migration modifies configuration.',
        '',
    ]
    lines.extend(
        f'{item["action"]}: {item["file"]}'
        + (':' + item['key'] if item.get('key') else '')
        + (
            f' <- {item["source_file"]}' + (':' + item['source_key'] if item.get('source_key') else '')
            if item.get('source_file')
            else ''
        )
        for item in state['events']
    )
    lines.extend(f'{item["action"]}: {item["source"]} -> {item["target"]}' for item in state['relocations'])
    write_private(directory / 'migration-plan.txt', '\n'.join(lines) + '\n')


def load_plan(directory, backup=None):
    directory = Path(directory)
    path = safe_path(directory, 'migration-expectations.json')
    data = read_bytes(path, MAX_CONFIG)
    try:
        state = json.loads(data)
    except (ValueError, UnicodeError):
        raise MigrationError('Invalid migration plan; values withheld.') from None
    if state.get('schema') != SCHEMA:
        raise MigrationError(
            'Legacy or unknown migration plan rejected. Re-plan from the original backup and verified target release; existing reports remain unchanged.'
        )
    supplied_id = state.get('plan_id')
    unhashed = {key: value for key, value in state.items() if key != 'plan_id'}
    if hashlib.sha256(canonical(unhashed)).hexdigest() != supplied_id:
        raise MigrationError('Migration plan integrity check failed.')
    recorded = read_bytes(safe_path(directory, 'migration-expectations.sha256')).decode().strip()
    if recorded != hashlib.sha256(data).hexdigest():
        raise MigrationError('Migration plan checksum differs; audit blocked.')
    archive = Path(backup) if backup is not None else Path(state['backup'])
    if archive.is_symlink() or digest(archive) != state['backup_sha256']:
        raise MigrationError('Original configuration backup differs from the plan.')
    validate_inventory(state['original'])
    validate_inventory(state['expected'])
    if not state.get('native_validation') or not 1 <= state.get('passes', 0) <= MAX_PASSES:
        raise MigrationError('Missing native migration validation.')
    return state


def verify_bindings(root, state):
    for name, expected in state['bindings'].items():
        path = safe_path(root, name)
        if not path.is_file() or digest(path) != expected:
            raise MigrationError('Target release input changed: ' + name)
    names = {p.relative_to(root).as_posix() for p in safe_path(root, 'config').glob('*.env.example')}
    if names != {n for n in state['bindings'] if n.endswith('.env.example')}:
        raise MigrationError('Target configuration template inventory changed.')
    if compose_fingerprints(root) != state['compose_sha256']:
        raise MigrationError('Reviewed Compose configuration changed.')


def verify_relocations(root, rows, before=False):
    failures = []
    for row in rows:
        src, dst = safe_path(root, row['source']), safe_path(root, row['target'])
        if row['action'] == 'MOVE' and not before:
            if identity(src) is not None or identity(dst) != row['source_identity']:
                failures.append(f'RELOCATION NOT VERIFIED: {row["source"]} -> {row["target"]}')
        elif before:
            # A later row may use the previous row's planned destination.
            # Only original identities are checked by prepare/revalidate, not virtual destinations.
            continue
        elif row['source_identity'] is not None and identity(src) != row['source_identity']:
            failures.append('LEGACY PATH CHANGED: ' + row['source'])
        if row['action'] != 'MOVE' and row['target_identity'] is not None and identity(dst) != row['target_identity']:
            failures.append('EXISTING DESTINATION CHANGED: ' + row['target'])
    return failures


def prepare(
    backup, new_root, directory, root=None, *, source_version='', target_version='', profile='', recovery=False
):
    from migration_native import simulate_native

    backup, new_root, directory = Path(backup).absolute(), Path(new_root).absolute(), Path(directory).absolute()
    raw = backup_env_bytes(backup)
    original = {name: parse_env(data.decode('utf-8'), name) for name, data in raw.items()}
    if root is not None and not recovery and inventory(Path(root), raw) != raw:
        raise MigrationError('Live ENV differs from the original backup; prepare again before upgrading.')
    templates, actions, bindings, native = target_inputs(new_root)
    native_raw = {n: v for n, v in raw.items() if re.fullmatch(r'config/[A-Za-z0-9][A-Za-z0-9_.-]*\.env', n)}
    untouched = {n: v for n, v in original.items() if n not in native_raw}
    semantics = native['native_semantics']
    candidates = ('26.10', '26.06-26.09') if semantics == 'isolated' else (semantics,)
    model = None
    for candidate in candidates:
        try:
            predicted = plan_model(original, templates, actions, native_semantics=candidate)
        except MigrationError:
            if semantics != 'isolated':
                raise
            continue
        oracle = simulate_native(new_root, native_raw, passes=predicted['passes'], profile=profile)
        if oracle['bindings'] != native:
            raise MigrationError('Native release files changed during migration validation.')
        if [{**untouched, **snapshot} for snapshot in oracle['snapshots']] == predicted['snapshots']:
            model = predicted
            break
    if model is None:
        raise MigrationError(
            'Native simulation differs from the migration model; installation unchanged. No automatic exception.'
        )
    validate_compose_env_sources(new_root, model['expected'], profile)
    if recovery:
        relocations = [
            dict(
                source=src,
                target=dst[0] if isinstance(dst, list) else dst,
                action='HISTORICAL NOT VERIFIED',
                reason='No original filesystem identity evidence',
                source_identity=None,
                target_identity=None,
            )
            for src, dst in actions.get('relocated_files', {}).items()
        ]
    else:
        relocations = plan_relocations(root, new_root, actions)
    source_inputs = source_input_fingerprints(root) if root is not None and not recovery else {}
    if root is not None and not recovery:
        prior_oracle = simulate_native(root, native_raw, passes=2, profile=profile)
        if any({**untouched, **snapshot} != original for snapshot in prior_oracle['snapshots']):
            raise MigrationError(
                'Current native migration is not stable. Complete and review the current release configuration before preparing an upgrade.'
            )
    compose = compose_fingerprints(new_root)
    if root is not None and not recovery:
        compose = {**compose_fingerprints(root), **compose}
    state = dict(
        schema=SCHEMA,
        engine='0.9.0',
        verification_scope='configuration-only-recovery' if recovery else 'upgrade',
        backup=str(backup),
        backup_sha256=digest(backup),
        original=original,
        original_bytes_sha256={n: hashlib.sha256(v).hexdigest() for n, v in raw.items()},
        bindings=bindings,
        source_inputs=source_inputs,
        compose_sha256=compose,
        native_validation=native,
        relocations=relocations,
        source_version=source_version,
        target_version=target_version,
        profile=profile,
        **model,
    )
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    directory.chmod(0o700)
    save_plan(directory, state)
    print(
        f'Configuration migration preflight: PASS; {model["passes"]} native passes verified. Report: {directory / "migration-plan.txt"}',
        flush=True,
    )
    return state


def revalidate_before_install(root, new_root, directory):
    state = load_plan(directory)
    if state.get('verification_scope') != 'upgrade':
        raise MigrationError('A recovery audit cannot authorize a new installation.')
    # Target staging may omit local auxiliary Compose files that rsync preserves.
    staged = dict(state)
    staged['compose_sha256'] = {
        name: value for name, value in state['compose_sha256'].items() if (Path(new_root) / name).is_file()
    }
    verify_bindings(new_root, staged)
    live_compose = compose_fingerprints(root)
    for name, value in state['compose_sha256'].items():
        if name not in staged['compose_sha256'] and live_compose.get(name) != value:
            raise MigrationError('Local auxiliary Compose configuration changed after preparation: ' + name)
    if source_input_fingerprints(root) != state['source_inputs']:
        raise MigrationError('Source release inputs changed after preparation; prepare again.')
    raw = inventory(root, state['original'])
    hashes = {n: hashlib.sha256(v).hexdigest() for n, v in raw.items()}
    if hashes != state['original_bytes_sha256']:
        raise MigrationError('Configuration changed after preparation. Prepare the release again before installation.')
    _, actions, _, _ = target_inputs(new_root)
    if plan_relocations(root, new_root, actions) != state['relocations']:
        raise MigrationError('Relocation paths changed after preparation; prepare again.')
    return state


def verify(root, directory, report, phase='final'):
    state = load_plan(directory)
    verify_bindings(Path(root), state)
    if phase == 'final':
        expected = state['expected']
    elif isinstance(phase, int) and 1 <= phase <= state['passes']:
        expected = state['snapshots'][phase - 1]
    else:
        raise MigrationError('Invalid migration audit phase.')
    actual = {
        name: parse_env(data.decode('utf-8'), name)
        for name, data in inventory(root, set(state['original']) | set(expected)).items()
    }
    failures, matched = compare_inventory(actual, expected)
    failures.extend(verify_relocations(root, state['relocations']))
    summary = (
        f'CONFIGURATION AUDIT: {"FAILED" if failures else "PASSED"}\n'
        f'Values as expected: {matched}\nRequired files: {len(expected)}\n'
        f'Unexpected differences: {len(failures)}\nPlan ID: {state["plan_id"]}\n'
        + (
            'Scope: ENV and Compose only; historical data relocation and updater lifecycle are not verified.\n'
            if state.get('verification_scope') == 'configuration-only-recovery'
            else ''
        )
    )
    details = [
        f'{item["action"]}: {item["file"]}' + (':' + item['key'] if item.get('key') else '')
        for item in state['events']
        if item['action'] not in ('PRESERVED', 'PRESERVED CUSTOM')
    ]
    write_private(report, summary + '\n' + '\n'.join(details + failures) + '\n')
    print(summary + f'Report without values: {report}', flush=True)
    if failures:
        raise MigrationError(
            'Configuration differs from the verified migration plan. Completion blocked; running containers are not stopped.'
        )
    return state


def preserve_only_as_planned(root, new_root, backup, directory):
    """Compatibility entry point; no blind restoration or allow-and-ignore path."""
    load_plan(directory, backup=backup)
    verify(root, directory, Path(directory) / 'supported-env-restoration.txt')
    print('Configuration preservation verified; no assignments restored or overwritten.', flush=True)
