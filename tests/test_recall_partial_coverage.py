"""Recall keeps healthy hits while a graph store times out and recovers."""
import unittest
from unittest.mock import patch

from camayoc_cli import memory, quipu


HOME = {'store': 'home', 'graph': 'urn:graph:current'}
ARCHIVE = {'store': 'archive', 'graph': 'urn:graph:history'}
HOME_HIT = {**HOME, 'entity': 'urn:rule:current', 'text': 'current rule', 'score': 1}
ARCHIVE_HIT = {**ARCHIVE, 'entity': 'urn:rule:past', 'text': 'past rule', 'score': 0.8}


def shard(store, tx):
    if tx is None:
        return {**store, 'status': 'timeout', 'error': 'deadline exceeded'}
    return {**store, 'status': 'ok', 'as_of_tx': tx}


def response(hits, home_tx, archive_tx):
    return {'results': hits, 'search_scope': {'shards': [
        shard(HOME, home_tx), shard(ARCHIVE, archive_tx),
    ]}}


class RecallPartialCoverageTests(unittest.TestCase):
    def setUp(self):
        self.client = quipu.Client('https://example.invalid')

    def recall(self):
        return memory.recall('directive', {}, query='rule', client=self.client)

    def assert_complete(self, result):
        self.assertEqual(0, result.code)
        self.assertIs(result.data['partial'], False)
        self.assertNotIn('Recall partial', result.data['warning'])
        self.assertNotIn('Recall partial', '\n'.join(result.lines))

    def test_home_hit_survives_archive_timeout_and_recovery(self):
        with patch.object(self.client, '_request', side_effect=[
            response([HOME_HIT], 10, 20),
            response([HOME_HIT], 11, None),
            response([HOME_HIT, ARCHIVE_HIT], 12, 21),
        ]):
            initial = self.recall()
            self.assert_complete(initial)
            self.assertEqual(['urn:rule:current'], [r['iri'] for r in initial.data['rows']])

            partial = self.recall()
            self.assertEqual(1, partial.code)
            self.assertIs(partial.data['partial'], True)
            self.assertEqual([{**HOME_HIT, 'iri': 'urn:rule:current', 'kind': 'directive'}],
                             partial.data['rows'])
            self.assertIn('current rule', '\n'.join(partial.lines))
            warning = partial.data['warning']
            self.assertIn('archive (urn:graph:history)', warning)
            self.assertNotIn('home', warning)
            self.assertIn(warning, partial.lines)

            recovered = self.recall()
            self.assert_complete(recovered)
            self.assertCountEqual(
                [('urn:rule:current', 'home', 'urn:graph:current'),
                 ('urn:rule:past', 'archive', 'urn:graph:history')],
                [(r['iri'], r['store'], r['graph']) for r in recovered.data['rows']])
            scope, = recovered.data['search_scope']
            self.assertCountEqual(
                [{**HOME, 'status': 'ok', 'as_of_tx': 12},
                 {**ARCHIVE, 'status': 'ok', 'as_of_tx': 21}],
                scope['shards'])

    def test_empty_recall_is_partial_until_home_recovers(self):
        with patch.object(self.client, '_request', side_effect=[
            response([], None, 20),
            response([], 11, 21),
        ]):
            partial = self.recall()
            self.assertEqual(1, partial.code)
            self.assertIs(partial.data['partial'], True)
            self.assertEqual([], partial.data['rows'])
            warning = partial.data['warning']
            self.assertIn('Recall partial', warning)
            self.assertIn('home (urn:graph:current)', warning)
            self.assertNotIn('archive', warning)
            self.assertIn(warning, partial.lines)
            scope, = partial.data['search_scope']
            self.assertCountEqual(
                [{**HOME, 'status': 'timeout', 'error': 'deadline exceeded'},
                 {**ARCHIVE, 'status': 'ok', 'as_of_tx': 20}],
                scope['shards'])

            recovered = self.recall()
            self.assert_complete(recovered)
            self.assertEqual([], recovered.data['rows'])
            self.assertEqual('', recovered.data['warning'])
            output = '\n'.join(recovered.lines)
            self.assertIn('no indexed memory records match', output)
            self.assertNotIn('timeout', output)
            scope, = recovered.data['search_scope']
            self.assertCountEqual(
                [{**HOME, 'status': 'ok', 'as_of_tx': 11},
                 {**ARCHIVE, 'status': 'ok', 'as_of_tx': 21}],
                scope['shards'])

    def test_healthy_empty_search_is_complete(self):
        with patch.object(self.client, '_request', return_value=response([], 10, 20)):
            result = self.recall()
        self.assert_complete(result)
        self.assertEqual([], result.data['rows'])
        self.assertIn('no indexed memory records match', '\n'.join(result.lines))
