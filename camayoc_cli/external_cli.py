"""Host-local argv recipes with device policy and private, digest-only receipts."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import string
import subprocess
import uuid

from .memory import Outcome

Q = 'https://scbrown.github.io/quechua/ns#'
RDF = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type'
XSD = 'http://www.w3.org/2001/XMLSchema#dateTime'


class Refused(ValueError):
    def __init__(self, message, reason='validation'):
        super().__init__(message)
        self.reason = reason


def check_config(config, allowed_url_keys):
    """Only an explicitly declared top-level URL key may contain a URL."""
    def walk(value, path=()):
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, path + (key,))
        elif isinstance(value, list):
            for child in value:
                walk(child, path + ('[]',))
        elif isinstance(value, str) and re.search(r'https?://', value, re.I):
            if len(path) != 1 or path[0] not in allowed_url_keys:
                raise Refused('HTTP(S) URL outside declared allowed_url_keys')
    walk(config)


def argv(template, values):
    if not isinstance(template, list) or not template or not all(isinstance(v, str) for v in template):
        raise Refused('argv template must be a nonempty list of strings')
    result = []
    for part in template:
        for _, key, spec, conversion in string.Formatter().parse(part):
            if key is not None and (key not in values or spec or conversion or part != '{'+key+'}'):
                raise Refused('invalid argv template parameter')
        result.append(part.format_map(values))
    if not Path(result[0]).is_absolute():
        raise Refused('executable must be an absolute host-local path')
    return result


def receipt(path, name, arguments, started, outcome, reason=None):
    """No argument values or credentials enter the RDF envelope."""
    call = 'urn:uuid:' + str(uuid.uuid4())
    rec = 'urn:uuid:' + str(uuid.uuid4())
    payload = 'urn:sha256:' + hashlib.sha256(json.dumps(arguments, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    command = 'urn:camayoc:command:' + name
    now = datetime.now(timezone.utc).isoformat()
    triples = [
        (command, RDF, f'<{Q}Command>'),
        (call, RDF, f'<{Q}CommandCall>'),
        (call, Q+'callsCommand', f'<{command}>'),
        # Explicitly unbound v0 marker: this is NOT an authorising warrant.
        (call, Q+'underWarrant', '<urn:camayoc:warrant:unbound-v0>'),
        (call, Q+'callPayload', f'<{payload}>'),
        (rec, RDF, f'<{Q}Receipt>'),
        (rec, Q+'receiptFor', f'<{call}>'),
        (rec, Q+'assertedAt', json.dumps(started)+f'^^<{XSD}>'),
        (rec, Q+'receivedAt', json.dumps(now)+f'^^<{XSD}>'),
        (rec, Q+'callOutcome', json.dumps(outcome)),
    ]
    if reason:
        triples.append((rec, Q+'callRejectionReason', json.dumps(reason)))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as stream:
        if stat.S_IMODE(os.fstat(stream.fileno()).st_mode) != 0o600:
            raise Refused('receipts file must have mode 0600')
        stream.write(''.join(f'<{s}> <{p}> {o} .\n' for s, p, o in triples))


def call(declaration, command, arguments, config_path):
    started = datetime.now(timezone.utc).isoformat()
    # Even missing/broken config gets a local rejected receipt.
    receipt_path = config_path.parent / 'home.receipts.nt'
    reason, lines, code = None, [], 0
    try:
        from .interfaces import tomllib
        if tomllib is None:
            raise Refused('interface commands need Python 3.11+')
        if not config_path.is_file():
            raise Refused('host-local config required', 'precondition')
        cfg = tomllib.loads(config_path.read_text())
        check_config(cfg, declaration.get('allowed_url_keys', []))
        if cfg.get('receipts'):
            configured_path = Path(cfg['receipts']).expanduser()
            if not configured_path.is_absolute():
                raise Refused('receipts must be an absolute local path')
            receipt_path = configured_path
        specs = command.get('parameters', {})
        if not isinstance(arguments, dict) or set(arguments) - set(specs):
            raise Refused('unknown parameters')
        values = {}
        for key, spec in specs.items():
            value = arguments.get(key, False if spec.get('type') == 'boolean' else None)
            if not isinstance(value, bool if spec.get('type') == 'boolean' else str):
                raise Refused('missing or invalid parameter '+key)
            if isinstance(value, str) and any(c in value for c in '{}'):
                raise Refused('template braces in parameter')
            values[key] = value
        device = values.get('device', values.get('tv'))
        if device in cfg.get('deny_devices', []):
            raise Refused('device is denied', 'authorisation')
        if device not in cfg.get('allow_devices', []):
            raise Refused('device is not allowed', 'precondition')
        if command['reach'] != 'read' and values.get('confirm') is not True:
            raise Refused('needs an explicit request from a person; see the device rules', 'authorisation')
        timeout = cfg.get('timeout', 120)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 180:
            raise Refused('timeout must be in (0, 180] seconds')
        # Fail before acting if the receipt sink cannot be opened securely.
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(receipt_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
                raise Refused('receipts file must have mode 0600')
        finally:
            os.close(fd)
        env = {'PATH': os.defpath, 'HOME': str(Path.home())}
        secrets = []
        for key, token_path in cfg.get('secret_files', {}).items():
            if not re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
                raise Refused('invalid secret env var name')
            fd = os.open(Path(token_path).expanduser(), os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                    raise Refused('token file must be a regular file with mode 0600')
                token = stream.read().strip()
            if not token:
                raise Refused('empty token file')
            secrets.append(token)
            env[key] = token
        for key, value in cfg.get('env', {}).items():
            if not isinstance(value, str) or key in env or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
                raise Refused('invalid environment setting')
            env[key] = value
        if 'plex_url' in cfg:
            env['PLEX_URL'] = cfg['plex_url']
        recipe = cfg['commands'][command['name'].split('.')[1]]
        templates = recipe.get('steps', [recipe.get('argv')])
        if not isinstance(templates, list) or not templates:
            raise Refused('recipe needs argv or steps')
        # All templates are validated before the first external call.
        vectors = [argv(step, values) for step in templates]
        if any(secret in arg for vector in vectors for arg in vector for secret in secrets):
            raise Refused('secret values must not appear in argv')
        import time
        deadline = time.monotonic() + timeout
        for vector in vectors:
            result = subprocess.run(vector, env=env, capture_output=True, text=True,
                                    timeout=max(0.001, deadline-time.monotonic()), shell=False)
            # Helpers may accidentally echo credentials: redact before returning.
            output = result.stdout + result.stderr
            for secret in secrets:
                output = output.replace(secret, '[REDACTED]')
            lines.extend(output.splitlines())
            if result.returncode:
                raise Refused('external command failed', 'precondition')
    except (Refused, ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.TimeoutExpired) as exc:
        reason = exc.reason if isinstance(exc, Refused) else 'precondition'
        # Exceptions can contain argv or private file contents; do not echo them.
        lines = ['REFUSED: '+(str(exc) if isinstance(exc, Refused) else 'host-local recipe unavailable or failed')]
        code = 2
    try:
        receipt(receipt_path, command['name'], arguments, started, 'rejected' if code else 'asserted', reason)
    except (OSError, ValueError):
        return Outcome(2, ['REFUSED: local receipt could not be recorded; external outcome may be uncertain'])
    return Outcome(code, lines)
