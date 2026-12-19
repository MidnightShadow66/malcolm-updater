"""One-shot, file-backed web decisions; never feed arbitrary text to a terminal."""

import json
import os
import re
import stat
import tempfile
import time
import uuid
from pathlib import Path

ABORT = '__UPDATER_ABORT__'


def web_mode():
    return os.environ.get('MALCOLM_UPDATER_WEB') == '1'


def validate(question, action, value=None):
    if action == 'abort':
        return ABORT
    if action != 'continue':
        raise ValueError('Invalid decision')
    kind = question['kind']
    if kind == 'confirm':
        return 'yes'
    if kind == 'selection':
        if (
            not isinstance(value, list)
            or not value
            or any(type(x) is not int or not 1 <= x <= len(question['choices']) for x in value)
            or len(value) != len(set(value))
        ):
            raise ValueError('Select at least one valid target')
        return ','.join(map(str, sorted(value)))
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 1024
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError('Invalid input')
    value = value.strip()
    if kind == 'endpoint' and not re.fullmatch(r'[A-Za-z0-9.:-]+', value):
        raise ValueError('Invalid SSH endpoint')
    if kind == 'key_path' and not value.startswith('/'):
        raise ValueError('Use an absolute private-key path')
    if kind not in ('endpoint', 'key_path'):
        raise ValueError('Unsupported decision type')
    return value


def read_json(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536:
            raise ValueError('Invalid decision file')
        return json.loads(f.read(65537))


def write_json(path, data, owner=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            if owner:
                os.fchown(f.fileno(), *owner)
            f.write(json.dumps(data).encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def pending(directory):
    if not directory:
        return None
    try:
        obj = read_json(Path(directory) / 'question.json')
        if (
            not re.fullmatch('[a-f0-9]{32}', obj['id'])
            or obj['kind'] not in ('confirm', 'selection', 'endpoint', 'key_path')
            or not all(isinstance(obj[k], str) for k in ('title', 'message', 'default'))
            or not isinstance(obj['choices'], list)
        ):
            return None
        if (Path(directory) / ('answer-' + obj['id'] + '.json')).exists():
            return None
        return obj
    except (ValueError, KeyError, TypeError, OSError):
        return None


def ask(kind, title, message, choices=None, default=''):
    directory = Path(os.environ['MALCOLM_UPDATER_QUESTION_DIR'])
    question = dict(
        id=uuid.uuid4().hex, kind=kind, title=title, message=message, choices=choices or [], default=default
    )
    path = directory / 'question.json'
    answer = directory / ('answer-' + question['id'] + '.json')
    write_json(path, question, (directory.stat().st_uid, directory.stat().st_gid) if os.geteuid() == 0 else None)
    print('Operator decision required: ' + title, flush=True)
    try:
        while True:
            try:
                response = read_json(answer)
            except FileNotFoundError:
                time.sleep(0.5)
                continue
            if response.get('id') != question['id']:
                raise ValueError('Decision ID mismatch')
            value = validate(question, response.get('action'), response.get('value'))
            if value == ABORT:
                raise RuntimeError('Operator aborted the pending decision')
            return value
    finally:
        path.unlink(missing_ok=True)
        answer.unlink(missing_ok=True)
