"""Synthetic RDF snapshots only. No installer, credential or remote reader."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from rdflib import Graph, Literal, URIRef, XSD

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from seed_haul_receipt import item_iri, receipt, schema, seeds

HAUL = URIRef(item_iri('group'))
IDS = ['zulu', 'alpha', 'bravo']
NODES = [URIRef(item_iri(key)) for key in IDS]


def snapshot(handoff=False):
    graph = Graph()
    outcomes = ['done', 'blocked', 'not-started'] if handoff else ['done'] * 3
    members = []
    for index in (2, 0, 1):
        node = NODES[index]
        graph.add((node, schema.identifier, Literal(IDS[index])))
        graph.add((node, seeds.inHaul, HAUL))
        graph.add((node, seeds.haulSlot, Literal(json.dumps(['group', index+1, 20, False]))))
        members.append(dict(id=IDS[index], outcome=outcomes[index]))
    graph.add((NODES[0], seeds.inHaul, URIRef(item_iri('prior'))))
    graph.add((NODES[0], seeds.haulSlot, Literal('["prior",2,10,true]')))
    for predicate, value in [
        (schema.identifier, 'group'), (seeds.issueType, 'haul'), (seeds.status, 'closed'),
        (seeds.haulJob, 'sample-run'), (seeds.haulState, 'handed-off' if handoff else 'done'),
        (seeds.haulActuals, json.dumps(dict(members=members))),
    ]:
        graph.add((HAUL, predicate, Literal(value)))
    graph.add((HAUL, seeds.haulStartedAt, Literal('2025-01-01T01:00:00Z', datatype=XSD.dateTime)))
    graph.add((HAUL, schema.endTime, Literal('2025-01-01T02:00:00Z', datatype=XSD.dateTime)))
    if handoff:
        graph.add((HAUL, seeds.haulReason, Literal('context')))
    return graph


class Receipts(unittest.TestCase):
    def setUp(self):
        guard = patch('socket.socket.connect', side_effect=AssertionError('network access'))
        guard.start()
        self.addCleanup(guard.stop)

    def test_finish_and_partial_handoff_roundtrip(self):
        for partial in (False, True):
            with self.subTest(partial=partial):
                data = snapshot(partial).serialize(format='turtle')
                result = receipt(Graph().parse(data=data, format='turtle'), 'group')
                expected = ['done', 'blocked', 'not-started'] if partial else ['done'] * 3
                self.assertEqual(result['job'], 'sample-run')
                self.assertEqual(result['state'], 'handed-off' if partial else 'done')
                self.assertEqual(result['reason'], 'context' if partial else None)
                self.assertEqual(result['members'], [dict(id=k, outcome=v) for k, v in zip(IDS, expected)])
                self.assertEqual(result['remaining_ids'], IDS[1:] if partial else [])

    def test_missing_evidence(self):
        for predicate in (seeds.haulJob, seeds.haulStartedAt, schema.endTime, seeds.haulState,
                          seeds.haulActuals, seeds.haulReason, seeds.haulSlot, seeds.inHaul):
            with self.subTest(predicate=predicate), self.assertRaises(ValueError):
                graph = snapshot(True)
                graph.remove((None, predicate, None))
                receipt(graph, 'group')

    def test_bad_binding_state_and_slots(self):
        for node, predicate, value in [
            (HAUL, seeds.haulJob, 'x'*257), (HAUL, seeds.haulJob, 'sample\nrun'),
            (HAUL, seeds.haulJob, ' '), (HAUL, seeds.haulState, 'running'),
            (HAUL, seeds.haulReason, 'context'), (HAUL, seeds.status, 'open'),
            (NODES[1], seeds.haulSlot, '["group",1,5,false]'),
            (NODES[1], seeds.haulSlot, '["prior",2,5,false]'),
            (NODES[1], seeds.haulSlot, '["group",true,5,false]'),
            (NODES[1], schema.identifier, 'other'),
        ]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                graph = snapshot()
                graph.set((node, predicate, Literal(value)))
                receipt(graph, 'group')
        graph = snapshot()
        graph.add((HAUL, seeds.haulJob, Literal('another')))
        with self.assertRaises(ValueError):
            receipt(graph, 'group')

    def test_bad_actuals(self):
        rows = [dict(id=k, outcome='done') for k in IDS]
        invalid = ['{', '[]', '{}', '{"members":null}', '{"members":[],"members":[]}']
        for last in [[], [rows[0]], [dict(id='extra', outcome='done')], [None],
                     [dict(id='bravo')], [dict(id='bravo', outcome='unknown')],
                     [dict(id='bravo', outcome='failed')]]:
            invalid.append(json.dumps(dict(members=rows[:2]+last)))
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                graph = snapshot()
                graph.set((HAUL, seeds.haulActuals, Literal(raw)))
                receipt(graph, 'group')
