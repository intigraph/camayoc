"""Portable command plans. The installed declaration pins the approved graph version."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import quipu

Q = 'https://scbrown.github.io/quechua/ns#'
NAME = re.compile(r'[a-z][a-z0-9_-]*')
SHELLS = {'sh', 'bash', 'dash', 'ash', 'zsh', 'fish', 'ksh', 'csh', 'tcsh',
          'cmd', 'powershell', 'pwsh', 'just', 'justfile', 'env', 'busybox'}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def digest(kind, body):
    return hashlib.sha256(canonical({kind: body}).encode()).hexdigest()


def check_program(name):
    if not NAME.fullmatch(name) or name in SHELLS:
        raise ValueError('expected a program binding, no shell or justfile')


def validate(command, kind, body):
    if command['runsVia'] == 'quipu':
        operation = {'read': 'query', 'write': 'record'}.get(command['reach'])
        if (kind != 'sparql' or not operation or not isinstance(body, dict)
                or set(body) != {operation} or not NAME.fullmatch(body[operation])):
            raise ValueError('expected stored query or shaped record for command reach')
        return
    if command['runsVia'] != 'external-cli' or kind not in ('argv', 'steps'):
        raise ValueError('unsupported recipe kind')
    steps = [body] if kind == 'argv' else body
    if not isinstance(steps, list) or not steps:
        raise ValueError('empty recipe')
    for step in steps:
        if not isinstance(step, list) or not step or not all(isinstance(s, str) for s in step):
            raise ValueError('expected argv strings')
        check_program(step[0])
        for arg in step[1:]:
            if ('\0' in arg or arg.startswith('/') or '://' in arg
                    or ('{' in arg or '}' in arg) and arg not in {
                        '{'+p+'}' for p in command.get('parameters', {})}):
                raise ValueError('invalid portable recipe argument')


def identify(name, sha):
    return 'urn:camayoc:recipe:' + name + ':' + sha


def pin(command, kind, body):
    validate(command, kind, body)
    sha = digest(kind, body)
    return {'iri': identify(command['name'], sha), 'sha256': sha}


def resolve(command):
    expected = command['recipe']
    name = command['name']
    governance = '' if command['reach'] == 'read' else (
        f'<{expected["iri"]}> q:governedAt "tool_layer" . ?command q:governedAt "tool_layer" .')
    query = f"""PREFIX q: <{Q}>
    SELECT ?kind ?body ?sha ?command ?reach ?via ?source WHERE {{
      GRAPH <urn:camayoc:interfaces:{name.split('.')[0]}> {{
        <{expected['iri']}> a q:Recipe ; q:bodyKind ?kind ; q:recipeBody ?body ;
            q:recipeSha256 ?sha ; q:implementsCommand ?command ; q:reach ?reach ;
            <http://www.w3.org/ns/prov#wasDerivedFrom> ?source .
        {governance}
        ?command a q:Command ; q:reach ?reach ; q:runsVia ?via .
      }}
    }} LIMIT 2"""
    rows = quipu.Client().query(query, require_complete=True)
    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError('missing or ambiguous recipe')
    row = {k: quipu.value(v) for k, v in rows[0].items()}
    kind, body = row['kind'], json.loads(row['body'])
    if (row['command'] != 'urn:camayoc:command:' + name or row['reach'] != command['reach']
            or row['via'] != command['runsVia'] or row['source'] != 'urn:camayoc:interfaces:' + name.split('.')[0] + '.toml'
            or row['sha'] != expected['sha256'] or row['body'] != canonical(body)
            or pin(command, kind, body) != expected):
        raise ValueError('recipe does not match declaration')
    return kind, body


def bind(steps, programs):
    vectors, hashes = [], []
    for name, *args in steps:
        path = Path(programs[name])
        if not path.is_absolute() or not path.is_file():
            raise ValueError('expected absolute program path')
        for candidate in (path, path.resolve()):
            if candidate.stem.lower() in SHELLS:
                raise ValueError('shell or justfile runner refused')
        sha = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(65536), b''):
                sha.update(chunk)
        hashes.append(sha.hexdigest())
        vectors.append([str(path), *args])
    return vectors, hashes
