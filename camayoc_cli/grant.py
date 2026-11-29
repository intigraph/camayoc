"""Unsigned st-grant/v0 consumer. Observation never grants authority or blocks calls."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import time


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def load(path):
    """Return a validated record and one failure reason, without exposing its values."""
    try:
        record = json.loads(Path(path).read_text())
        if not isinstance(record, dict):
            raise ValueError()
        unsigned = {k: v for k, v in record.items() if k != 'digest'}
        if (record.get('schema') != 'st-grant/v0' or record.get('mode') != 'observe'
                or record.get('signed') is not False or record.get('digest') != digest(unsigned)):
            raise ValueError()
        for key in ('item', 'job', 'principal', 'resolved_at', 'expires', 'rule_name'):
            if not isinstance(record.get(key), str) or not record[key]:
                raise ValueError()
        names = {1: 'assignment', 2: 'template', 3: 'parent', 4: 'heuristic', 5: 'default'}
        if type(record.get('rule')) is not int or names.get(record['rule']) != record['rule_name']:
            raise ValueError()
        for key in ('commands', 'removed', 'knowledge'):
            if not isinstance(record.get(key), list):
                raise ValueError()
        seen = set()
        for command in record['commands']:
            if not isinstance(command, dict) or not isinstance(command.get('name'), str) or command['name'] in seen:
                raise ValueError()
            seen.add(command['name'])
            if not isinstance(command.get('bound', {}), dict) or not isinstance(command.get('limits', {}), dict):
                raise ValueError()
            for limit in command.get('limits', {}).values():
                if not isinstance(limit, dict) or not limit or set(limit) - {'min', 'max'}:
                    raise ValueError()
                if not all(Decimal(str(v)).is_finite() for v in limit.values()):
                    raise ValueError()
        for command in record['removed']:
            if (not isinstance(command, dict) or not isinstance(command.get('name'), str)
                    or command.get('reason') not in ('unresolvable-bind', 'ambiguous-bind')
                    or command['name'] in seen):
                raise ValueError()
            seen.add(command['name'])
        expires = datetime.fromisoformat(record['expires'].replace('Z', '+00:00'))
        resolved = datetime.fromisoformat(record['resolved_at'].replace('Z', '+00:00'))
        if expires.utcoffset() is None or resolved.utcoffset() is None:
            raise ValueError()
        if expires <= datetime.now(timezone.utc):
            return record, 'expired'
        return record, None
    except (OSError, ValueError, TypeError, KeyError, InvalidOperation, OverflowError):
        return None, 'grant-invalid'


def bound(command):
    path = os.environ.get('CAMAYOC_GRANT')
    if not path:
        return {}
    record, error = load(path)
    if error:
        return {}
    return next((c.get('bound', {}) for c in record['commands'] if c['name'] == command), {})


def evaluate(command, arguments, path):
    """Return the observation and effective arguments; preserve explicit mismatches."""
    record, reason = load(path)
    values = dict(arguments)
    if not reason:
        entry = next((c for c in record['commands'] if c['name'] == command), None)
        removed = next((c for c in record['removed'] if c['name'] == command), None)
        if entry is None:
            reason = 'removed:' + removed['reason'] if removed else 'not-granted'
        else:
            for key, value in entry.get('bound', {}).items():
                if key not in values or values[key] is None:
                    values[key] = value
                elif values[key] != value and reason is None:
                    reason = 'bound-mismatch:' + key
            for key, limits in entry.get('limits', {}).items():
                if reason:
                    break
                try:
                    value = Decimal(str(values[key]))
                    if not value.is_finite() or any(
                            (value > Decimal(str(v)) if op == 'max' else value < Decimal(str(v)))
                            for op, v in limits.items()):
                        reason = 'limit:' + key
                except (KeyError, InvalidOperation, ValueError):
                    reason = 'limit:' + key
    return {'command': command, 'verdict': 'would-refuse' if reason else 'allowed',
            'reason': reason, 'grant_digest': record.get('digest') if record else None,
            'arguments_digest': digest(values),
            'wall_time': datetime.now(timezone.utc).isoformat(),
            'monotonic_ns': time.monotonic_ns()}, values


def observe(command, arguments):
    path = os.environ.get('CAMAYOC_GRANT')
    if not path:
        return arguments
    event, values = evaluate(command, arguments, path)
    try:
        # O_NOFOLLOW prevents a redirected log from overwriting another file.
        fd = os.open(path + '.observe.jsonl', os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, 'a') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise OSError()
            os.fchmod(stream.fileno(), 0o600)
            stream.write(json.dumps(event, sort_keys=True) + '\n')
    except OSError:
        print('camayoc: grant observation log unavailable', file=sys.stderr)
    return values


def check(command, arguments):
    path = os.environ.get('CAMAYOC_GRANT')
    if not path:
        return {'command': command, 'verdict': 'not-run', 'reason': 'grant-unset'}
    return evaluate(command, arguments, path)[0]
