"""Reader boundary checks with synthetic owners and isolated journals."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import backfill_work_items as coverage
import blocked_by
import planned_actions
import seed_change_custody as custody
import seed_change_stream as stream
import seed_reads
import quipu_auth
import seed_work_items as native
import work_item_burndown as burn
import work_item_burndown_io as io

BOARD = native.Board('https://tracker.example/project', 'test')
CENTRAL = 'https://central.example'
SOURCE = dict(store_id='board', log_epoch='first')
OWNER = dict(SOURCE, graph=BOARD.graph, endpoint='https://owner.example',
             credential_file='reader.token')
ENV = 'CAMAYOC_SEEDS_OWNER'


class Readers(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {ENV: json.dumps(OWNER)})
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'state'
        self.calls = []

    def post(self, route, body):
        self.calls.append((route, body))
        rows = [{'item': 'control'}] if body.get('query', '').endswith('LIMIT 1') else []
        return dict(rows=rows, count=len(rows), truncated=False)

    def test_selectors(self):
        with patch.object(blocked_by, 'graphs', return_value=[None, BOARD.graph]):
            blocked_by.select(self.post, 'SELECT ?s WHERE { ?s a ?t }')
            coverage.confirmed(self.post, ['test-one'], [BOARD.graph])
        self.assertEqual(self.calls[0][1], {'query': 'SELECT ?s WHERE { ?s a ?t }'})
        self.assertTrue(all('graph' not in body for _, body in self.calls))
        self.assertIn('FROM <'+BOARD.graph+'>', self.calls[1][1]['query'])
        self.assertIn('FROM <'+BOARD.graph+'>', self.calls[-1][1]['query'])

    def test_refusal_is_not_absence(self):
        for flag in [dict(error='denied'), dict(status='UNKNOWN'), dict(partial=True),
                     dict(truncated=True), dict(count=1)]:
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                coverage.confirmed(lambda *_: dict({'rows': [], 'truncated': False}, **flag),
                                   ['test-one'], [BOARD.graph])

    def test_plans(self):
        planned_actions.read('budget', BOARD.graph, CENTRAL+'/records',
                             self.post, ['test-one'])
        route, body = self.calls[-1]
        self.assertEqual(route, '/query')
        self.assertIn('FROM <'+BOARD.graph+'>', body['query'])
        self.assertIn('"test-one"', body['query'])

    def test_pins(self):
        for split in (True, False):
            if not split:
                del os.environ[ENV]
            scope = burn.Scope(BOARD, CENTRAL, 'worker', 1, '2026-10')
            journal = burn.Journal(self.path.with_suffix('.'+str(split)), scope)
            self.addCleanup(journal.db.close)
            with self.assertRaises(burn.Unknown):
                io.enroll(self.post, journal, cursor=7, observed_at='2026-10-01T00:00:00Z')
            self.assertEqual(self.calls[-1][1]['tx'], dict(SOURCE, local_tx=7) if split else 7)

    def test_owner_checkpoint(self):
        journal = custody.Journal(self.path, BOARD, server=CENTRAL, initial_tx=7)
        self.addCleanup(journal.db.close)
        page = dict(records=[], since=7, next_tx=7, watermark_tx=7, capture='new_values')
        journal.retain(dict(page, source=SOURCE))
        for bad in ({}, dict(source=dict(SOURCE, log_epoch='old')), dict(source=SOURCE, partial=True)):
            with self.assertRaises(ValueError):
                journal.retain(dict(page, **bad))
        journal.db.close()
        os.environ[ENV] = json.dumps(dict(OWNER, store_id='other'))
        with self.assertRaises(custody.CustodyUnknown):
            custody.Journal(self.path, BOARD, server=CENTRAL, initial_tx=7)

    def test_priority_and_legacy_dispatch(self):
        params = dict(project=BOARD.graph, inferred='urn:test:inferred')
        seed_reads.named(self.post, 'camayoc_effective_work_priority', **params)
        self.assertIn(f'FROM <{BOARD.graph}> FROM <urn:test:inferred>', self.calls[-1][1]['query'])
        del os.environ[ENV]
        seed_reads.named(self.post, 'camayoc_effective_work_priority', **params)
        self.assertEqual(self.calls[-1], ('/ask', dict(name='camayoc_effective_work_priority', params=params)))
        seed_reads.select(self.post, 'SELECT ?s WHERE { ?s a ?t }', BOARD.graph)
        self.assertEqual(self.calls[-1][1]['graph'], BOARD.graph)

    def test_batched_blocker(self):
        reads = blocked_by.BatchReads(self.post)
        with patch.object(blocked_by, 'graphs', return_value=[BOARD.graph]):
            query = 'SELECT ?s WHERE { ?s <urn:test:property> ?v }'
            with self.assertRaises(blocked_by._PendingRead):
                reads.select(query)
            reads.flush()
            self.assertEqual(reads.select(query), [])
        self.assertEqual(len(self.calls), 1)
        self.assertIn('FROM <'+BOARD.graph+'>', self.calls[0][1]['query'])
        self.assertNotIn('graph', self.calls[0][1])

    def test_stream_probe_and_reconnect_use_owner(self):
        with patch('threading.Thread.start'), patch.object(quipu_auth, 'routing_module') as routing:
            routing.return_value.credential.return_value = 'owner-reader'
            sub = stream.Subscription(CENTRAL, BOARD.graph, 7, SOURCE,
                                      {'Authorization': 'Bearer central-reader'}, carried=True)
            self.assertFalse(sub.carried)
            with patch('urllib.request.urlopen') as get:
                response = get.return_value.__enter__.return_value
                response.status = 200
                response.geturl.side_effect = lambda: get.call_args.args[0].full_url
                response.headers.get_content_type.return_value = 'application/json'
                response.read.return_value = json.dumps(dict(source=SOURCE, capture='old_and_new_values',
                    since=7, next_tx=7, watermark_tx=9, records=[])).encode()
                sub._probe(7)
                self.assertEqual(sub.proof_cursor, 7)
                get.side_effect = OSError
                with patch.object(sub.stop, 'wait', side_effect=[False, True]):
                    sub._read()
                self.assertEqual(get.call_count, 3)
                for call in get.call_args_list:
                    req = call.args[0]
                    self.assertTrue(req.full_url.startswith(OWNER['endpoint']+'/changes'))
                    self.assertIn('since=7', req.full_url)
                    self.assertEqual(req.get_header('Authorization'), 'Bearer owner-reader')
                self.assertEqual(get.call_args.args[0].get_header('Last-event-id'), '7')

    def test_same_number_is_not_a_migration(self):
        del os.environ[ENV]
        legacy = custody.Journal(self.path, BOARD, server=CENTRAL, initial_tx=7)
        legacy.db.close()
        os.environ[ENV] = json.dumps(OWNER)
        with self.assertRaises(custody.CustodyUnknown):
            custody.Journal(self.path, BOARD, server=CENTRAL, initial_tx=7)

    def test_accept_only_new_owner_change(self):
        journal = custody.Journal(self.path, BOARD, server=CENTRAL, initial_tx=7)
        self.addCleanup(journal.db.close)
        change = dict(tx=8, sequence=0, graph=BOARD.graph, entity=native.ITEM+'test-one', op='assert')
        page = dict(records=[change], since=7, next_tx=8, watermark_tx=8, capture='new_values')
        with self.assertRaises(ValueError):
            journal.retain(dict(page, source=dict(SOURCE, store_id='old')))
        self.assertEqual(journal.cursor, 7)
        journal.retain(dict(page, source=SOURCE))
        self.assertEqual(journal.cursor, 8)
        self.assertEqual(journal.next()[0], 'test-one')

    def test_isolated_dataset(self):
        from pyoxigraph import Store
        import exact_work_item_coverage as exact

        store = Store()
        store.update(f"""
            INSERT DATA {{
                <{native.ITEM}test-one> a <{native.SCHEMA}Action> ;
                    <{native.SCHEMA}identifier> "test-one" .
                GRAPH <{BOARD.graph}> {{
                    <{native.ITEM}test-two> a <{native.SCHEMA}Action> ;
                        <{native.SCHEMA}identifier> "test-two" ;
                        <{native.SEEDS}priority> 4 .
                    <urn:dependent> <{native.SEEDS}priority> 1 .
                }}
                GRAPH <urn:test:inferred> {{
                    <{native.ITEM}test-two> <{native.SEEDS}activeBlocks> <urn:dependent> .
                }}
            }}
        """)

        def post(path, body):
            self.assertEqual(path, '/query')
            self.assertEqual(set(body), {'query'})
            result = store.query(body['query'])
            rows = [{key.value: row[key].value for key in result.variables} for row in result]
            return dict(rows=rows, truncated=False, count=len(rows))

        report = exact.receipt(post, ['test-one', 'test-two'], BOARD.graph, 'test-one')
        self.assertEqual(report['status'], 'COVERED', report)
        self.assertEqual(report['requests'], 15)
        priorities = seed_reads.named(post, 'camayoc_effective_work_priority',
                                      project=BOARD.graph, inferred='urn:test:inferred')
        self.assertEqual(priorities['rows'], [dict(item=native.ITEM+'test-two', effectivePriority='1')])

    def test_invalid_graph_and_configuration_stop_before_transport(self):
        with self.assertRaises(ValueError):
            seed_reads.select(self.post, 'SELECT ?s WHERE { ?s a ?t }', 'urn:x> FROM <urn:y')
        os.environ[ENV] = '{}'
        with self.assertRaises(ValueError):
            seed_reads.select(self.post, 'SELECT ?s WHERE { ?s a ?t }', BOARD.graph)
        self.assertEqual(self.calls, [])

    def test_burndown_epoch_is_part_of_custody(self):
        scope = burn.Scope(BOARD, CENTRAL, 'worker', 1, '2026-10')
        burn.Journal(self.path, scope).db.close()
        os.environ[ENV] = json.dumps(dict(OWNER, log_epoch='second'))
        replacement = burn.Scope(BOARD, CENTRAL, 'worker', 1, '2026-10')
        self.assertNotEqual(scope.graph, replacement.graph)
        with self.assertRaises(burn.Unknown):
            burn.Journal(self.path, replacement)

    def test_finite_tick_uses_owner_and_rejects_a_stale_page(self):
        from io import BytesIO
        from types import SimpleNamespace
        import sync_work_items as sync
        planes = sync.planes

        state = self.path.with_suffix('.sqlite3')
        args = SimpleNamespace(state=state, initial_tx=7, actor='fixture', publish_status=False)
        authority = dict(format='camayoc-tracker-authority-v1', backend='seeds',
                         server=CENTRAL, graph=BOARD.graph, prefix=BOARD.prefix)
        page = dict(since=7, next_tx=7, records=[], watermark_tx=7, capture='new_values',
                    source=dict(SOURCE, log_epoch='old'))
        stdin = SimpleNamespace(buffer=BytesIO(json.dumps(authority).encode()))
        with (patch.object(sys, 'stdin', stdin), patch.object(planes, 'SERVER', CENTRAL),
              patch.object(sync, 'reserve_native_admission', return_value=None),
              patch.object(quipu_auth, 'routing_module') as routing,
              patch('urllib.request.urlopen') as get, patch.object(planes, '_post') as send):
            routing.return_value.credential.return_value = 'owner-reader'
            get.return_value.__enter__.return_value.read.return_value = json.dumps(page).encode()
            self.assertEqual(sync.native_main(args), 2)
            send.assert_not_called()
            requests = [call.args[0] for call in get.call_args_list]
            self.assertTrue(requests, state.with_suffix('.receipt.json').read_text())
            self.assertTrue(requests[0].full_url.startswith(OWNER['endpoint']+'/changes?'))
            for request in requests:
                self.assertTrue(request.full_url.startswith(OWNER['endpoint']+'/'))
                self.assertEqual(request.get_header('Authorization'), 'Bearer owner-reader')
        journal = custody.Journal(state, BOARD, server=CENTRAL)
        self.addCleanup(journal.db.close)
        self.assertEqual(journal.cursor, 7)
        self.assertIsNone(journal.next())

    def test_burndown_cannot_advance_from_unproved_feed(self):
        scope = burn.Scope(BOARD, CENTRAL, 'worker', 1, '2026-10')
        journal = burn.Journal(self.path, scope)
        self.addCleanup(journal.db.close)
        journal.db.execute('UPDATE authority SET cursor=7')
        page = dict(records=[], since=7, next_tx=7, watermark_tx=7, capture='new_row')
        with patch.object(quipu_auth, 'routing_module') as routing, patch('urllib.request.urlopen') as get:
            routing.return_value.credential.return_value = 'owner-reader'
            get.return_value.__enter__.return_value.read.return_value = json.dumps(page).encode()
            with self.assertRaises(ValueError):
                io.tick(io.Transport(CENTRAL, opener=get), journal, observed_at='2026-10-01T00:00:00Z')
            get.assert_called_once()
            self.assertTrue(get.call_args.args[0].full_url.startswith(OWNER['endpoint']+'/changes?'))
        self.assertEqual(journal.cursor, 7)
        self.assertIsNone(journal.pending())
