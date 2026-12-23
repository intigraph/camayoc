"""Finished Shuttle runs, using the memory writer's governed Quipu client.

Unlike memory rulings these are stable producer identities, never timestamped
memory versions. Metadata uses schema PropertyValue rather than local vocabulary.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re

from . import memory, planes, quipu, shuttle_vocabulary as vocabulary
from .secret_rules import refusals

SCHEMA = 'https://schema.org/'
PROV = 'http://www.w3.org/ns/prov#'
FIELDS = ('run_id', 'job_kind', 'agent_type', 'workflow', 'workflow_version',
          'item', 'repo', 'head_sha', 'verdict', 'turns', 'duration',
          'shuttle_digest', 'started_at', 'state')


def add_parser(sub):
    parser = sub.add_parser('workflow-run', help='record one finished Shuttle run')
    for field in FIELDS:
        parser.add_argument('--' + field.replace('_', '-'), required=True)
    parser.add_argument('--definition-digest', help='pinned definition digest (64 lowercase hex digits)')
    parser.add_argument('--pinned-start', help='original Shuttle start JSON, required with --definition-digest')
    parser.add_argument('--dry-run', action='store_true', help='print triples; write nothing')
    parser.add_argument('--json', action='store_true')


def _pinned_start(raw, values, run_id):
    """Preserve Shuttle's signed start, including its initial (not final) state."""
    if not isinstance(raw, str):
        raise ValueError('--definition-digest requires --pinned-start JSON')
    try:
        start = json.loads(raw)
        payload = json.dumps(start, sort_keys=True, ensure_ascii=True, allow_nan=False)
    except (ValueError, RecursionError):
        raise ValueError('invalid --pinned-start JSON') from None
    if not isinstance(start, dict) or len(payload) > 131072:
        raise ValueError('--pinned-start must be an object of at most 131072 serialized characters')
    expected = dict(type='start', run=run_id, at=values['started_at'],
                    definition=values['workflow'], definition_version=values['workflow_version'],
                    definition_digest=values['definition_digest'])
    if any(start.get(k) != v for k, v in expected.items()):
        raise ValueError('--pinned-start does not match the run or definition')
    signature = start.get('signature')
    if not isinstance(signature, str) or not re.fullmatch(r'[0-9a-f]{128}', signature):
        raise ValueError('--pinned-start requires a 128-character lowercase hex signature')
    if not all(isinstance(start.get(k), str) and start[k].strip() for k in ('agent', 'state')):
        raise ValueError('--pinned-start requires the starting agent and state')
    if refusals({'pinned_start': json.dumps(start, ensure_ascii=False)}):
        raise ValueError('--pinned-start looks like it contains a secret')
    return payload, signature


def record(args: dict, *, dry_run=False, client=None, env=None) -> memory.Outcome:
    """Record a finished run; retries and Shuttle export share its exact subject.

    The caller supplies the actual start instant and export digest. This function
    neither creates graphs nor loads vocabulary, and preserves every gate refusal.
    Unreachable writes remain unconfirmed and are never reported as recorded.
    """
    try:
        if any(args.get(key) is None for key in FIELDS):
            raise ValueError('all workflow-run fields are required')
        values = {key: str(args[key]) for key in FIELDS}
        if args.get('definition_digest') is not None:
            values['definition_digest'] = str(args['definition_digest'])
        if any(not value.strip() or memory._CONTROL.search(value) for value in values.values()):
            raise ValueError('all fields must be nonempty and contain no control characters')
        problems = refusals(values)
        if problems:
            return memory.Outcome(2, problems)
        run = values['run_id']
        entity_ns = (os.environ if env is None else env).get('SHUTTLE_ENTITY_NS', 'urn:shuttle:')
        memory.iri_ref(entity_ns + 'workflow:' + values['workflow'])
        if not re.fullmatch(re.escape(entity_ns) + r'run:[A-Za-z0-9._~-]+', run):
            raise ValueError('--run-id must use SHUTTLE_ENTITY_NS followed by run:<id>')
        definition = entity_ns + 'workflow:' + values['workflow']
        pinned = None
        if 'definition_digest' in values:
            if not re.fullmatch(r'[0-9a-f]{64}', values['definition_digest']):
                raise ValueError('--definition-digest must be 64 lowercase hex digits')
            # Shuttle definitions.content_address is independent of entity_ns.
            definition = 'urn:shuttle:definition:sha256:' + values['definition_digest']
            pinned = _pinned_start(args.get('pinned_start'), values, run.removeprefix(entity_ns + 'run:'))
        elif args.get('pinned_start') is not None:
            raise ValueError('--pinned-start requires --definition-digest')
        for name in ('job_kind', 'workflow', 'workflow_version', 'verdict', 'state'):
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._~-]*', values[name]):
                raise ValueError('--' + name.replace('_', '-') + ' must be a name')
        if values['verdict'] in ('open', 'pending', 'running', 'in_progress'):
            raise ValueError('--verdict must describe a finished run')
        values['item'] = memory.to_iri(values['item'])
        for key in ('agent_type', 'item'):
            # The jobs pack uses the st: scheme. Admit only its exact
            # recruitment identities, paired with the recorded job kind.
            if (key == 'agent_type' and values[key] == 'st:' + values['job_kind']
                    and values['job_kind'] in ('task', 'review', 'merge', 'triage')):
                continue
            if not memory._IRI.fullmatch(values[key]):
                raise ValueError('--' + key.replace('_', '-') + ' must be an absolute IRI')
        if not re.fullmatch(r'[0-9a-fA-F]{40}|[0-9a-fA-F]{64}', values['head_sha']):
            raise ValueError('--head-sha must be a full commit SHA')
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', values['shuttle_digest']):
            raise ValueError('--shuttle-digest must be sha256:<64 lowercase hex digits>')
        if not re.fullmatch(r'\d+', values['turns']):
            raise ValueError('--turns must be a nonnegative integer')
        if not re.fullmatch(r'\d+(?:\.\d+)?', values['duration']):
            raise ValueError('--duration must be nonnegative seconds')
        if not re.match(r'^\d{4}-\d{2}-\d{2}T', values['started_at']):
            raise ValueError('--started-at must be an ISO timestamp')
        start = dt.datetime.fromisoformat(values['started_at'].replace('Z', '+00:00'))
        if start.tzinfo is None:
            raise ValueError('--started-at needs a timezone')
        graph = planes.plane_ns().replace('/plane/', '/window/') + 'shuttle/runs/' + values['started_at'][:7]
        memory.iri_ref(graph)
        a = memory.ns()
        core = vocabulary.CORE
        run_type = vocabulary.QUIPU + 'WorkflowRun'
        iri, lit = memory.iri_ref, memory.lit
        props = [f'a {iri(run_type)}',
                 f'{iri(core + "runOf")} {iri(definition)}',
                 f'{iri(core + "createdAt")} {lit(values["started_at"])}',
                 f'{iri(core + "currentState")} {lit(values["state"])}',
                 f'{iri(a + "outcome")} {lit(values["verdict"])}',
                 f'{iri(a + "evidenceHash")} {lit(values["shuttle_digest"])}',
                 f'{iri(a + "recordedBy")} {lit(memory.agent_name(env))}',
                 f'{iri("http://purl.org/dc/terms/conformsTo")} {iri(values["agent_type"])}',
                 f'{iri("http://purl.org/dc/terms/references")} {iri(values["item"])}',
                 f'{iri(SCHEMA + "codeRepository")} {lit(values["repo"])}']
        props.append(f'{iri(core + "sourceKind")} "observed"')
        if pinned:
            payload, signature = pinned
            props.append(f'{iri("http://www.w3.org/1999/02/22-rdf-syntax-ns#value")} {lit(payload)}')
            props.append(f'{iri(core + "signature")} {lit(signature)}')
        session = memory.session_iri(env)
        if session:
            props.append(f'{iri(PROV + "wasDerivedFrom")} {iri(session)}')
        # Deterministic skolem identities keep repeat writes byte-identical.
        metadata = []
        for key, datatype in (('job_kind', 'string'), ('workflow', 'string'), ('workflow_version', 'string'),
                              ('head_sha', 'string'), ('turns', 'integer'), ('duration', 'decimal')):
            node = run + '/metadata/' + key
            props.append(f'{iri(SCHEMA + "additionalProperty")} {iri(node)}')
            value = values[key]
            if datatype == 'integer':
                value = str(int(value))
            metadata.append(f'{iri(node)} a {iri(SCHEMA + "PropertyValue")} ; '
                            f'{iri(SCHEMA + "propertyID")} {lit(key)} ; '
                            f'{iri(SCHEMA + "value")} {lit(value)}^^'
                            f'{iri("http://www.w3.org/2001/XMLSchema#" + datatype)} .')
        turtle = iri(run) + '\n    ' + ' ;\n    '.join(props) + ' .\n' + '\n'.join(metadata) + '\n'
        data = dict(iri=run, graph=graph)
        if dry_run:
            return memory.Outcome(0, [turtle.rstrip(), '# would write to ' + graph],
                                  dict(data, status='dry-run', turtle=turtle))
        client = client or quipu.Client(provenance_env=env)
        result = client.knot(turtle, graph, memory.agent_name(env), 'camayoc:cy record workflow-run')
        status = 'unchanged' if result.get('outcome') == 'unchanged' else 'recorded'
        return memory.Outcome(0, [status + ' workflow-run ' + run], dict(data, status=status))
    except (KeyError, ValueError, memory.BadInput) as exc:
        return memory.Outcome(2, ['Not recorded: ' + str(exc)])
    except quipu.Refused as exc:
        return memory.Outcome(2, list(exc.messages))
