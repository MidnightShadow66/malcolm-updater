"""Conservative semantic three-way merge. Never expose configuration values in errors."""

import copy
import io
import re
from collections.abc import Mapping
from ruamel.yaml import YAML

MISSING = object()


class Conflict(ValueError):
    def __init__(self, path, b=MISSING, l=MISSING, t=MISSING):
        self.path = '.'.join(map(str, path)) or '<root>'

        # Only known non-secret scalar configuration values may be printed.
        def display(value):
            if value is MISSING:
                return '<absent>'
            if path and path[-1] in {
                'restart',
                'stop_grace_period',
                'start_period',
                'interval',
                'timeout',
                'retries',
                'scale',
                'replicas',
            }:
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return str(value)
                if isinstance(value, str) and re.fullmatch(
                    r'(?:no|always|unless-stopped|on-failure(?::[0-9]+)?|[0-9]+(?:ms|s|m|h))', value
                ):
                    return value
            return '<redacted>'

        super().__init__(
            'Conflicting configuration at '
            + self.path
            + '; baseline='
            + display(b)
            + '; local='
            + display(l)
            + '; target='
            + display(t)
        )


def equal(a, b):
    if a is MISSING or b is MISSING:
        return a is b
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, int) and isinstance(b, int):
        return a == b
    if isinstance(a, float) and isinstance(b, float):
        return a == b
    return type(a) is type(b) and a == b


def list_identity(kind, value):
    if kind == 'volumes':
        if isinstance(value, Mapping):
            target = value.get('target')
        elif isinstance(value, str):
            parts = value.split(':')
            target = parts[1] if len(parts) in (2, 3) else parts[0] if len(parts) == 1 else None
        else:
            return None
        return target if isinstance(target, str) and target.startswith('/') and '$' not in target else None
    if kind == 'ports':
        if isinstance(value, Mapping):
            target = value.get('target')
            proto = value.get('protocol', 'tcp')
        elif isinstance(value, (str, int)) and not isinstance(value, bool):
            text = str(value)
            port, sep, proto = text.partition('/')
            proto = proto if sep else 'tcp'
            target = port.rsplit(':', 1)[-1]
        else:
            return None
        target = str(target)
        return (
            target + '/' + proto
            if re.fullmatch(r'[0-9]{1,5}', target) and 1 <= int(target) <= 65535 and proto in ('tcp', 'udp', 'sctp')
            else None
        )
    if kind in ('environment', 'labels') and isinstance(value, str):
        key = value.split('=', 1)[0]
        return key if re.fullmatch(r'[A-Za-z0-9_.-]+', key) else None
    return None


def list_map(kind, values):
    result = {}
    for value in values:
        key = list_identity(kind, value)
        if key is None or key in result:
            return None
        result[key] = value
    return result


def merge(b, l, t, path=()):
    if equal(l, b):
        return t
    if equal(t, b) or equal(l, t):
        return l
    if all(isinstance(x, Mapping) for x in (l, t)) and (b is MISSING or isinstance(b, Mapping)):
        b = {} if b is MISSING else b
        out = copy.deepcopy(t)
        for k in dict.fromkeys([*t, *l, *b]):
            v = merge(b.get(k, MISSING), l.get(k, MISSING), t.get(k, MISSING), (*path, k))
            if v is MISSING:
                out.pop(k, None)
            else:
                out[k] = copy.deepcopy(v)
        return out
    if (
        path
        and path[-1] in ('ports', 'volumes', 'environment', 'labels')
        and all(isinstance(x, list) for x in (b, l, t))
    ):
        # Merge independently addressed entries only when every identity is unambiguous.
        maps = [list_map(path[-1], x) for x in (b, l, t)]
        if all(x is not None for x in maps):
            bm, lm, tm = maps
            result = []
            for k in dict.fromkeys([*tm, *lm, *bm]):
                v = merge(bm.get(k, MISSING), lm.get(k, MISSING), tm.get(k, MISSING), (*path, k))
                if v is not MISSING:
                    result.append(copy.deepcopy(v))
            return result
    # Ambiguous lists and simultaneous different edits are blocked.
    raise Conflict(path, b, l, t)


def parser():
    y = YAML(typ='rt')
    y.allow_duplicate_keys = False
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=2, offset=0)
    y.width = 4096
    return y


def load(text):
    data = parser().load(text)
    if not isinstance(data, Mapping):
        raise ValueError('Compose document must be a mapping')
    return data


def combine(prior, local, target):
    result = merge(load(prior), load(local), load(target))
    stream = io.StringIO()
    parser().dump(result, stream)
    candidate = stream.getvalue()
    if not equal(load(candidate), result):
        raise ValueError('Compose round-trip verification failed')
    return candidate
