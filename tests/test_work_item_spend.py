"""Execute the versioned contract against isolated observed/root fixtures."""
import json
import unittest
from unittest.mock import patch

from rdflib_guard import requires_rdflib, HAVE_RDFLIB
from test_competency_queries import ROOT

if HAVE_RDFLIB:
    import rdflib

A = 'http://aegis.gastown.local/ontology/'
EX = 'https://example.test/'


@requires_rdflib
class SpendContractTests(unittest.TestCase):
    def setUp(self):
        self.dataset = rdflib.Dataset()
        self.observed = self.dataset.graph(rdflib.URIRef('urn:test:observed'))
        self.observed.parse(ROOT / 'tests/fixtures/work-item-spend.ttl')
        self.root = self.dataset.graph(rdflib.URIRef('urn:quipu:graph:root'))
        # Duplicate root facts do not double count; unrelated planes are excluded.
        for triple in self.observed:
            self.root.add(triple)
            self.dataset.graph(rdflib.URIRef('urn:test:inferred')).add(triple)

    def query(self, item='item', **params):
        manifest = json.loads((ROOT / 'queries/camayoc_work_item_spend_v1.json').read_text())
        values = {p['name']: p.get('default', '') for p in manifest['params']}
        values.update(workitem=EX + item, records='urn:test:observed', **params)
        query = manifest['template']
        for name, value in values.items():
            query = query.replace('{' + name + '}', value)
        with patch('rdflib.plugins.sparql.SPARQL_LOAD_GRAPHS', False):
            return [{str(k): v.toPython() for k, v in row.asdict().items()}
                    for row in self.dataset.query(query)]

    def remove(self, subject, predicate):
        for graph in (self.observed, self.root):
            graph.remove((rdflib.URIRef(EX + subject), rdflib.URIRef(A + predicate), None))

    def unattributed(self, session='session-one', at='2026-12-01T02:30:00Z'):
        self.observed.parse(data=f'''@prefix a: <{A}> . @prefix ex: <{EX}> .
            ex:unassigned a a:UsageRecord ; a:inSession ex:{session} ;
                a:observedAt "{at}" .''', format='turtle')

    def test_measured_multi_harness_and_summary(self):
        rows = self.query()
        self.assertEqual(4, len(rows))
        summary = rows[-1]
        self.assertEqual('summary', summary['row_kind'])
        self.assertEqual(3, summary['attributed_requests'])
        self.assertEqual([111, 222, 333, 444], [summary[k] for k in (
            'input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens')])
        self.assertEqual({'codex', 'claude'}, {r['harness'] for r in rows[:-1]})
        self.assertTrue(all(r['status'] == 'measured' for r in rows))
        self.assertTrue(all(r['unattributed_requests_in_same_sources'] == 0 for r in rows))

    def test_unattributed_partial_counts_source_once_in_summary(self):
        self.unattributed()
        rows = self.query()
        self.assertEqual(1, rows[-1]['unattributed_requests_in_same_sources'])
        self.assertEqual('partial', rows[-1]['status'])
        self.assertEqual(['measured', 'partial', 'partial'], [r['status'] for r in rows[:-1]])

    def test_incomplete_or_unknown_source_is_partial(self):
        self.remove('session-one', 'usageSourceComplete')
        self.assertEqual('partial', self.query()[-1]['status'])
        self.observed.add((rdflib.URIRef(EX + 'session-one'),
                           rdflib.URIRef(A + 'usageSourceComplete'), rdflib.Literal(False)))
        self.assertEqual('partial', self.query()[-1]['status'])

    def test_absent_item_and_empty_window_return_no_rows(self):
        self.assertEqual([], self.query('absent'))
        self.assertEqual([], self.query(**{'from': '2027-01-01T00:00:00Z'}))

    def test_half_open_window_and_unrelated_sources(self):
        self.unattributed(at='2026-12-01T03:00:00Z')
        rows = self.query(**{'from': '2026-12-01T02:00:00Z', 'to': '2026-12-01T03:00:00Z'})
        self.assertEqual(2, len(rows))
        self.assertEqual(1, rows[-1]['attributed_requests'])
        self.assertEqual(100, rows[-1]['input_tokens'])
        self.assertEqual('measured', rows[-1]['status'])
        self.assertEqual(2, rows[-1]['window_start'].hour)
        self.assertEqual(3, rows[-1]['window_end'].hour)
        self.observed.remove((rdflib.URIRef(EX + 'unassigned'), None, None))
        self.unattributed(session='unrelated')
        self.assertEqual('measured', self.query()[-1]['status'])

    def test_missing_breakdown_remains_unbound(self):
        self.remove('r1', 'cacheWriteInputTokens')
        rows = self.query()
        self.assertNotIn('cache_write_tokens', rows[-1])
        self.assertEqual(111, rows[-1]['input_tokens'])
        self.assertNotIn('cache_write_tokens', rows[1])

    def test_unknown_dimensions_form_a_detail_group(self):
        self.remove('r1', 'usageHarness')
        self.remove('r1', 'usageModel')
        rows = self.query()
        self.assertEqual('', rows[0]['harness'])
        self.assertEqual('', rows[0]['model'])
        self.assertEqual('detail', rows[0]['row_kind'])

    def test_missing_timestamps_are_partial_and_do_not_fake_window_coverage(self):
        self.remove('r1', 'observedAt')
        self.assertEqual('partial', self.query()[-1]['status'])
        rows = self.query(**{'from': '2026-12-01T00:00:00Z'})
        self.assertEqual(2, rows[-1]['attributed_requests'])
        self.assertEqual('measured', rows[-1]['status'])

    def test_known_zero_and_other_item_are_not_unknown_or_unattributed(self):
        self.remove('r1', 'cacheWriteInputTokens')
        self.observed.add((rdflib.URIRef(EX + 'r1'),
                           rdflib.URIRef(A + 'cacheWriteInputTokens'), rdflib.Literal(0)))
        self.unattributed()
        self.observed.add((rdflib.URIRef(EX + 'unassigned'),
                           rdflib.URIRef(A + 'attributedTo'), rdflib.URIRef(EX + 'other')))
        rows = self.query()
        self.assertEqual(0, rows[1]['cache_write_tokens'])
        self.assertEqual('measured', rows[-1]['status'])
