"""Reader bounds, isolation and unknowns; no production store is contacted."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import read_work_cost as reader
from quipu_bin_guard import QUIPU, requires_quipu


class WorkCostReaderTests(unittest.TestCase):
    def row(self, **changes):
        return {'item': reader.ONTOLOGY + 'p-one', 'usage': 'urn:request:1',
                'session': 'urn:session:1', 'model': 'model', 'harness': 'codex',
                'tokensConsumed': '17', 'inputTokensUncached': '3',
                'outputTokens': '4', 'cacheReadInputTokens': '10',
                'cacheWriteInputTokens': '0', **changes}

    def test_exact_item_and_finite_query(self):
        statement = reader.query('p-one')
        self.assertIn('LIMIT 1001', statement)
        self.assertIn('FILTER(?type = <' + reader.ONTOLOGY + 'WorkItem>)', statement)
        self.assertIn('usageModel', statement)
        for value in ('', 'a> } UNION {', '../item', 'https://other/item', 'a' * 129):
            with self.subTest(value=value), self.assertRaises(reader.Unknown):
                reader.query(value)

    def test_default_off_and_missing_grant_never_touch_network(self):
        with tempfile.TemporaryDirectory() as directory:
            authority = Path(directory) / 'authority.json'
            authority.write_text(json.dumps({'publish_work_cost.py': ['read:crew:records']}))
            env = {'CAMAYOC_AUTHORITY': str(authority)}
            with patch.dict(os.environ, env, clear=True), patch.object(reader.planes, '_post') as post:
                with self.assertRaises(reader.Unknown):
                    reader.read('p-one')
                os.environ['CAMAYOC_WORK_COST_READER'] = '1'
                with self.assertRaises(reader.Unknown):
                    reader.read('p-one')
                post.assert_not_called()

    def test_granted_query_uses_only_explicit_observed_graph_and_byte_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            authority = Path(directory) / 'authority.json'
            authority.write_text(json.dumps({reader.CONSUMER: ['read:crew:records']}))
            with patch.dict(os.environ, {'CAMAYOC_WORK_COST_READER': '1',
                            'CAMAYOC_AUTHORITY': str(authority)}, clear=True), \
                 patch.object(reader.planes, '_post', return_value={'rows': [self.row()]}) as post:
                result = reader.read('p-one')
                args, kwargs = post.call_args
                self.assertEqual(args[0], '/query')
                self.assertEqual(args[1]['graph'], reader.planes.plane_for('observed'))
                self.assertEqual(kwargs['response_limit'], 256 * 1024)
                self.assertEqual(result['tokens']['tokensConsumed'], 17)
                self.assertIsNone(result['usd'])
                self.assertEqual(result['coverage'], 'UNKNOWN')
                self.assertEqual(post.call_count, 1)

    def test_duplicate_identity_deduplicates_but_conflict_refuses(self):
        row = self.row()
        self.assertEqual(reader.project('p-one', {'rows': [row, row]})['requests'], 1)
        with self.assertRaises(reader.Unknown):
            reader.project('p-one', {'rows': [row, self.row(tokensConsumed='18')]})

    def test_failure_or_overflow_never_returns_false_total(self):
        replies = [None, {}, {'rows': []}, {'rows': [self.row()], 'truncated': True},
                   {'rows': [self.row()], 'error': 'failure'},
                   {'rows': [self.row()] * 1001},
                   {'rows': [{'item': reader.ONTOLOGY + 'p-one'}]},
                   {'rows': [self.row(item=reader.ONTOLOGY + 'other')]},
                   {'rows': [self.row(session=None)]}]
        for reply in replies:
            with self.subTest(reply_type=type(reply)), self.assertRaises(reader.Unknown):
                reader.project('p-one', reply)

    def test_missing_field_is_unknown_not_zero_and_other_fields_still_roll_up(self):
        result = reader.project('p-one', {'rows': [self.row(), self.row(
            usage='urn:request:2', cacheReadInputTokens=None)]})
        self.assertIsNone(result['tokens']['cacheReadInputTokens'])
        self.assertEqual(result['tokens']['outputTokens'], 8)
        for count in (True, -1, 'NaN', '1.5'):
            with self.subTest(count=count), self.assertRaises(reader.Unknown):
                reader.project('p-one', {'rows': [self.row(tokensConsumed=count)]})

    def test_unknown_cli_does_not_echo_transport_or_credential_text(self):
        output = io.StringIO()
        with patch.object(sys, 'argv', ['reader', 'p-one']), \
             patch.object(reader, 'read', side_effect=reader.planes.PlaneError('Bearer secret')), \
             contextlib.redirect_stdout(output):
            self.assertEqual(reader.main(), 2)
        self.assertNotIn('secret', output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['status'], 'UNKNOWN')

    def test_shipped_grant_remains_read_only_and_opt_in(self):
        authority = json.loads((Path(reader.__file__).resolve().parents[1] /
                                'config/plane-authority.json').read_text())
        self.assertEqual(authority[reader.CONSUMER], ['read:crew:records'])
        with patch.dict(os.environ, {}, clear=True), patch.object(reader.planes, '_post') as post:
            with self.assertRaises(reader.Unknown):
                reader.read('p-one')
            post.assert_not_called()

    def test_shared_estimate_and_session_rollup(self):
        rows = [self.row(model='gpt-6.1-terra'), self.row(
            usage='urn:request:2', model='claude-opus-5-5', harness='claude')]
        result = reader.project('p-one', {'rows': rows})
        self.assertEqual(result['sessions'][0]['requests'], 2)
        self.assertEqual(result['sessions'][0]['tokens']['tokensConsumed'], 34)
        cost = result['estimated_cost']
        self.assertEqual(cost['label'], 'estimated')
        self.assertEqual(cost['status'], 'ESTIMATED')
        from decimal import Decimal
        self.assertEqual(Decimal(cost['usd']), Decimal('0.0001175'))
        self.assertEqual(len(cost['price_table_sha256']), 64)
        self.assertIn('standard service tier', cost['assumptions'])
        self.assertIsNone(result['usd'])  # No observed bill is invented.
        self.assertIsNone(cost['plan_share_usd'])

    def test_unpriced_estimate_retains_known_subtotal(self):
        rows = [self.row(model='gpt-6.1-terra'), self.row(
            usage='urn:request:2', model='not-listed', session='urn:session:2')]
        result = reader.project('p-one', {'rows': rows})
        self.assertEqual(len(result['sessions']), 2)
        cost = result['estimated_cost']
        self.assertIsNone(cost['usd'])
        self.assertIsNotNone(cost['known_usd'])
        self.assertEqual(cost['records'][1]['reason'], 'unlisted model')
        for changes in ({'cacheWriteInputTokens': 2}, {'outputTokens': None},
                        {'model': 'gemini-4-argon', 'harness': 'agy'}):
            result = reader.project('p-one', {'rows': [self.row(**{'model': 'gpt-6.1-terra', **changes})]})
            self.assertIsNone(result['estimated_cost']['usd'])

    def test_catalogue_failure_preserves_observed_tokens(self):
        with patch.object(reader.work_cost_prices, 'project', side_effect=OSError):
            result = reader.project('p-one', {'rows': [self.row()]})
        self.assertEqual(result['tokens']['tokensConsumed'], 17)
        self.assertEqual(result['estimated_cost']['status'], 'UNKNOWN')

    @requires_quipu
    def test_disposable_quipu_graph_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = str(root / 'fixture.db')
            for graph, total in [('urn:cost:observed', 17), ('urn:cost:decoy', 999)]:
                source = root / 'facts.ttl'
                source.write_text(f'''@prefix a: <{reader.ONTOLOGY}> .
<{reader.ONTOLOGY}p-one> a a:WorkItem .
<urn:usage:1> a a:UsageRecord ; a:sourceKind "observed" ;
 a:attributedTo <{reader.ONTOLOGY}p-one> ; a:inSession <urn:session:1> ;
 a:tokensConsumed {total} ; a:outputTokens 4 ; a:inputTokensUncached 3 ;
 a:cacheReadInputTokens 10 ; a:cacheWriteInputTokens 0 .
''')
                subprocess.run([QUIPU, 'ingest', str(source), '--format', 'ttl',
                                '--graph', graph, '--timestamp', '2026-11-29T00:00:00Z',
                                '--declare-count', '10', '--declare-sha256',
                                hashlib.sha256(source.read_bytes()).hexdigest(),
                                '--db', database], check=True, capture_output=True, timeout=20)
            statement = reader.query('p-one').replace(
                ' WHERE {', ' FROM <urn:cost:observed> WHERE {', 1)
            result = subprocess.run([QUIPU, 'read', statement, '--db', database],
                                    check=True, capture_output=True, text=True, timeout=15)
            lines = result.stdout.splitlines()
            values = lines[2].split('\t')
            row = {key: value for key, value in zip(lines[0].split('\t'), values)
                   if value != '(unbound)'}
            projected = reader.project('p-one', {'rows': [row]})
            self.assertEqual(projected['tokens']['tokensConsumed'], 17)
            self.assertNotIn('999', result.stdout)
            missing = reader.query('p-missing').replace(
                ' WHERE {', ' FROM <urn:cost:observed> WHERE {', 1)
            result = subprocess.run([QUIPU, 'read', missing, '--db', database],
                                    check=True, capture_output=True, text=True, timeout=15)
            self.assertIn('0 results', result.stdout)
