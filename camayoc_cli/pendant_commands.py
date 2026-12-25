"""Run the approved commands of pendants, as `cy <group> <command>` and as MCP tools.

`commands.py` decides which commands count; this file only runs what it calls
runnable. Both surfaces end in `_perform`, so the same input gives the same text.
Each pendant keeps its own graph `urn:camayoc:interfaces:<group>`, and the commands
of all of them are available together. A name counts only in its own graph, so no
other graph can take or block it.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import json
import queue
import re
import sys
import threading
import time

from . import commands, grant, interfaces, memory, quipu, recipes, routing
from .commands import GRAPH, SH, TYPE, XSD, Invalid, Refused, visible
from .secret_rules import find_secrets

#: Off until a change of its own turns it on.
RUNNING_ENABLED = False
LOCKED = 'running pendant commands is not enabled in this build'

#: The cap of `cy recall`: more rows need an explicit limit.
ROWS = 50
MOST_ROWS = 10_000
#: The longest value of one input, in characters.
MOST_TEXT = 10_000
#: How long a word that `cy` does not know may wait for the store.
ASK_SECONDS = 2.0
#: How long the list of MCP tools may wait for the store, all its reads together.
TOOLS_SECONDS = 5.0
COMMAND = 'urn:camayoc:command:'
TOOL = re.compile(r'([a-z][a-z0-9]*)_([a-z][a-z0-9_]*)')
IRI = re.compile(r'[A-Za-z][A-Za-z0-9+.-]*:[^\s<>"{}|\\^`\x00-\x1f\x7f]+')
NUMBER = re.compile(rf'"([^"]*)"\^\^<{re.escape(XSD)}(?:integer|decimal)>')
# Strings, IRIs, comments and escaped characters come first: in those, `$name` is no variable.
TOKEN = re.compile('|'.join((
    r'"""(?:"{0,2}(?:[^"\\]|\\.))*"""',
    r"'''(?:'{0,2}(?:[^'\\]|\\.))*'''",
    r'"(?:[^"\\\n\r]|\\.)*"',
    r"'(?:[^'\\\n\r]|\\.)*'",
    r'<(?:[^<>"{}|^`\\\x00-\x20]|\\[uU][0-9A-Fa-f]+)*>',
    r'\#[^\n\r]*',
    r'\\.',
    r'(?P<sign>[?$])(?P<name>\w+)',
    r'.',
)), re.S)


def _unlocked() -> None:
    if not RUNNING_ENABLED:
        raise Refused(LOCKED)


def next_step(group) -> str:
    """What `cy commands approve` says last."""
    if not RUNNING_ENABLED:
        return 'This version of cy records the approval; it cannot run the commands yet.'
    return f'`cy {group} --help` shows how to run them; `cy mcp` offers them as tools.'


# Which commands there are

def declared(client) -> dict[str, set[str]]:
    """{group: the command names its graph claims}. The names are untrusted: only compare them."""
    rows = client.query(f'SELECT DISTINCT ?g ?c ?name WHERE {{ GRAPH ?g {{ ?c a <{recipes.Q}Command> '
                        f'OPTIONAL {{ ?c <{recipes.Q}commandName> ?name }} }} '
                        f'FILTER(STRSTARTS(STR(?g), "{GRAPH}")) }}', require_complete=True)
    out = defaultdict(set)
    for row in rows:
        held = out[quipu.value(row['g'])[len(GRAPH):]]
        held.add(quipu.value(row['c']).removeprefix(COMMAND))
        if row.get('name') is not None:
            held.add(quipu.value(row['name']))
    return dict(out)


def _soon(action, seconds):
    """What `action` returns, or TimedOut after `seconds`. It may still run then, so it must only read.

    A socket timeout alone is no such limit: it covers neither the name lookup nor an
    answer that arrives in drips.
    """
    box = queue.SimpleQueue()

    def run():
        try:
            box.put((action(), None))
        except Exception as exc:  # noqa: BLE001 - raised below, where it is handled
            box.put((None, exc))
    threading.Thread(target=run, daemon=True).start()
    try:
        result, failed = box.get(timeout=seconds)
    except queue.Empty:
        raise quipu.TimedOut(f'no answer within {seconds:g} seconds') from None
    if failed is not None:
        raise failed
    return result


def _declared_soon() -> dict[str, set[str]]:
    client = quipu.Client(timeout=ASK_SECONDS)
    return _soon(lambda: declared(client), ASK_SECONDS)


def _not_known(name, exc) -> str:
    return f'The store did not answer, so a pendant command {name} may exist or not: {_why(exc)}'


def _taken(parser=None):
    """The names of cy's own commands, including the interfaces declared on this host."""
    from . import cli
    return next(a for a in (parser or cli.build_parser())._actions if a.dest == 'command').choices


def _open(client, name, taken) -> dict:
    """The approved record of one command, or Refused with the reason."""
    _unlocked()
    group = name.partition('.')[0]
    why = commands._unusable(group, taken)
    if why:
        raise Refused(f'{visible(name)}: {why}')
    good, bad = commands.read(client, group)
    if name in bad:
        raise Refused(f'{visible(name)} cannot be used: {visible(bad[name])}')
    if name not in good:
        known = ', '.join(sorted(good)) or 'none that can be used'
        raise Refused(f'{visible(name)} is not in the store; {group} has: {known}')
    try:
        return commands.runnable(good[name], commands.approvals(client, commands.previews({name: good[name]}))[0])
    except Invalid as exc:
        sources = sorted({s for v in good[name].values() if isinstance(v, dict) for s in v['sources']})
        brought = f' (from {visible(", ".join(sources))})' if len(sources) > 1 else ''
        raise Refused(f'{name}: {exc}{brought}; `cy commands approve {group}` shows it') from None


def _still_approved(client, record) -> None:
    """Read the command and then its approval again. Refuse unless they still cover exactly `record`."""
    try:
        now = _open(client, record['name'], ())
    except quipu.QuipuError as exc:
        raise Refused(f'the approval of {record["name"]} could not be read again, so nothing was written '
                      f'({visible(exc)})') from None
    except Refused as exc:
        raise Refused(f'{exc}. Nothing was written') from None
    if now['evidence'] != record['evidence']:
        raise Refused(f'{record["name"]} changed since it was checked, so nothing was written')


# Inputs

def _is_iri(text) -> bool:
    """A full IRI that shows as what it is: no control character, direction mark or other hidden one."""
    return bool(IRI.fullmatch(text)) and text.isprintable()


def _real(*moment) -> bool:
    try:
        datetime(*moment)
        return True
    except ValueError:
        return False


def _date(text) -> bool:
    return bool(re.fullmatch(r'\d{4}-\d\d-\d\d', text, re.ASCII)) and _real(*map(int, text.split('-')))


def _time(text) -> bool:
    match = re.fullmatch(r'(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.\d{1,9})?(?:Z|[+-](\d\d):(\d\d))?',
                         text, re.ASCII)
    if not match:
        return False
    *moment, hours, minutes = (int(part or 0) for part in match.groups())
    return _real(*moment) and minutes < 60 and hours * 60 + minutes <= 14 * 60


CHECKS = {
    'integer': (re.compile(r'[+-]?[0-9]{1,100}').fullmatch, 'a whole number'),
    'decimal': (re.compile(r'[+-]?([0-9]{1,100}(\.[0-9]{0,100})?|\.[0-9]{1,100})').fullmatch,
                'a decimal number, given as text'),
    'boolean': (('true', 'false').__contains__, 'true or false'),
    'date': (_date, 'a date such as 2026-01-31'),
    'dateTime': (_time, 'a time such as 2026-01-31T12:00:00Z'),
    'iri': (_is_iri, 'a full IRI without hidden characters'),
}


def _number(text) -> str:
    """One spelling for one number. The store compares spellings, so 7.5, 7.50 and +07.5 would be three values."""
    whole, _, part = text.lstrip('+-').partition('.')
    number = (whole.lstrip('0') or '0') + ('.' + part.rstrip('0')).rstrip('.')
    return '-' + number if text.startswith('-') and number != '0' else number


def _term(name, type_, value) -> str:
    """One input as an RDF term. The command line sends text, an MCP client may send JSON numbers."""
    if isinstance(value, list):
        raise Refused(f'input {name} takes one value')
    if type_ == 'boolean' and isinstance(value, bool):
        value = str(value).lower()
    elif (type_ in ('integer', 'decimal') and isinstance(value, int) and not isinstance(value, bool)
            and abs(value) < 10 ** 100):
        value = str(value)
    if isinstance(value, str) and len(value) > MOST_TEXT:
        raise Refused(f'input {name} is longer than {MOST_TEXT} characters')
    if type_ == 'string':
        if not isinstance(value, str):
            raise Refused(f'input {name} must be text')
        if re.search('[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]', value):
            raise Refused(f'input {name} holds a control character')
        return memory.lit(value)
    check, wanted = CHECKS[type_]
    if not isinstance(value, str) or not check(value) or re.search('[\ud800-\udfff]', value):
        raise Refused(f'input {name} must be {wanted}')
    if type_ in ('integer', 'decimal'):
        value = _number(value)
    return f'<{value}>' if type_ == 'iri' else f'{memory.lit(value)}^^<{XSD}{type_}>'


def _inputs(record, arguments) -> tuple[str | None, dict[str, str], int | None]:
    """(the node to write, {input: RDF term}, the row limit), with every value checked."""
    parameters, write = record['parameters'], record['reach'] == 'write'
    unknown = sorted(set(arguments) - set(parameters) - {'id' if write else 'limit'})
    if unknown:
        raise Refused(f'{record["name"]} has no input {visible(unknown[0])}')
    needed = (['id'] if write else []) + sorted(name for name, spec in parameters.items() if spec['required'])
    missing = [name for name in needed if name not in arguments]
    if missing:
        raise Refused(f'{record["name"]} needs the input {", ".join(missing)}')
    node = _term('id', 'iri', arguments['id']) if write else None
    limit = arguments.get('limit') if not write else None
    if limit is not None:
        text = str(limit) if isinstance(limit, int) and not isinstance(limit, bool) else limit
        if not isinstance(text, str) or not re.fullmatch('[1-9][0-9]{0,4}', text) or int(text) > MOST_ROWS:
            raise Refused(f'limit must be a whole number from 1 to {MOST_ROWS}')
        limit = int(text)
    terms = {name: _term(name, spec['type'], arguments[name])
             for name, spec in sorted(parameters.items()) if name in arguments}
    return node, terms, limit


def _iri(record, text) -> str:
    if not _is_iri(text):
        raise Refused(f'{record["name"]} uses {visible(text)}, which is not a full IRI without hidden characters')
    return f'<{text}>'


def _path(record, name) -> str:
    return _iri(record, record['parameters'][name]['path'])


def _shape(record, target) -> str:
    """The approved inputs as SHACL, built from the approved record and not read again."""
    lines = []
    for name, spec in sorted(record['parameters'].items()):
        kind = f'<{SH}nodeKind> <{SH}IRI>' if spec['type'] == 'iri' else f'<{SH}datatype> <{XSD}{spec["type"]}>'
        pattern = '' if spec['pattern'] is None else f' ; <{SH}pattern> {memory.lit(spec["pattern"])}'
        lines.append(f' ; <{SH}property> [ <{SH}path> {_path(record, name)} ; {kind} ; '
                     f'<{SH}minCount> {int(spec["required"])} ; <{SH}maxCount> 1{pattern} ]')
    return f'<urn:camayoc:input> a <{SH}NodeShape> ; {target}{"".join(lines)} .'


def _conforms(client, record, shape, data, consequence) -> None:
    """Refuse unless the store itself says that the inputs fit the approved shape."""
    try:
        answer = client._request('/validate', {'shapes': shape, 'data': data})
    except quipu.QuipuError as exc:
        raise Refused(f'the store could not check the inputs of {record["name"]}, so {consequence} '
                      f'({visible(exc)})') from None
    if answer.get('conforms') is False:
        issues = '; '.join(quipu.refusal_lines(answer.get('issues') or [])) or 'no reason given'
        raise Refused(f'the inputs do not fit {record["name"]}, so {consequence}: {visible(issues)}')
    if answer.get('conforms') is not True:
        raise Refused(f'the store gave no clear answer about the inputs of {record["name"]}, so {consequence}')


# Running

def fill(query, terms, parameters) -> str:
    """The approved query with each `$input` token replaced by a whole RDF term.

    This works on tokens, so a value cannot end a string or start another pattern.
    An optional input that was not given stays an unbound variable. `approve` calls this
    without values, so a query that can never run is not offered.
    """
    used = set()

    def replace(match):
        name = match['name']
        if name not in parameters:
            return match[0]
        if match['sign'] == '?':
            raise Invalid(f'its query uses ?{name}, which is the input ${name}; the variable needs another name')
        used.add(name)
        return f' {terms[name]} ' if name in terms else match[0]

    filled = TOKEN.sub(replace, query)
    unused = sorted(set(parameters) - used)
    if unused:
        raise Invalid(f'its query does not use ${unused[0]} as a variable')
    return filled


def _line(row) -> str:
    """One row as JSON on one line, in which nothing can move the cursor or reorder text."""
    text = json.dumps({key: quipu.value(cell) if isinstance(cell, dict) else cell for key, cell in row.items()},
                      ensure_ascii=False)
    return ''.join(c if c.isprintable() else json.dumps(c)[1:-1] for c in text)


def _read(client, record, terms, limit) -> memory.Outcome:
    _unlocked()
    query = fill(record['recipe']['body']['query'], terms, record['parameters'])
    if any(record['parameters'][name]['pattern'] is not None for name in terms):
        node = '<urn:camayoc:input:values>'
        data = node + ' ; '.join(f' {_path(record, name)} {term}' for name, term in terms.items()) + ' .'
        _conforms(client, record, _shape(record, f'<{SH}targetNode> {node}'), data, 'nothing was read')
    answer = client._request('/query', {'query': query, 'verbose': True})
    if isinstance(answer.get('result'), bool):
        return memory.Outcome(0, [json.dumps(answer['result'])])
    if 'triples' in answer:
        raise Refused(f'{record["name"]} is neither a SELECT nor an ASK query')
    rows = answer.get('rows')
    if answer.get('truncated') or not isinstance(rows, list) or answer.get('count', len(rows)) != len(rows):
        raise quipu.QuipuError('the store did not return the whole answer; narrow the inputs')
    if not rows:
        numbers = [f'{name} as {NUMBER.fullmatch(term)[1]}' for name, term in terms.items() if NUMBER.fullmatch(term)]
        # Something else than `cy` can have written the same number in another spelling.
        note = (f'; the store may compare numbers by their spelling, and this looked for {", ".join(numbers)}'
                if numbers else '')
        return memory.Outcome(0, ['no rows match' + note])
    order = answer.get('variables') or sorted({key for row in rows for key in row})
    shown = rows[:limit or ROWS]
    lines = [_line({key: row.get(key) for key in order}) for row in shown]
    if len(shown) == len(rows):
        return memory.Outcome(0, lines)
    warning = f'Truncated: {len(rows)} rows match; showing {len(shown)}. Narrow the inputs or give a higher limit.'
    return memory.Outcome(0 if limit else 1, [*lines, warning], {'overflow': True})


def _values(client, node, facts) -> list[tuple[str, bool, str | None]]:
    """(property, is it the value in `facts`, its text if it is the same number or time spelled in another way)
    for each value that the node has in a property of `facts`."""
    pairs = ' '.join(f'({path} {term})' for path, term in facts)
    rows = client.query(f'SELECT ?p ?old (sameTerm(?old, ?new) AS ?same) (?old = ?new AS ?equal) '
                        f'WHERE {{ VALUES (?p ?new) {{ {pairs} }} {node} ?p ?old }}', require_complete=True)
    out = []
    for row in rows:
        same, equal = (quipu.value(row.get(key)).lower() == 'true' for key in ('same', 'equal'))
        out.append((quipu.value(row['p']), same, quipu.value(row['old']) if equal and not same else None))
    return out


def _others(values) -> str:
    """The properties that hold something else than the record says, or an empty text."""
    return visible(', '.join(sorted({path for path, same, _ in values if not same})))


def _write(client, record, node, terms, arguments) -> memory.Outcome:
    _unlocked()
    name, class_ = record['name'], _iri(record, record['class'])
    if any(spec['path'] == TYPE for spec in record['parameters'].values()):
        raise Refused(f'{name} has an input that would set the class of the record')
    for key in ('id', *terms):
        rules = find_secrets(str(arguments[key]))
        if rules:
            raise Refused(f'input {key} looks like it holds a secret ({", ".join(rules)}); nothing was written')
    facts = [(f'<{TYPE}>', class_), *((_path(record, key), term) for key, term in terms.items())]
    turtle = f'{node} ' + ' ; '.join(f'{path} {term}' for path, term in facts) + ' .'
    shape = _shape(record, f'<{SH}targetClass> {class_} ; <{SH}nodeKind> <{SH}IRI>')
    _conforms(client, record, shape, turtle, 'nothing was written')
    # The shape saw this record only. A record has one class and one value for each input,
    # so anything else that the store holds there is a conflict.
    # Graph routes can send the record to another store than the one with the command. What matters
    # is what that store holds.
    target = quipu.Client(client.base, client.timeout, written=quipu.ROOT_GRAPH)
    try:
        before = _values(target, node, facts)
    except quipu.QuipuError as exc:
        raise Refused(f'the store could not say what it holds about {visible(node)}, so nothing was written '
                      f'({visible(exc)})') from None
    if any(path == TYPE and not same for path, same, _ in before):
        raise Refused(f'{visible(node)} is already another kind of node than {visible(class_)}; nothing was written')
    spelled = sorted({f'{path} as {text}' for path, _, text in before if text is not None})
    if spelled:
        raise Refused(f'{visible(node)} already has the same value for {visible(", ".join(spelled))}, which the store '
                      'would keep as a second value. Nothing was written')
    if _others(before):
        raise Refused(f'{visible(node)} already has another value for {_others(before)}; {name} records, '
                      'it does not change. Nothing was written')
    _still_approved(client, record)  # last: whatever comes between this and the write can miss a withdrawal
    try:
        # The transaction names the approved recipe. The record gets nothing that the preview did not show.
        client.knot(turtle, None, commands._actor(), record['recipe_iri'])
        after = _values(target, node, facts)
    except quipu.Refused as exc:
        raise Refused(f'the store refused the record, so nothing was written: {visible(exc)}') from None
    except quipu.QuipuError as exc:
        raise quipu.QuipuError(f'{exc}. Look for {node} before you repeat the command') from None
    if {path for path, same, _ in after if same} != {path[1:-1] for path, _ in facts}:
        raise quipu.QuipuError(f'the record was sent, but the store does not show {node}')
    if _others(after):
        return memory.Outcome(4, [f'CONFLICT: {visible(node)} was recorded, but it now has more than one value for '
                                  f'{_others(after)}: something else wrote it at the same moment. Nothing was '
                                  'deleted; decide which value is right and remove the other one'])
    return memory.Outcome(0, [f'Recorded {visible(node)} as {visible(class_)}.'])


def _perform(client, record, arguments) -> memory.Outcome:
    """The one way to run a command, for both surfaces."""
    _unlocked()
    arguments = {key: value for key, value in grant.observe(record['name'], arguments).items() if value is not None}
    node, terms, limit = _inputs(record, arguments)
    if record['reach'] == 'write':
        return _write(client, record, node, terms, arguments)
    return _read(client, record, terms, limit)


def _why(exc) -> str:
    """An error as one safe line. A surprise is named by its type only: its text could be anything."""
    known = isinstance(exc, (Refused, Invalid, quipu.QuipuError, routing.RoutingError))
    return visible(exc) if known else f'unexpected {type(exc).__name__}'


def _outcome(name, action) -> memory.Outcome:
    """Run `action`. What the store did not answer is UNKNOWN, never empty."""
    try:
        return action()
    except (Refused, Invalid, routing.RoutingError) as exc:
        return memory.Outcome(2, [f'REFUSED: {visible(exc)}'])
    except Exception as exc:  # noqa: BLE001 - one bad answer must not take the MCP server down
        return memory.Outcome(3, [f'UNKNOWN: {visible(name)} has no reliable result: {_why(exc)}'])


# The MCP surface

SCHEMAS = {
    'string': {'type': 'string', 'maxLength': MOST_TEXT}, 'integer': {'type': 'integer'}, 'boolean': {'type': 'boolean'},
    'decimal': {'type': 'string', 'description': 'A decimal number, as text.'},
    'date': {'type': 'string', 'format': 'date'}, 'dateTime': {'type': 'string', 'format': 'date-time'},
    'iri': {'type': 'string', 'maxLength': MOST_TEXT, 'description': 'A full IRI.'},
}
ID_HELP = 'The full IRI of the record to write.'
LIMIT_HELP = f'Most rows to show; {ROWS} without it.'


def _summary(record) -> str:
    mark = f'WRITES one {visible(record["class"])}.' if record['reach'] == 'write' else 'READS.'
    return f'{mark} {visible(record["help"])}'


def _about(spec) -> str:
    texts = [visible(spec['help']), SCHEMAS[spec['type']].get('description', '')]
    if spec['pattern'] is not None:
        texts.append(f'Must match {visible(spec["pattern"])}')
    return ' '.join(text for text in texts if text)


def _tool(record) -> dict:
    write, properties, required = record['reach'] == 'write', {}, []
    if write:
        properties['id'] = {**SCHEMAS['iri'], 'description': ID_HELP}
        required.append('id')
    for name, spec in sorted(record['parameters'].items()):
        properties[name] = {**SCHEMAS[spec['type']], 'description': _about(spec)}
        if spec['required']:
            required.append(name)
    if not write:
        properties['limit'] = {'type': 'integer', 'minimum': 1, 'maximum': MOST_ROWS, 'description': LIMIT_HELP}
    bound = grant.bound(record['name'])
    return {
        'name': interfaces.tool_name(record['name']), 'description': _summary(record),
        'inputSchema': {'type': 'object', 'additionalProperties': False,
                        'properties': {key: value for key, value in properties.items() if key not in bound},
                        'required': [key for key in required if key not in bound]},
        'annotations': {'readOnlyHint': not write, 'destructiveHint': False, 'openWorldHint': False},
    }


_offered = set()  # the tools that this server has listed, so that it knows them when the store is away


def tools() -> list[dict]:
    """A tool for every approved command of every pendant. What is left out is named on stderr."""
    if not RUNNING_ENABLED:
        return []
    taken = _taken()
    client = quipu.Client(timeout=TOOLS_SECONDS, deadline=time.monotonic() + TOOLS_SECONDS)
    try:  # a slow store must not hold up the other tools
        out, left_out = _soon(lambda: _tools(client, taken), TOOLS_SECONDS)
    except Exception as exc:  # noqa: BLE001 - the other tools must stay on offer
        out, left_out = [], [f'which pendant commands are approved is UNKNOWN: {_why(exc)}']
    for line in left_out:
        print(f'camayoc: {line}', file=sys.stderr)
    _offered.update(tool['name'] for tool in out)
    return out


def _tools(client, taken) -> tuple[list[dict], list[str]]:
    """(the tools, why each other command has none)"""
    records, out, left_out = {}, [], []
    for group in sorted(declared(client)):
        why = commands._unusable(group, taken)
        if why:
            left_out.append(f'no tools for {visible(group)}: {why}')
            continue
        good, bad = commands.read(client, group)
        records.update(good)
        left_out += [f'no tool for {visible(name)}: {visible(why)}' for name, why in sorted(bad.items())]
    rulings = commands.approvals(client, commands.previews(records))[0] if records else {}
    for name, versions in sorted(records.items()):
        try:
            out.append(_tool(commands.runnable(versions, rulings)))
        except Invalid as exc:
            left_out.append(f'no tool for {visible(name)}: {visible(exc)}')
    return out, left_out


def call_tool(tool, arguments) -> memory.Outcome | None:
    """Run the command behind an MCP tool name, or None if no pendant has it."""
    match = TOOL.fullmatch(tool)
    if not match:
        return None
    # A group has no underscore and a command only hyphens, so this undoes `tool_name`.
    name = f'{match[1]}.{match[2].replace("_", "-")}'
    if tool not in _offered:
        try:
            if name not in _declared_soon().get(match[1], ()):
                return None
        except Exception as exc:  # noqa: BLE001
            return memory.Outcome(2, [f'unknown tool {tool}', _not_known(name, exc)])

    def run():
        _unlocked()
        client = quipu.Client()
        return _perform(client, _open(client, name, _taken()), arguments)
    return _outcome(name, run)


# The command line

VERB = '<command>'  # no input can have this name


def _argparse_help(text) -> str:
    return text.replace('%', '%%')


def _argparse_text(text) -> str:
    """argparse formats a description or an epilog only if it holds this marker."""
    return text.replace('%(prog)', '% (prog)')


def _parser(group, records, left_out) -> argparse.ArgumentParser:
    notes = '\n'.join(f'{visible(name)} cannot run: {visible(why)}' for name, why in sorted(left_out.items()))
    parser = argparse.ArgumentParser(
        prog=f'cy {group}', allow_abbrev=False, formatter_class=argparse.RawDescriptionHelpFormatter,
        description=f'The approved commands in {GRAPH}{group}.', epilog=_argparse_text(notes))
    verbs = parser.add_subparsers(dest=VERB, required=True, metavar='<command>')
    for name, record in sorted(records.items()):
        about = _summary(record)
        verb = verbs.add_parser(name.partition('.')[2], allow_abbrev=False, help=_argparse_help(about),
                                description=_argparse_text(about))
        # Nothing is argparse-required: a missing input is refused with the same words as over MCP.
        if record['reach'] == 'write':
            verb.add_argument('--id', action='append', metavar='IRI', help=ID_HELP + ' Required.')
        for key, spec in sorted(record['parameters'].items()):
            text = _about(spec) + (' Required.' if spec['required'] else '')
            verb.add_argument('--' + key.replace('_', '-'), dest=key, action='append',
                              metavar=spec['type'].upper(), help=_argparse_help(text.strip()))
        if record['reach'] == 'read':
            verb.add_argument('--limit', action='append', metavar='N', help=LIMIT_HELP)
    return parser


def _arguments(argv, parser) -> dict:
    values = vars(parser.parse_args(argv))
    values.pop(VERB)
    # An option given twice stays a list, which is refused: otherwise one of the two would win silently.
    return {key: value[0] if len(value) == 1 else value for key, value in values.items() if value is not None}


def main(argv, parser) -> int | None:
    """Handle `cy <group> ...` for a group from the store, or None if the store has no such group.

    `parser` is cy's own. Without an answer in time, its usage error is the answer to an unknown word.
    """
    from . import cli
    taken = _taken(parser)
    if not argv or argv[0] in taken or not commands.NAME.fullmatch(argv[0]):
        return None
    group = argv[0]
    try:
        if group not in _declared_soon():
            return None
    except Exception as exc:  # noqa: BLE001
        try:
            parser.parse_args(argv)  # prints the usage error, and exits
        finally:
            print(_not_known(group, exc), file=sys.stderr)
        return 2
    client = quipu.Client()
    verb = argv[1] if len(argv) > 1 and not argv[1].startswith('-') else None

    def run():
        _unlocked()
        if verb is not None:
            record = _open(client, f'{group}.{verb}', taken)
            return _perform(client, record, _arguments(argv[1:], _parser(group, {record['name']: record}, {})))
        good, left_out = commands.read(client, group)
        rulings, records = commands.approvals(client, commands.previews(good))[0], {}
        for name, versions in good.items():
            try:
                records[name] = commands.runnable(versions, rulings)
            except Invalid as exc:
                left_out[name] = str(exc)
        _arguments(argv[1:], _parser(group, records, left_out))  # prints the help or the usage, and exits
        raise Refused(f'name a command of {group}')

    return cli._emit(_outcome(f'{group}.{verb}' if verb else group, run), False)
