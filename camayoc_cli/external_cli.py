"""Governed command recipes with private receipts."""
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

from . import quipu, recipes
from .recipes import Q

RDF = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type'
XSD = 'http://www.w3.org/2001/XMLSchema#dateTime'
# Attribution supplied by an event-driven caller, never authority or payload.
CALLER_REACTION = 'https://w3id.org/intigraph/camayoc/core/ns#callerReaction'
CALLER_EVENT = Q + 'eventId'
CALLER_ATTEMPT = 'https://w3id.org/intigraph/camayoc/core/ns#callerAttempt'
CALLER_TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/#@?&=+,~%-]{0,255}')
# Canonical lowercase UUIDv4, so one attempt has exactly one spelling.
CALLER_UUID4 = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}')


class Refused(ValueError):
    def __init__(self, message, reason='validation'):
        super().__init__(message)
        self.reason = reason


def check_caller(caller):
    """Return (reaction label, event ID[, attempt UUIDv4]), or None for a direct call."""
    if caller is None:
        return None
    if (not isinstance(caller, (tuple, list)) or len(caller) not in (2, 3)
            or not all(isinstance(v, str) for v in caller)
            or not all(CALLER_TOKEN.fullmatch(v) for v in caller[:2])
            or not all(CALLER_UUID4.fullmatch(v) for v in caller[2:])):
        raise Refused('invalid caller context')
    return tuple(caller)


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


def receipt(path, declaration, hashes, arguments, started, outcome, reason=None, evidence=None, namespace=None, caller=None):
    """Arguments remain digested; only declared structured evidence is retained."""
    call = 'urn:uuid:' + str(uuid.uuid4())
    rec = 'urn:uuid:' + str(uuid.uuid4())
    payload = 'urn:sha256:' + hashlib.sha256(json.dumps(arguments, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    command = 'urn:camayoc:command:' + declaration['name']
    recipe = declaration['recipe']
    now = datetime.now(timezone.utc).isoformat()
    triples = [
        (command, RDF, f'<{Q}Command>'),
        (call, RDF, f'<{Q}CommandCall>'),
        (call, Q+'callsCommand', f'<{command}>'),
        # Explicitly unbound v0 marker: this is NOT an authorising warrant.
        (call, Q+'underWarrant', '<urn:camayoc:warrant:unbound-v0>'),
        (call, Q+'callPayload', f'<{payload}>'),
        (rec, RDF, f'<{Q}Receipt>'),
        (rec, Q+'usedRecipe', '<'+recipe['iri']+'>'),
        (rec, Q+'recipeSha256', json.dumps(recipe['sha256'])),
        (rec, Q+'receiptFor', f'<{call}>'),
        (rec, Q+'assertedAt', json.dumps(started)+f'^^<{XSD}>'),
        (rec, Q+'receivedAt', json.dumps(now)+f'^^<{XSD}>'),
        (rec, Q+'callOutcome', json.dumps(outcome)),
    ]
    for sha in hashes:
        triples.append((rec, Q+'programSha256', json.dumps(sha)))
    for key, value in (evidence or {}).items():
        triples.append((rec, namespace+key, json.dumps(value)))
    if caller:
        # On the Receipt: the CommandCall envelope is closed.
        for predicate, value in zip((CALLER_REACTION, CALLER_EVENT, CALLER_ATTEMPT), caller):
            triples.append((rec, predicate, json.dumps(value)))
    if reason:
        triples.append((rec, Q+'callRejectionReason', json.dumps(reason)))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as stream:
        if stat.S_IMODE(os.fstat(stream.fileno()).st_mode) != 0o600:
            raise Refused('receipts file must have mode 0600')
        stream.write(''.join(f'<{s}> <{p}> {o} .\n' for s, p, o in triples))


def validate_evidence(command, parsed):
    if not isinstance(parsed, dict):
        raise ValueError('expected object')
    fields = command['receiptFields']
    if any(not isinstance(parsed.get(k), str) or not re.fullmatch(pattern, parsed[k])
           for k, pattern in fields.items()):
        raise ValueError('invalid evidence')
    return {k: parsed[k] for k in fields}


def previous_evidence(path, command, arguments, namespace, hashes):
    if not path.exists():
        return None
    nodes = {}
    for line in path.read_text().splitlines():
        match = re.fullmatch(r'<([^>]+)> <([^>]+)> (.+) \.', line)
        if not match:
            raise Refused('malformed receipt history', 'precondition')
        subject, predicate, value = match.groups()
        node = nodes.setdefault(subject, {})
        if predicate == Q+'programSha256':
            node.setdefault(predicate, []).append(value)
        elif predicate in node and value != node[predicate]:
            raise Refused('conflicting receipt history', 'precondition')
        else:
            node[predicate] = value
    payload = '<urn:sha256:' + hashlib.sha256(json.dumps(arguments, sort_keys=True, separators=(',', ':')).encode()).hexdigest() + '>'
    calls = {s for s, n in nodes.items() if n.get(Q+'callPayload') == payload
             and n.get(Q+'callsCommand') == '<urn:camayoc:command:'+command['name']+'>'}
    for node in reversed(list(nodes.values())):
        if node.get(Q+'receiptFor', '')[1:-1] in calls and node.get(Q+'callOutcome') == '"asserted"':
            recipe = command['recipe']
            if (node.get(Q+'usedRecipe') != '<'+recipe['iri']+'>'
                    or node.get(Q+'recipeSha256') != json.dumps(recipe['sha256'])
                    or node.get(Q+'programSha256', []) != list(map(json.dumps, hashes))):
                raise Refused('receipt recipe or program mismatch', 'precondition')
            try:
                return validate_evidence(command, {k: json.loads(node[namespace+k]) for k in command['receiptFields']})
            except (KeyError, ValueError, TypeError):
                raise Refused('malformed receipt history', 'precondition')
    return None


def call(declaration, command, arguments, config_path, caller=None):
    started = datetime.now(timezone.utc).isoformat()
    # Even missing/broken config gets a local rejected receipt.
    receipt_path = config_path.parent / (declaration['name'] + '.receipts.nt')
    evidence = {}
    hashes = []
    reason, lines, code = None, [], 0
    context, context_error = None, None
    try:
        context = check_caller(caller)
    except Refused as exc:
        context_error = exc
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
        # Refused only once the receipt sink is known, so the refusal lands there.
        if context_error:
            raise context_error
        if 'commands' in cfg:
            raise Refused('replace local recipes with program bindings')
        kind, body = recipes.resolve(command)
        if kind != 'sparql':
            templates, hashes = recipes.bind([body] if kind == 'argv' else body, cfg['programs'])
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
            if spec.get('pattern') and not re.fullmatch(spec['pattern'], value):
                raise Refused('invalid parameter '+key)
            values[key] = value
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
        if kind == 'sparql':
            if 'query' in body:
                result = quipu.Client().ask(body['query'], values)
                lines = [json.dumps(result, sort_keys=True)]
            else:
                from . import memory
                result = memory.record(body['record'], values, derived_from=command['recipe']['iri'])
                if result.code:
                    raise Refused('shaped write refused', 'precondition')
                lines = result.lines
        else:
            lines, evidence = run_external(cfg, templates, values, command, receipt_path,
                                           arguments, declaration, hashes, timeout)
    except (quipu.QuipuError, Refused, ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.TimeoutExpired) as exc:
        reason = exc.reason if isinstance(exc, Refused) else 'precondition'
        # Exceptions can contain argv or private file contents; do not echo them.
        lines = ['REFUSED: '+(str(exc) if isinstance(exc, Refused) else 'host-local recipe unavailable or failed')]
        code = 2
    try:
        receipt(receipt_path, command, hashes, arguments, started, 'rejected' if code else 'asserted', reason, evidence if not code else None, declaration.get('namespace'), context)
    except (OSError, ValueError):
        return Outcome(2, ['REFUSED: local receipt could not be recorded; external outcome may be uncertain'])
    return Outcome(code, lines)


def run_external(cfg, templates, values, command, receipt_path, arguments, declaration, hashes, timeout):
    lines, evidence = [], {}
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
    # All templates are validated before the first external call.
    vectors = [argv(step, values) for step in templates]
    if any(secret in arg for vector in vectors for arg in vector for secret in secrets):
        raise Refused('secret values must not appear in argv')
    cached = previous_evidence(receipt_path, command, arguments, declaration.get('namespace'), hashes) if command.get('idempotent') else None
    if cached is not None:
        evidence = dict(cached, noOp='true')
        vectors = []
        lines = [json.dumps(dict(cached, noOp=True), sort_keys=True)]
    if command.get('receiptFields') and len(vectors) > 1:
        raise Refused('structured receipt recipe needs exactly one argv')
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
        if command.get('receiptFields'):
            try:
                parsed = json.loads(result.stdout)
                evidence = validate_evidence(command, parsed)
                if any(secret in value for value in evidence.values() for secret in secrets):
                    raise ValueError()
                if 'noOp' in parsed and not isinstance(parsed['noOp'], bool):
                    raise ValueError()
                evidence['noOp'] = str(parsed.get('noOp', False)).lower()
            except (ValueError, TypeError):
                raise Refused('malformed recipe evidence', 'precondition')
            lines = [json.dumps(dict(evidence, noOp=evidence['noOp'] == 'true'), sort_keys=True)]
    return lines, evidence
