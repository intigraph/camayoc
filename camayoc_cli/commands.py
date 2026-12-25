"""`cy commands`: approve the commands a store holds as facts. Nothing here runs one.

A command is a `Command` with a `Recipe` and a SHACL `parameterShape`, in the
graph `urn:camayoc:interfaces:<name>`. A pendant brings them there through
`qp import` and `qp import promote --into`. That admits the facts; it does not
make them runnable. `approve` shows each new or changed command, asks once, and
writes one `GateApproval` per command, bound to a hash of everything it showed.
It also takes the replaced recipe out of that graph: the store does not record
that a pendant went back to a recipe which is still there.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import getpass
import hashlib
import json
import os
import re
import socket
import sys

from . import definitions, memory, quipu, recipes, routing
from .secret_rules import find_secrets

GRAPH = 'urn:camayoc:interfaces:'
#: Approvals count only here, and only if `cy` wrote them in the store that holds them.
APPROVALS = 'urn:camayoc:approvals'
NAME = re.compile(r'[a-z][a-z0-9]*')
RECIPE_IRI = re.compile(r'urn:camayoc:recipe:([a-z][a-z0-9]*\.[a-z][a-z0-9-]*):[0-9a-f]{64}')
EVIDENCE = re.compile(r'sha256:([0-9a-f]{64})')
STORE_ID = re.compile(r'urn:uuid:[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')
INSTANT = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?(Z|\+00:00)')
OUTCOMES = ('approve', 'reject', 'changes')
PARAMETER = re.compile(r'[a-z][A-Za-z0-9_]*')
Q, SH, XSD = recipes.Q, 'http://www.w3.org/ns/shacl#', definitions.expand('xsd:')
TYPE = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type'
LABEL, COMMENT = definitions.expand('rdfs:label'), definitions.expand('rdfs:comment')
SOURCE, WROTE = definitions.expand('prov:wasDerivedFrom'), definitions.expand('prov:wasGeneratedBy')
AT = definitions.expand('prov:generatedAtTime')
DATATYPES = ('string', 'integer', 'decimal', 'boolean', 'date', 'dateTime')

# Every property a command may use. Anything else is refused: a constraint that
# cy does not understand must not look approved.
COMMAND = {TYPE, LABEL, COMMENT, WROTE, *(Q + n for n in (
    'commandName', 'reach', 'runsVia', 'competencyQuestion', 'governedAt', 'parameterShape'))}
RECIPE = {TYPE, LABEL, COMMENT, WROTE, SOURCE, *(Q + n for n in (
    'implementsCommand', 'reach', 'governedAt', 'bodyKind', 'recipeBody', 'recipeSha256'))}
SHAPE = {TYPE, LABEL, COMMENT, WROTE, *(SH + n for n in ('property', 'targetClass', 'nodeKind', 'message'))}
INPUT = {TYPE, LABEL, WROTE, *(SH + n for n in (
    'path', 'name', 'description', 'datatype', 'nodeKind', 'minCount', 'maxCount', 'pattern', 'order', 'message'))}


class Refused(ValueError):
    """Nothing was approved or revoked, for the reason given."""


class Invalid(ValueError):
    """One command cannot be offered, for the reason given."""


def visible(text) -> str:
    """Text that cannot move the cursor, reorder a line or hide in the preview."""
    return ''.join(c if c.isprintable() else f'<U+{ord(c):04X}>' for c in str(text))


def _digest(value) -> str:
    return hashlib.sha256(recipes.canonical(value).encode()).hexdigest()


# Reading the graph

class _Node:
    """The facts of one subject, limited to the properties cy understands."""

    def __init__(self, what, facts, allowed):
        self.what, self.facts = what, facts
        unknown = sorted(set(facts) - allowed)
        if unknown:
            raise Invalid(f'{what} uses {unknown[0]}, which cy does not support')

    def all(self, predicate) -> list[str]:
        return sorted(value for value, _ in self.facts.get(predicate, ()))

    def one(self, predicate, *, required=True, iri=False) -> str | None:
        found = self.facts.get(predicate, set())
        if not found and not required:
            return None
        if len(found) != 1:
            raise Invalid(f'{self.what} needs exactly one {predicate}, found {len(found)}')
        (value, is_iri), = found
        if is_iri != iri:
            raise Invalid(f'{self.what}: {predicate} must be {"an IRI" if iri else "a literal"}')
        return value


def _rows(client, graph, select, where):
    return client.query(f'PREFIX q: <{Q}> PREFIX sh: <{SH}> SELECT {select} FROM <{graph}> WHERE {{ {where} }}',
                        require_complete=True)


def _facts(client, graph, where, group='?s') -> dict[str, dict[str, dict]]:
    """{group: {subject: {predicate: {(value, is an IRI)}}}} for every ?s that `where` selects."""
    out = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    for row in _rows(client, graph, f'({group} AS ?group) ?s ?p ?o (isLITERAL(?o) AS ?literal)', f'{where} ?s ?p ?o .'):
        cell = {k: quipu.value(v) for k, v in row.items()}
        out[cell['group']][cell['s']][cell['p']].add((cell['o'], cell['literal'].lower() != 'true'))
    return out


def _parameters(shape, properties) -> dict[str, dict]:
    out = {}
    for facts in properties.values():
        node = _Node('an input', facts, INPUT)
        name = node.one(SH + 'name')
        if not PARAMETER.fullmatch(name) or name in out or name in ('id', 'limit', 'help'):  # cy's own
            raise Invalid(f'{name!r} is not a usable input name')
        node.what = f'input {name}'
        datatype = node.one(SH + 'datatype', required=False, iri=True)
        kind = node.one(SH + 'nodeKind', required=False, iri=True)
        if datatype is None and kind == SH + 'IRI':
            type_ = 'iri'
        elif kind is None and datatype in {XSD + d for d in DATATYPES}:
            type_ = datatype[len(XSD):]
        else:
            raise Invalid(f'input {name} needs sh:nodeKind sh:IRI or a datatype of {", ".join(DATATYPES)}')
        minimum = node.one(SH + 'minCount', required=False) or '0'
        if node.one(SH + 'maxCount', required=False) != '1' or minimum not in ('0', '1'):
            raise Invalid(f'input {name} needs sh:maxCount 1; several values are not supported')
        out[name] = {'type': type_, 'required': minimum == '1', 'path': node.one(SH + 'path', iri=True),
                     'help': node.one(SH + 'description', required=False) or '',
                     'pattern': node.one(SH + 'pattern', required=False)}
    if len(shape.all(SH + 'property')) != len(properties):
        raise Invalid('an input of the parameterShape has no facts in this graph')
    return out


def _record(store, name, iri, command, recipe_iri, recipe, shape, properties) -> dict:
    """One command with one recipe, reduced to what is shown, hashed and later run."""
    reach = command.one(Q + 'reach')
    if command.one(Q + 'runsVia') != 'quipu' or reach not in ('read', 'write'):
        raise Invalid('it runs outside Quipu, which is not supported here')
    if reach == 'write' and 'tool_layer' not in command.all(Q + 'governedAt'):
        raise Invalid('it writes and is not governedAt tool_layer')
    if recipe.one(Q + 'reach') != reach or recipe.all(Q + 'governedAt') != command.all(Q + 'governedAt'):
        raise Invalid('its recipe declares another reach or enforcement point')
    kind, text = recipe.one(Q + 'bodyKind'), recipe.one(Q + 'recipeBody')
    try:
        body = json.loads(text)
    except ValueError:
        raise Invalid('its recipe body is not JSON') from None
    sha = recipes.digest(kind, body)
    # The store does not compare the hash with the body, so this is the check.
    if (recipe.one(Q + 'recipeSha256') != sha or text != recipes.canonical(body)
            or recipe_iri != recipes.identify(name, sha)):
        raise Invalid('its recipe hash does not match its recipe')
    operation = {'read': 'query', 'write': 'record'}[reach]
    if kind != 'sparql' or not isinstance(body, dict) or set(body) != {operation} or not isinstance(body[operation], str):
        raise Invalid(f'its recipe must be sparql with one "{operation}"')
    parameters, class_ = _parameters(shape, properties) if shape else {}, None
    if reach == 'read':
        if recipes.NAME.fullmatch(body['query']):
            raise Invalid('its recipe names a stored query, whose text the hash does not cover; put the query in it')
        from . import pendant_commands
        pendant_commands.fill(body['query'], {}, parameters)
    else:
        if shape is None or body['record'] != command.one(Q + 'parameterShape', iri=True):
            raise Invalid('a write must record its own parameterShape')
        if shape.one(SH + 'nodeKind', iri=True) != SH + 'IRI':
            raise Invalid('the parameterShape of a write needs sh:nodeKind sh:IRI')
        class_ = shape.one(SH + 'targetClass', iri=True)
    record = {
        'name': name, 'command': iri, 'reach': reach, 'help': command.one(COMMENT),
        'questions': command.all(Q + 'competencyQuestion'), 'parameters': parameters, 'class': class_,
        'recipe': {'kind': kind, 'body': body, 'sha256': sha}, 'sources': recipe.all(SOURCE),
    }
    if not record['questions']:
        raise Invalid('it answers no competency question')
    for value in _strings(record):
        rules = find_secrets(value)
        if rules:
            raise Invalid(f'it looks like it holds a secret ({", ".join(rules)})')
    # The store is part of the evidence: a ruling made in another store, such as one
    # that a pendant carries, matches nothing here.
    return {**record, 'evidence': _digest({**record, 'store': store}), 'recipe_iri': recipe_iri}


def _strings(value):
    if isinstance(value, dict):
        for child in value.values():
            yield from _strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _strings(child)
    elif isinstance(value, str):
        yield value


def _store_id(client) -> str:
    store = client._request('/stats').get('store_id')
    if not isinstance(store, str) or not STORE_ID.fullmatch(store):
        raise Refused('the store does not report a usable store_id, which an approval is bound to; '
                      'quipu 0.19.11 or newer is needed')
    return store


def read(client, domain) -> tuple[dict[str, dict], dict[str, str]]:
    """({command: {recipe IRI: its record, or why it does not fit}}, {command: why no recipe fits})."""
    graph, store = GRAPH + domain, _store_id(client)
    commands = _facts(client, graph, '?s a q:Command .')
    plans = _facts(client, graph, '?s q:implementsCommand ?c .', '?c')
    shapes = _facts(client, graph, '?c q:parameterShape ?s .', '?c')
    properties = _facts(client, graph, '?c q:parameterShape ?n . ?n sh:property ?s .', '?c')
    good, bad = {}, {}
    for iri, group in commands.items():
        name = iri
        try:
            command = _Node('the command', group[iri], COMMAND)
            name = command.one(Q + 'commandName')
            if not re.fullmatch(domain + r'\.[a-z][a-z0-9-]*', name) or iri != 'urn:camayoc:command:' + name:
                raise Invalid(f'it does not belong to {domain}, and a name counts only in its own graph')
            if len(command.all(Q + 'parameterShape')) > 1:
                raise Invalid('it has more than one parameterShape')
            shape = None
            if command.all(Q + 'parameterShape'):
                facts = shapes.get(iri)
                if not facts:
                    raise Invalid('its parameterShape has no facts in this graph')
                shape = _Node('the parameterShape', next(iter(facts.values())), SHAPE)
            if not plans.get(iri):
                raise Invalid('it has no recipe')
            versions = {}
            for plan, facts in sorted(plans[iri].items()):
                try:
                    versions[plan] = _record(store, name, iri, command, plan, _Node('the recipe', facts, RECIPE),
                                             shape, properties.get(iri, {}))
                except Invalid as exc:  # such as the recipe that an update replaced
                    versions[plan] = str(exc)
            if all(isinstance(version, str) for version in versions.values()):
                raise Invalid(next(iter(versions.values())))
            good[name] = versions
        except Invalid as exc:
            bad[name] = str(exc)
    # Whatever else is wrong with a second claimant, the name does not say which of them is meant.
    claims = Counter(name for iri, group in commands.items() for name, _ in group[iri].get(Q + 'commandName', ()))
    for name, count in claims.items():
        if count > 1:
            good.pop(name, None)
            bad[name] = f'{count} commands in {graph} claim this name, so none of them counts'
    return good, bad


def previews(records) -> set[tuple[str, str]]:
    """The (recipe IRI, evidence hash) of every version in `records`: what an approval of them names."""
    return {(version['recipe_iri'], version['evidence']) for versions in records.values()
            for version in versions.values() if isinstance(version, dict)}


# Approvals

OLD_SOURCE = 'cy commands'  # what the first version of `cy commands` wrote, without the store ID
UNREADABLE = 'its history cannot be read, does not count'


def _written_by(store) -> str:
    """The transaction source of a ruling that `cy` writes in this store."""
    return f'cy commands in {store}'


def _origin(client, store, subject, by) -> tuple[str | None, str | None]:
    """(the source if `cy` gave the ruling in this store, why the ruling does not count).

    Its facts prove nothing, because a pendant can carry any fact. The transaction
    that wrote them does. A promoted fact always has the source `share-promotion:...`.
    A pendant that is a database brings its own transactions, whose source can be
    anything, but Quipu keeps the declaration of the writing request only for a
    write that this store took itself. A change-set file can name a source, but not
    an actor, and `cy` always sends the one it also writes as `by`.
    """
    try:
        history = client._request('/entity_history', {
            'iri': subject, 'graph': APPROVALS, 'source_store_id': store})['history']
        writes = {(entry['qualified_tx']['local_tx'], entry['op'], entry['transaction']['source'],
                   entry['transaction']['actor'], entry['provenance']['state'] == 'observed') for entry in history}
    except quipu.Unreachable:
        raise
    except (quipu.QuipuError, KeyError, TypeError):
        return None, UNREADABLE
    ours = (_written_by(store), OLD_SOURCE)
    own = [write for write in writes if write[2] in ours and write[4]]
    if own:  # one write and nothing since, or else it no longer says what `cy` wrote
        if len(writes) != 1 or own[0][1] != 'assert':
            return None, 'changed after `cy` wrote it, does not count'
        if own[0][3] != by:
            return None, 'not written by the one it names as approver, does not count'
        return own[0][2], None
    if any(str(source).startswith('share-promotion:') or source in ours for _, _, source, _, _ in writes):
        return None, 'came with a pendant, does not count'
    return None, 'not written by `cy commands` in this store, does not count'


def approvals(client, only=None) -> tuple[dict[tuple[str, str], dict], dict[str, str],
                                          dict[tuple[str, str], list[dict]]]:
    """({(recipe IRI, evidence hash): its latest ruling}, {subject: why it does not count},
    {(recipe IRI, evidence hash): every approval that a withdrawal must take back}).

    Anyone who can write to the store can write here, so every value is untrusted
    text: a ruling counts only if it is exactly of the form `_rule` writes and if
    `_rule` wrote it in this store. Two rulings at one instant count as not approved.
    What stands in doubt never helps a command: an approval by the first version of
    `cy commands` does not count, its rejection does, and so does a rejection whose
    history cannot be read. A withdrawal takes back both kinds of approval too.

    One query reads all rulings. The history of a ruling is a read of its own, because
    the one route that has them all (`/changes`) walks the whole log of the store. So
    `only`, a set of `previews`, leaves out what cannot matter to the caller.
    """
    aegis, store = memory.ns(), _store_id(client)
    fields = {'recipe': SOURCE, 'hash': aegis + 'evidenceHash', 'outcome': aegis + 'outcome',
              'by': aegis + 'by', 'at': AT}
    optional = ' '.join(f'OPTIONAL {{ ?s <{predicate}> ?{field} }}' for field, predicate in fields.items())
    rows = defaultdict(list)
    for row in _rows(client, APPROVALS, f'?s {" ".join("?" + f for f in fields)} (isIRI(?recipe) AS ?iri)',
                     f'?s a <{aegis}GateApproval> . {optional}'):
        cell = {k: quipu.value(v) for k, v in row.items()}
        rows[cell['s']].append(cell)
    out, ignored, standing = {}, {}, defaultdict(list)
    for subject, cells in sorted(rows.items()):
        try:
            if len(cells) != 1:
                raise Invalid('a property has several values')
            ruling, = cells
            missing = [field for field in fields if not ruling.get(field)]
            if missing:
                raise Invalid(f'it has no {fields[missing[0]]}')
            recipe = RECIPE_IRI.fullmatch(ruling['recipe'])
            if not recipe or ruling['iri'].lower() != 'true':
                raise Invalid('it does not name a recipe IRI')
            evidence = EVIDENCE.fullmatch(ruling['hash'])
            if not evidence:
                raise Invalid('its evidenceHash is not a sha256')
            if ruling['outcome'] not in OUTCOMES:
                raise Invalid('its outcome is unknown')
            if only is not None and (ruling['recipe'], evidence[1]) not in only:
                continue
            at = _instant(ruling['at'])
        except Invalid as exc:
            ignored[subject] = f'not approved, malformed: {exc}'
            continue
        source, foreign = _origin(client, store, subject, ruling['by'])
        about, approves = (ruling['recipe'], evidence[1]), ruling['outcome'] == 'approve'
        ruling = {**ruling, 'name': recipe[1], 'instant': at, 'key': (at, not approves)}
        if approves and (source or foreign == UNREADABLE):
            standing[about].append(ruling)
        if approves and source == OLD_SOURCE:
            foreign = 'given with an earlier version of cy, does not count; approve the command again'
        elif not approves and foreign == UNREADABLE:
            foreign = None
            ignored[subject] = 'its history cannot be read; what it rejects stays not approved'
        if foreign:
            ignored[subject] = foreign
        elif about not in out or ruling['key'] > out[about]['key']:
            out[about] = ruling
    return out, ignored, standing


def _instant(text) -> datetime:
    try:
        if INSTANT.fullmatch(text):
            return datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:  # such as month 13
        pass
    raise Invalid('its time is not a UTC timestamp')


def _after(instant) -> datetime:
    try:
        return instant + timedelta(microseconds=1)
    except OverflowError:  # the last instant there is; at one instant, a rejection wins
        return instant


def _about(ruling) -> tuple[str, str]:
    return ruling['recipe'], EVIDENCE.fullmatch(ruling['hash'])[1]


def _login() -> str:
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_name  # the account, not $LOGNAME
    except (ImportError, KeyError):
        return getpass.getuser()


def _actor() -> str:
    return f'{_login()}@{socket.gethostname()}'


def _rule(client, rulings, gone=(), known=()) -> None:
    """Write (recipe IRI, evidence, outcome) rulings, retract the `gone` approvals, then read back.

    The latest ruling counts. The clock that dated an earlier one may have been ahead of
    this one, so a ruling is never dated before the `known` ones about the same preview.

    An approval that is withdrawn does not stay beside its rejection: a pendant
    promoted here can change or remove a rejection, and the approval would count again.
    The rejection comes first, so a withdrawal that stops half way leaves nothing approved.
    """
    for recipe, evidence, outcome in rulings:  # the one place where these values enter Turtle
        if not (RECIPE_IRI.fullmatch(recipe) and EVIDENCE.fullmatch('sha256:' + evidence) and outcome in OUTCOMES):
            raise Refused('a ruling is malformed; nothing was written')
    aegis, by = memory.ns(), _actor()
    now, turtle = datetime.now(timezone.utc), ''
    for n, (recipe, evidence, outcome) in enumerate(rulings):
        moment = max([now, *(_after(ruling['instant']) for ruling in known if _about(ruling) == (recipe, evidence))])
        # Without trailing zeros, as SPARQL writes it: a retraction would miss any other spelling.
        at = moment.strftime('%Y-%m-%dT%H:%M:%S.%f').rstrip('0').rstrip('.') + 'Z'
        turtle += (
            f'<urn:camayoc:approval:{evidence}:{re.sub("[^0-9]", "", at)}-{n}> a <{aegis}GateApproval> ; '
            f'<{LABEL}> {memory.lit(outcome + " " + RECIPE_IRI.fullmatch(recipe)[1])} ; '
            f'<{aegis}outcome> "{outcome}" ; <{aegis}by> {memory.lit(by)} ; <{aegis}evidenceHash> "sha256:{evidence}" ; '
            f'<{SOURCE}> <{recipe}> ; <{AT}> "{at}"^^<{XSD}dateTime> .\n')
    source = _written_by(_store_id(client))
    if rulings:
        client._request('/graph/create', {'graph': APPROVALS})  # keeps an existing graph
        try:
            client.knot(turtle, APPROVALS, by, source)
        except quipu.Refused as exc:
            raise Refused(f'the store refused the ruling; are Quipu\'s governance shapes loaded? {exc}') from None
    failed = None
    for approval in gone:  # one by one, so that one failure leaves as little as possible
        try:
            client.delete_subjects([approval['s']], APPROVALS, by, source)
        except quipu.QuipuError as exc:
            failed = exc
    try:
        now, _, standing = approvals(client)
    except quipu.QuipuError as exc:
        if not gone:
            raise
        raise Refused(f'cannot read whether every approval is withdrawn; run it again. {failed or exc}') from None
    # Also one that somebody gave for the same preview in the meantime.
    left = [ruling for about in {_about(approval) for approval in gone} for ruling in standing.get(about, ())]
    if left:
        raise Refused('not finished, these approvals are still in the store: '
                      + ', '.join(sorted(f'{r["name"]} by {visible(r["by"])}' for r in left))
                      + '; run it again to withdraw them' + (f'. {failed}' if failed else ''))
    if any(now.get((recipe, evidence), {}).get('outcome') != outcome for recipe, evidence, outcome in rulings):
        raise Refused('the ruling was sent, but the store does not show it as the latest one')


def _withdraw(client, rulings, withdrawn, accepted=()) -> None:
    """Reject and retract the `withdrawn` approvals, and approve the `accepted` (recipe IRI, evidence)."""
    gone = [approval for found in withdrawn.values() for approval in found]

    def rejected(about) -> bool:
        """There is a rejection already, and none of the approvals is dated after it."""
        last = rulings.get(about)
        return bool(last) and last['outcome'] == 'reject' and all(last['instant'] >= r['instant'] for r in withdrawn[about])
    _rule(client, [*((*about, 'reject') for about in withdrawn if not rejected(about)),
                   *((*about, 'approve') for about in accepted)], gone, [*rulings.values(), *gone])


def _approved(record, rulings) -> bool:
    return rulings.get((record['recipe_iri'], record['evidence']), {}).get('outcome') == 'approve'


def runnable(versions, rulings) -> dict:
    """The one version of a command, if it is approved. Otherwise Invalid, with the reason.

    While a replaced recipe is still in the graph, nothing says which one the pendant
    has now, so neither counts until `approve` has asked.
    """
    if len(versions) != 1:
        raise Invalid(f'not approved; the store holds {len(versions)} recipes for it')
    record, = versions.values()
    if not _approved(record, rulings):
        raise Invalid('not approved')
    return record


def waiting(name, versions, rulings) -> tuple[dict, str, list[str]] | None:
    """(the version to ask about, why, the recipes it replaces), or None when the approved one is current.

    `approve` leaves one recipe in the graph. So beside the recipe of the last ruling,
    the other one came later, also when it is an earlier recipe that is back.
    """
    last = {}
    for (recipe, _), ruling in rulings.items():
        if recipe in versions:
            key = (ruling['instant'], ruling['outcome'] == 'approve')
            last[recipe] = max(key, last.get(recipe, key))
    replaced = []
    if len(versions) > 1:
        replaced = [recipe for recipe in last if last[recipe] == max(last.values())]
        if len(replaced) != 1 or len(versions) != 2:
            raise Invalid(f'{len(versions)} recipes to choose from; delete the ones that the pendant no longer has '
                          f'from {GRAPH}{name.partition(".")[0]}')
    recipe, = set(versions) - set(replaced)
    offer = versions[recipe]
    if isinstance(offer, str):
        raise Invalid(offer)
    if not replaced and _approved(offer, rulings):
        return None
    if replaced and recipe in last:
        why = 'changed back to an earlier recipe'
    elif (recipe, offer['evidence']) in rulings:
        why = 'approved before, then revoked'
    else:
        why = 'changed' if any(r['name'] == name for r in rulings.values()) else 'new'
    return offer, why, replaced


# The three actions

def _describe(record, why, replaced) -> list[str]:
    lines = ['', f'{record["name"]}  {"WRITES" if record["reach"] == "write" else "READS"}  ({why})',
             '  help:', f'  | {visible(record["help"])}',
             f'  from: {visible(", ".join(record["sources"])) or "unknown"}']
    if record['reach'] == 'write':
        lines.append(f'  writes: one {visible(record["class"])}, named by the input id, in the default graph')
    for name, spec in sorted(record['parameters'].items()):
        detail = spec['type'] + ('' if spec['required'] else ', optional')
        if spec['pattern'] is not None:
            detail += f', matching {visible(spec["pattern"])}'
        if record['reach'] == 'write':
            detail += f', written as {visible(spec["path"])}'
        lines.append(f'  input {name}: {detail}' + (f'. {visible(spec["help"])}' if spec['help'] else ''))
    if record['reach'] == 'read':
        # Every line of foreign text carries the bar, so it cannot pass for a line of the preview.
        lines += ['  query:'] + [f'  | {visible(line)}' for line in record['recipe']['body']['query'].split('\n')]
    lines.append(f'  recipe: sha256:{record["recipe"]["sha256"]}')
    return lines + [f'  replaces, and deletes from the graph: sha256:{old.rpartition(":")[2]}' for old in replaced]


def _has_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _confirmed(question) -> bool:
    try:
        return input(question).strip().lower() in ('y', 'yes')
    except EOFError:
        return False


def _unusable(domain, taken) -> str | None:
    if not NAME.fullmatch(domain):
        return f'{visible(domain)!r} is not a usable name: use lowercase letters and digits, letter first'
    if domain in taken:
        return f'`cy {domain}` already exists, so commands under that name cannot be used'
    return None


def _check(domain, taken):
    why = _unusable(domain, taken)
    if why:
        raise Refused(why)
    home = quipu.server()
    if routing.destination(home, '/knot', {'graph': APPROVALS})[0] != home:
        raise Refused(f'the graph routes send {APPROVALS} to another store; an approval counts only in the store '
                      'that holds the commands')


def approve(domain, *, accept=None, taken=()) -> int:
    _check(domain, taken)
    client = quipu.Client()
    records, bad = read(client, domain)
    rulings, _, standing = approvals(client)
    offered, same = {}, []
    for name, found in records.items():
        try:
            offer = waiting(name, found, rulings)
        except Invalid as exc:
            bad[name] = str(exc)
            continue
        if offer:
            offered[name] = offer
        else:
            same.append(name)
    if bad:
        raise Refused('; '.join(f'{visible(name)}: {visible(why)}' for name, why in sorted(bad.items())))
    if not records:
        raise Refused(f'the store holds no commands for {domain}; promote the pendant with '
                      f'`qp import promote <share-id> --into {GRAPH}{domain}`')
    print(f'Store:    {visible(client.base)}')
    writes_to, _ = routing.destination(client.base, '/knot', {'graph': quipu.ROOT_GRAPH})
    if writes_to != client.base:
        print(f'          writes go to {visible(writes_to)}')
    print(f'Commands: {GRAPH}{domain}')
    for name in sorted(offered):
        print('\n'.join(_describe(*offered[name])))
    print()
    if same:
        print(f'Already approved: {", ".join(sorted(same))}')
    accepted = [(r['recipe_iri'], r['evidence']) for r, _, _ in offered.values()]
    # What gives way: the other versions of what is offered, and what a stopped run rejected but did not retract.
    withdrawn = {about: found for about, found in standing.items() if about not in accepted
                 and found[0]['name'].partition('.')[0] == domain
                 and (found[0]['name'] in offered or rulings.get(about, {}).get('outcome') == 'reject')}
    if not offered:
        if withdrawn:
            _withdraw(client, rulings, withdrawn)
            print('Finished withdrawing earlier approvals that were already rejected.')
        print('Nothing new to approve.')
        return 0
    digest = 'sha256:' + _digest({'store': client.base, 'writes_to': writes_to,
                                  'commands': {name: [r['evidence'], why, old] for name, (r, why, old) in offered.items()}})
    print('An approval applies to everyone who uses this store.')
    print(f'Digest:   {digest}')
    if accept is not None:
        if accept != digest:
            raise Refused('--accept does not match this preview; read it again before accepting')
    elif not _has_terminal():
        raise Refused(f'no terminal to ask on; to approve what is shown, repeat with --accept {digest}')
    elif not _confirmed(f'Approve {len(offered)} command(s) under "{domain}"? [y/N] '):
        print('Nothing approved. What is shown above cannot run.')
        return 1
    # First the recipes that give way, then the rulings: if the second write fails, nothing is approved.
    gone = [old for _, _, replaced in offered.values() for old in replaced]
    if gone:
        client.delete_subjects(gone, GRAPH + domain, _actor(), 'cy commands')
    _withdraw(client, rulings, withdrawn, accepted)
    print(f'Approved {len(offered)} command(s). This applies to everyone who uses this store.')
    print(f'`cy {domain} --help` shows how to run them; `cy mcp` offers them as tools.')
    return 0


def _names(client, domain) -> list[str]:
    """The commands in a graph that is not read any further. Its name may be anything, so it is only compared."""
    rows = client.query(f'SELECT DISTINCT ?g ?c ?name WHERE {{ GRAPH ?g {{ ?c a <{Q}Command> '
                        f'OPTIONAL {{ ?c <{Q}commandName> ?name }} }} FILTER(STRSTARTS(STR(?g), "{GRAPH}")) }}',
                        require_complete=True)
    return sorted({quipu.value(r.get('name')) or quipu.value(r['c']) for r in rows
                   if quipu.value(r['g']) == GRAPH + domain})


def listing(taken=()) -> int:
    client = quipu.Client()
    graphs = client.query(f'SELECT DISTINCT ?g WHERE {{ GRAPH ?g {{ ?c a <{Q}Command> }} '
                          f'FILTER(STRSTARTS(STR(?g), "{GRAPH}")) }}', require_complete=True)
    domains = sorted(quipu.value(row['g'])[len(GRAPH):] for row in graphs)
    (rulings, ignored, _), found = approvals(client), False
    for domain in domains:
        why = _unusable(domain, taken)
        if why:  # `cy brief` and the like have their own declaration
            found = True
            for name in _names(client, domain):
                print(f'{visible(name)}  skipped: {why}')
            continue
        records, bad = read(client, domain)
        for name, versions in sorted(records.items()):
            found = True
            shown = next(v for v in versions.values() if not isinstance(v, str))
            try:
                offer = waiting(name, versions, rulings)
                if offer:
                    shown, state = offer[0], f'not approved ({offer[1]})'
                else:
                    shown = runnable(versions, rulings)
                    ruling = rulings[shown['recipe_iri'], shown['evidence']]
                    state = f'approved by {ruling["by"]} at {ruling["at"]}'
            except Invalid as exc:
                state = f'not approved; {exc}'
            print(f'{name}  {"WRITES" if shown["reach"] == "write" else "READS"}  {visible(state)}')
            print(f'  | {visible(shown["help"])}')
        for name, why in sorted(bad.items()):
            found = True
            print(f'{visible(name)}  cannot be used: {visible(why)}')
    for subject, why in ignored.items():
        found = True
        print(f'{visible(subject)}  {why}')
    if not found:
        print('The store holds no commands that need an approval.')
    return 0


def revoke(domain) -> int:
    """Withdraw every approval under a name, whoever gave it, also one that a stopped run left."""
    _check(domain, ())
    client = quipu.Client()
    rulings, _, standing = approvals(client)
    current = {about: found for about, found in standing.items() if found[0]['name'].partition('.')[0] == domain}
    if not current:
        raise Refused(f'no command of {domain} is approved')
    _withdraw(client, rulings, current)
    names = {found[0]['name'] for found in current.values()}
    print(f'Revoked {len(names)} command(s) of {domain}. This applies to everyone who uses this store.')
    return 0


def add_parser(sub) -> None:
    parser = sub.add_parser(
        'commands', help='approve, list or revoke the commands a store holds',
        description='Approve, list or revoke the commands a store holds. An approval is a record, not a barrier: '
                    'a client with write access to the store can imitate it.')
    # The live table of `cy` commands: it is complete by the time a call reads it.
    parser.set_defaults(taken=sub.choices)
    actions = parser.add_subparsers(dest='commands_action', required=True, metavar='<action>')
    on = actions.add_parser('approve', help='show the new and changed commands under a name and approve them once')
    on.add_argument('name', help='the part of the command names before the dot')
    on.add_argument('--accept', metavar='DIGEST', help='approve without a terminal; DIGEST is printed by the preview')
    actions.add_parser('list', help='list the commands in the store and who approved them')
    off = actions.add_parser('revoke', help='withdraw the approval of every command under a name')
    off.add_argument('name')


def main(args) -> int:
    try:
        if args.commands_action == 'approve':
            return approve(args.name, accept=args.accept, taken=args.taken)
        if args.commands_action == 'list':
            return listing(args.taken)
        return revoke(args.name)
    except (Refused, routing.RoutingError) as exc:
        sys.stdout.flush()
        print(f'REFUSED: {visible(exc)}', file=sys.stderr)
        return 2
    except quipu.QuipuError as exc:
        sys.stdout.flush()
        print(f'camayoc: {visible(exc)}', file=sys.stderr)
        return 3
