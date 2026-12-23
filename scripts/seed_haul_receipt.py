"""Read a finish receipt from one complete, offline Seeds board snapshot."""
import json

from rdflib import Literal, Namespace, URIRef, XSD

from seed_work_items import SCHEMA, SEEDS, instant, item_iri

schema = Namespace(SCHEMA)
seeds = Namespace(SEEDS)


def _text(value, datatype=XSD.string):
    if (not isinstance(value, Literal) or value.language or not str(value).strip()
            or (value.datatype or XSD.string) != datatype):
        raise ValueError('expected a nonempty typed receipt literal')
    return str(value)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('ambiguous JSON field')
    return result


def _position(graph, member, haul_id):
    positions = []
    for raw in graph.objects(member, seeds.haulSlot):
        slot = json.loads(_text(raw))
        if (not isinstance(slot, list) or len(slot) != 4 or not isinstance(slot[0], str)
                or type(slot[1]) is not int or slot[1] < 1
                or type(slot[2]) is not int or not 0 <= slot[2] < 2**32
                or type(slot[3]) is not bool):
            raise ValueError('invalid haul slot')
        if slot[0] == haul_id:
            positions.append(slot[1])
    if len(positions) != 1:
        raise ValueError('expected one slot for this haul')
    return positions[0]


def receipt(graph, haul_id):
    """Return observed finish fields and ordered unfinished IDs, or raise ValueError."""
    haul = URIRef(item_iri(haul_id))

    def one(predicate, subject=haul, *, optional=False, datatype=XSD.string):
        values = list(graph.objects(subject, predicate))
        if optional and not values:
            return None
        if len(values) != 1:
            raise ValueError(f'expected one {predicate}')
        return _text(values[0], datatype)

    if (one(schema.identifier) != haul_id or one(seeds.issueType) != 'haul'
            or one(seeds.status) != 'closed'):
        raise ValueError('expected a closed haul')
    job = one(seeds.haulJob)
    if len(job.encode()) > 256 or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in job):
        raise ValueError('invalid job binding')
    started = one(seeds.haulStartedAt, datatype=XSD.dateTime)
    finished = one(schema.endTime, datatype=XSD.dateTime)
    if instant(finished) < instant(started):
        raise ValueError('finish precedes start')
    state = one(seeds.haulState)
    reason = one(seeds.haulReason, optional=True)
    if not ((state == 'done' and reason is None) or
            (state == 'handed-off' and reason in ('context', 'oversize', 'blocked', 'failing', 'yield'))):
        raise ValueError('invalid finish state or reason')

    ordered = []
    for member in graph.subjects(seeds.inHaul, haul):
        identifier = one(schema.identifier, member)
        if member != URIRef(item_iri(identifier)) or member == haul:
            raise ValueError('invalid member identity')
        ordered.append((_position(graph, member, haul_id), identifier))
    ordered.sort()
    if len(ordered) < 2 or any(pos != i for i, (pos, _) in enumerate(ordered, 1)):
        raise ValueError('missing or duplicate haul positions')

    raw = one(seeds.haulActuals)
    if len(raw.encode()) > 65536:
        raise ValueError('oversized actuals')
    report = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(report, dict) or not isinstance(report.get('members'), list):
        raise ValueError('missing member outcomes')
    outcomes = {}
    for row in report['members']:
        if (not isinstance(row, dict) or not isinstance(row.get('id'), str)
                or row['id'] in outcomes
                or row.get('outcome') not in ('done', 'blocked', 'failed', 'not-started')):
            raise ValueError('invalid or duplicate member outcome')
        outcomes[row['id']] = row['outcome']
    if outcomes.keys() != {identifier for _, identifier in ordered}:
        raise ValueError('actuals do not cover exactly the linked members')
    members = [{'id': key, 'outcome': outcomes[key]} for _, key in ordered]
    remaining = [row['id'] for row in members if row['outcome'] != 'done']
    if state == 'done' and remaining:
        raise ValueError('actuals do not prove completion')
    return dict(job=job, started_at=started, finished_at=finished, state=state,
                reason=reason, members=members, remaining_ids=remaining)
