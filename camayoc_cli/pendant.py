"""`cy pendant`: approve the commands a pulled pendant declares. Nothing here runs one.

A pendant is somebody else's text. Pulling it must not make its commands
runnable, so `enable` has Quipu verify the pendant, shows every new or changed
command, asks once, and keeps the approved text in a private file. That file is
the only thing a later call may read: replacing the pendant changes nothing
until `enable` is run again.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    tomllib = None

from . import quipu, recipes, routing
from .secret_rules import find_secrets

CONTRACT = 'competency.toml'
SCHEMA = 'quipu-competency/1'
VERSION = 1  # of the approval file
BODY_KINDS = ('sparql', 'turtle')
MIN_QUIPU = (0, 18, 0)  # the first release that seals and checks a contract in a share
NAME = re.compile(r'[a-z][a-z0-9]*')
PLACEHOLDER = re.compile(r'\{([A-Za-z0-9_]+)\}')
RDF_TYPE = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type'


class Refused(ValueError):
    """Nothing was enabled, disabled or listed, for the reason given."""


def visible(text) -> str:
    """Text that cannot move the cursor, reorder a line or hide in the preview."""
    return ''.join(c if c.isprintable() else f'<U+{ord(c):04X}>' for c in str(text))


def _digest(value) -> str:
    return hashlib.sha256(recipes.canonical(value).encode()).hexdigest()


# The approval file

def _path(name) -> Path:
    if not NAME.fullmatch(name):
        raise Refused(f'{visible(name)!r} is not a usable name: use lowercase letters and digits, letter first')
    return Path.home() / '.config/camayoc/pendants' / (name + '.json')


def load(name) -> dict | None:
    """The approval stored under `name`, or None. An altered file is refused."""
    path = _path(name)
    try:
        approval = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except ValueError:
        raise Refused(f'{path} is not readable JSON; disable {name} and enable it again') from None
    try:
        if approval['version'] != VERSION or approval['name'] != name:
            raise Refused(f'{path} was written for another version or name; disable {name} and enable it again')
        for command_id, command in approval['commands'].items():
            record = {k: v for k, v in command.items() if k != 'sha256'}
            if (record['id'] != command_id or record['body']['kind'] not in BODY_KINDS
                    or _digest(record) != command['sha256']):
                raise Refused(f'{path} no longer holds the approved text of {visible(command_id)}; '
                              f'disable {name} and enable it again')
        for part, keys in (('pendant', ('path', 'share_id')), ('target', ('store', 'graph', 'writes_to')),
                           ('enabled', ('by', 'host', 'at'))):
            for key in keys:
                approval[part][key]
    except (AttributeError, KeyError, TypeError):
        raise Refused(f'{path} is incomplete; disable {name} and enable it again') from None
    return approval


def _save(name, approval) -> Path:
    path = _path(name)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f'.{name}.')  # created 0600
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as out:
            json.dump(approval, out, indent=2, sort_keys=True)
            out.write('\n')
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return path


# Reading a pendant, with Quipu as the verifier

def _quipu(binary, *args, cwd) -> str:
    try:
        done = subprocess.run([binary, *args], cwd=cwd, capture_output=True, text=True, encoding='utf-8',
                              errors='replace', stdin=subprocess.DEVNULL, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Refused(f'could not run {binary}: {type(exc).__name__}') from None
    if done.returncode:
        raise Refused(visible((done.stderr or done.stdout).strip())[:600] or f'quipu exited {done.returncode}')
    return done.stdout


def _binary(cwd) -> str:
    binary = os.environ.get('QUIPU_BIN') or shutil.which('quipu') or shutil.which('qp')
    if not binary:
        raise Refused('the quipu program is needed to verify a pendant; put it on PATH or set QUIPU_BIN')
    binary = os.path.abspath(binary)
    found = re.search(r'(\d+)\.(\d+)\.(\d+)', _quipu(binary, '--version', cwd=cwd))
    if not found or tuple(map(int, found.groups())) < MIN_QUIPU:
        need = '.'.join(map(str, MIN_QUIPU))
        raise Refused(f'{binary} is too old to verify the commands of a pendant; quipu {need} or newer is needed')
    return binary


@contextmanager
def _verified(directory):
    """Yield (quipu, scratch directory, contract, origin) for a pendant Quipu accepts.

    Quipu checks a private copy and the contract is read from that same copy, so
    the pendant cannot change between the check and the reading.
    """
    source = Path(directory).expanduser().absolute()
    if not (source / 'manifest.json').is_file():
        raise Refused(f'{visible(source)} is not a pendant directory: it has no manifest.json')
    if tomllib is None:
        raise Refused('pendant commands need Python 3.11+ to read the contract')
    with tempfile.TemporaryDirectory(prefix='cy-pendant-') as scratch:
        copy = Path(scratch) / 'pendant'
        copy.mkdir()
        for member in source.iterdir():
            if member.is_symlink():
                raise Refused(f'{visible(member.name)} in the pendant is a symlink')
            if member.is_file():
                shutil.copyfile(member, copy / member.name)
        binary = _binary(scratch)
        try:
            # A throwaway store: this verifies and recompiles, and stages nothing anyone uses.
            report = json.loads(_quipu(binary, 'import', str(copy), '--db', str(Path(scratch) / 'verify.db'),
                                       cwd=scratch))
        except Refused as exc:
            raise Refused(f'quipu did not verify the pendant: {exc}') from None
        manifest = json.loads((copy / 'manifest.json').read_text(encoding='utf-8'))
        if not manifest.get('competency_hash') or not (copy / CONTRACT).is_file():
            raise Refused('the pendant carries no contract; share it with `qp share --competency competency.toml`')
        raw = (copy / CONTRACT).read_bytes()
        if manifest['competency_hash'] != 'sha256:' + hashlib.sha256(raw).hexdigest():
            raise Refused(f'{CONTRACT} is not the file the pendant was sealed with')
        origin = {
            'path': str(source),
            'share_id': report['share_id'],
            'producer_store': manifest['store_id'],
            'attestation': {k: report['attestation'].get(k) for k in ('tier', 'agent', 'note')},
        }
        yield binary, scratch, raw.decode('utf-8'), origin


def _strings(value, where=''):
    if isinstance(value, dict):
        for key, child in value.items():
            yield where, str(key)
            yield from _strings(child, f'{where}.{key}' if where else str(key))
    elif isinstance(value, list):
        for child in value:
            yield from _strings(child, where)
    elif isinstance(value, str):
        yield where, value


def _refuse_secrets(text, contract):
    """Name the place and the rule, never the value. The raw text covers comments."""
    for blocks in ('question', 'command'):
        for block in contract.get(blocks, []):
            for where, value in _strings(block):
                rules = find_secrets(value)
                if rules:
                    raise Refused(f'{block["id"]}: {visible(where)} looks like a secret ({", ".join(rules)}); '
                                  'a pendant must not carry a credential')
    rules = find_secrets(text)
    if rules:
        raise Refused(f'{CONTRACT} looks like it holds a secret ({", ".join(rules)}); '
                      'a pendant must not carry a credential')


def _commands(contract) -> tuple[dict, list]:
    """({id: record}, retired ids). A record is everything a later call may use."""
    if contract.get('schema') != SCHEMA:
        raise Refused(f'the contract is not {SCHEMA}')
    records, retired = {}, []
    for question in contract.get('question', []):
        if question.get('retired'):
            retired.append(question['id'])
            continue
        if 'query' not in question:
            raise Refused(f'{question["id"]}: query_ref is not supported; write the query in the contract')
        records[question['id']] = {
            'id': question['id'], 'reach': 'read', 'summary': question['ask'],
            'inputs': question.get('inputs', {}), 'body': {'kind': 'sparql', 'text': question['query']},
            'returns': question.get('returns', {}),
        }
    for command in contract.get('command', []):
        if command.get('retired'):
            retired.append(command['id'])
            continue
        records[command['id']] = {
            'id': command['id'], 'reach': 'write', 'summary': command['does'],
            'inputs': command.get('inputs', {}), 'body': {'kind': 'turtle', 'text': command['template']},
            'satisfies': command['satisfies'], 'write_class': command['write_class'], 'key': command['key'],
        }
    if not records:
        raise Refused('the pendant declares no commands or questions that are in use')
    return records, retired


def _probe(template, inputs) -> str:
    """The template with stand-in values. An input that is part of a name stays recognisable."""
    def in_name(match):
        return f'camayoc-input-{match[1]}-'

    def in_iri(match):
        return re.sub(r'^<camayoc-input-', '<urn:camayoc-input-', PLACEHOLDER.sub(in_name, match[0]))

    def elsewhere(match):
        return {'int': '1', 'integer': '1', 'decimal': '1', 'boolean': 'true', 'date': '2000-01-01',
                'dateTime': '2000-01-01T00:00:00Z'}.get(inputs[match[1]].removesuffix('?'), 'probe')

    text = re.sub(r'<[^<>\s]*>', in_iri, template)
    text = re.sub(r'(?<=[A-Za-z0-9_:])\{([A-Za-z0-9_]+)\}', in_name, text)
    return PLACEHOLDER.sub(elsewhere, text)


def _written(binary, scratch, record) -> tuple[list, list]:
    """(classes, predicates) the template writes, as Quipu itself reads the Turtle."""
    turtle, store = Path(scratch) / f'{record["id"]}.ttl', Path(scratch) / f'{record["id"]}.db'
    turtle.write_text(_probe(record['body']['text'], record['inputs']), encoding='utf-8')
    try:
        _quipu(binary, 'knot', str(turtle), '--db', str(store), cwd=scratch)
        triples = _quipu(binary, 'export', '--format', 'ntriples', '--db', str(store), cwd=scratch)
    except Refused as exc:
        raise Refused(f'{record["id"]}: only Turtle templates are supported (not INSERT DATA), '
                      f'and quipu could not read this one: {exc}') from None
    classes, predicates = set(), set()
    for line in triples.splitlines():
        match = re.fullmatch(r'\S+ <([^>]*)> (.+) \.', line.strip())
        if match and match[1] == RDF_TYPE:
            classes.add(match[2])
        elif match:
            predicates.add(f'<{match[1]}>')
    if not classes and not predicates:
        raise Refused(f'{record["id"]}: could not tell what the template writes')

    def shown(names):
        return [re.sub(r'(?:urn:)?camayoc-input-([A-Za-z0-9_]+)-', r'{\1}', n) for n in sorted(names)]
    return shown(classes), shown(predicates)


# The three actions

def _target(graph) -> dict:
    """Where the commands will read and write; a graph route can send writes elsewhere."""
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9+.-]*:[^\s<>"{}|\\^`]+', graph):
        raise Refused(f'{visible(graph)!r} is not a graph IRI')
    store = quipu.server()
    parts = urlsplit(store)
    if parts.username or parts.password:
        raise Refused('QUIPU_SERVER holds a credential; keep it in QUIPU_AUTH_TOKEN_FILE')
    writes_to, _ = routing.destination(store, '/knot', {'graph': graph})
    return {'store': store, 'graph': graph, 'writes_to': writes_to}


def _describe(record, state, written) -> list[str]:
    lines = ['', f'{record["id"]}  {"WRITES" if record["reach"] == "write" else "READS"}  ({state})',
             f'  {visible(record["summary"])}']
    if record['inputs']:
        lines.append('  inputs: ' + ', '.join(f'{k} ({v})' for k, v in sorted(record['inputs'].items())))
    if record['reach'] == 'write':
        classes, predicates = written
        lines += [f'  writes classes: {visible(", ".join(classes)) or "none"}',
                  f'  writes predicates: {visible(", ".join(predicates)) or "none"}',
                  f'  write class: {visible(record["write_class"])}',
                  f'  must satisfy: {visible(", ".join(record["satisfies"]))}',
                  f'  identified by: {", ".join(record["key"])}']
    lines.append(f'  {record["body"]["kind"]}:')
    # Every line of foreign text carries the bar, so it cannot pass for a line of the preview.
    return lines + [f'  | {visible(line)}' for line in record['body']['text'].split('\n')]


def _login() -> str:
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_name  # the account, not $LOGNAME
    except (ImportError, KeyError):
        return getpass.getuser()


def _confirmed(question) -> bool:
    try:
        return input(question).strip().lower() in ('y', 'yes')
    except EOFError:
        return False


def _has_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def enable(directory, name, *, graph=quipu.ROOT_GRAPH, accept=None, taken=()) -> int:
    _path(name)
    if name in taken:
        raise Refused(f'`cy {name}` already exists; choose another name')
    target = _target(graph)
    before = load(name)
    with _verified(directory) as (binary, scratch, text, origin):
        contract = tomllib.loads(text)
        _refuse_secrets(text, contract)
        records, retired = _commands(contract)
        written = {i: _written(binary, scratch, r) for i, r in records.items() if r['reach'] == 'write'}

    commands = {i: {**r, 'sha256': _digest(r)} for i, r in records.items()}
    known = before['commands'] if before else {}
    moved = before is not None and before['target'] != target
    states = {}
    for command_id, command in commands.items():
        if command_id not in known:
            states[command_id] = 'new'
        elif known[command_id]['sha256'] != command['sha256']:
            states[command_id] = 'changed'
        elif moved:
            states[command_id] = 'other store or graph'
    gone = sorted(set(known) - set(commands))
    same = sorted(set(commands) - set(states))
    digest = 'sha256:' + _digest({
        'name': name, 'share_id': origin['share_id'], 'attestation': origin['attestation'], 'target': target,
        'commands': {i: c['sha256'] for i, c in commands.items()}, 'asked': states})

    print(f'Pendant:  {visible(origin["path"])}')
    print(f'Share:    {visible(origin["share_id"])}')
    if before and before['pendant']['share_id'] != origin['share_id']:
        print(f'          (approved before: {visible(before["pendant"]["share_id"])})')
    attestation = origin['attestation']
    print(f'Producer: store {visible(origin["producer_store"])}')
    signer = f' by {visible(attestation["agent"])}' if attestation['agent'] else ''
    print(f'Origin:   {visible(attestation["tier"])}{signer}: {visible(attestation["note"])}')
    print(f'Target:   store {visible(target["store"])}, graph {visible(target["graph"])}')
    if target['writes_to'] != target['store']:
        print(f'          writes go to {visible(target["writes_to"])}')
    for command_id in sorted(states):
        print('\n'.join(_describe(commands[command_id], states[command_id], written.get(command_id))))
    print()
    for label, ids in (('Already approved', same), ('No longer in the pendant', gone),
                       ('Retired, skipped', sorted(retired))):
        if ids:
            print(f'{label}: {", ".join(visible(i) for i in ids)}')

    enabled = before['enabled'] if before else None
    if states:
        print(f'Digest:   {digest}')
        if accept is not None:
            if accept != digest:
                raise Refused('--accept does not match this preview; read it again before accepting')
            how = '--accept'
        elif not _has_terminal():
            raise Refused(f'no terminal to ask on; to approve what is shown, repeat with --accept {digest}')
        elif _confirmed(f'Enable {len(states)} command(s) under "{name}"? [y/N] '):
            how = 'terminal'
        else:
            print('Not enabled.' + (' The earlier approval stays in force.' if before else ''))
            return 1
        enabled = {'by': _login(), 'host': socket.gethostname(), 'how': how,
                   'at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    path = _save(name, {'version': VERSION, 'name': name, 'pendant': origin, 'target': target,
                        'commands': commands, 'enabled': enabled})
    print(f'{"Approved" if states else "Nothing new to approve"}; recorded in {path}')
    print('This version of cy records the approval; it cannot run the commands yet.')
    return 0


def listing() -> int:
    code, found = 0, False
    for path in sorted((Path.home() / '.config/camayoc/pendants').glob('[a-z]*.json')):
        found = True
        try:
            approval = load(path.stem)
        except (Refused, OSError) as exc:
            print(f'{visible(path.stem)}: REFUSED: {exc}', file=sys.stderr)
            code = 2
            continue
        if approval is None:  # disabled since the directory was read
            continue
        enabled, target = approval['enabled'], approval['target']
        print(f'{approval["name"]}  {visible(approval["pendant"]["share_id"])}')
        print(f'  from {visible(approval["pendant"]["path"])}')
        print(f'  store {visible(target["store"])}, graph {visible(target["graph"])}')
        if target['writes_to'] != target['store']:
            print(f'  writes go to {visible(target["writes_to"])}')
        print(f'  enabled by {visible(enabled["by"])} on {visible(enabled["host"])} at {visible(enabled["at"])}')
        for command_id, command in sorted(approval['commands'].items()):
            reach = 'WRITES' if command['reach'] == 'write' else 'READS '
            print(f'  {reach} {command_id}: {visible(command["summary"])}')
    if not found:
        print('No pendant is enabled.')
    return code


def disable(name) -> int:
    try:
        _path(name).unlink()  # also the way out of an approval that `load` refuses
    except FileNotFoundError:
        raise Refused(f'no pendant is enabled as {name}') from None
    print(f'Disabled {name}.')
    return 0


def add_parser(sub) -> None:
    parser = sub.add_parser('pendant', help='approve, list or remove the commands of a pendant')
    # The live table of `cy` commands: it is complete by the time a call reads it.
    parser.set_defaults(taken=sub.choices)
    actions = parser.add_subparsers(dest='pendant_action', required=True, metavar='<action>')
    on = actions.add_parser('enable', help='show the commands a pendant declares and approve them once')
    on.add_argument('directory', help='pendant directory written by `qp share --competency`')
    on.add_argument('--as', dest='name', required=True, help='name the commands go under')
    on.add_argument('--graph', default=quipu.ROOT_GRAPH, help='graph they read and write (default: %(default)s)')
    on.add_argument('--accept', metavar='DIGEST', help='approve without a terminal; DIGEST is printed by the preview')
    actions.add_parser('list', help='list the enabled pendants and their commands')
    off = actions.add_parser('disable', help='remove an approval')
    off.add_argument('name')


def main(args) -> int:
    try:
        if args.pendant_action == 'enable':
            return enable(args.directory, args.name, graph=args.graph, accept=args.accept, taken=args.taken)
        if args.pendant_action == 'list':
            return listing()
        return disable(args.name)
    except (Refused, routing.RoutingError, OSError) as exc:
        sys.stdout.flush()
        print(f'REFUSED: {exc}', file=sys.stderr)
        return 2
