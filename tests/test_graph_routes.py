"""Two disposable HTTP stores model the graph-store ownership contract."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from camayoc_cli import memory, quipu, routing
from scripts import planes

GRAPH = 'https://example.org/graph/memory'
HIT = {'entity': 'https://example.org/memory/rule', 'text': 'example rule',
       'score': 1, 'graph': GRAPH, 'store': 'archive'}


class GraphRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.attempts = []
        self.writes = {'home': [], 'store': []}
        self.down = False
        self.write_ids = []
        self.home = self.serve('home')
        self.store = self.serve('store')
        (self.root / 'credential').write_text('store-test-credential')
        self.config = self.root / 'routes.json'
        self.config.write_text(json.dumps({GRAPH: {'endpoint': self.store,
                                                 'credential_file': str(self.root / 'credential')}}))
        self.env = patch.dict(os.environ, {'CAMAYOC_GRAPH_ROUTES': str(self.config),
                                          'QUIPU_AUTH_TOKEN': 'home-test-credential'})
        self.env.start()
        self.addCleanup(self.env.stop)

    def serve(self, name):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                if self.path in ('/knot', '/update'):
                    owner.attempts.append(name)
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                status = 200
                if self.path == '/search':
                    owner.assertEqual('home', name)
                    owner.assertFalse(set(body) & {'graph', 'graphs', 'all_graphs'})
                    result = {'results': [] if owner.down else [HIT], 'search_scope': {
                        'shards': [{'graph': GRAPH, 'store': 'archive',
                                    'status': 'error' if owner.down else 'ok', 'as_of_tx': 7}]}}
                elif name == 'home' and body.get('graph') == GRAPH:
                    status = 400
                    result = {'error': f'graph {GRAPH} is owned by graph store archive'}
                else:
                    owner.writes[name].append(body)
                    owner.write_ids.append(self.headers.get('X-Quipu-Write-Id'))
                    if name == 'store':
                        owner.assertEqual('Bearer store-test-credential', self.headers['Authorization'])
                    result = {'conforms': True, 'tx_id': 7}
                raw = json.dumps(result).encode()
                self.send_response(status)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def close():
            server.shutdown()
            server.server_close()
            thread.join()
        self.addCleanup(close)
        return f'http://127.0.0.1:{server.server_port}'

    def test_routed_write_only_reaches_store(self):
        quipu.Client(self.home).knot('<urn:s> <urn:p> <urn:o> .', GRAPH, 'example', 'test')
        self.assertEqual(['store'], self.attempts)
        self.assertEqual(1, len(self.writes['store']))
        self.assertEqual([], self.writes['home'])

    def misconfigured_routes(self):
        route = json.loads(self.config.read_text())[GRAPH]
        return {
            'missing': {},
            'wrong graph': {'urn:other': route},
            'wrong endpoint': {GRAPH: {**route, 'endpoint': self.home}},
        }

    def test_misrouted_write_reaches_home_once_and_is_rejected(self):
        for case, routes in self.misconfigured_routes().items():
            with self.subTest(case=case):
                self.attempts.clear()
                self.config.write_text(json.dumps(routes))
                with self.assertRaisesRegex(quipu.QuipuError, f'graph {GRAPH} is owned by graph store archive'):
                    quipu.Client(self.home).knot('', GRAPH, 'example', 'test')
                self.assertEqual(['home'], self.attempts)
                self.assertEqual({'home': [], 'store': []}, self.writes)

    def assert_refused_before_send(self, case):
        self.config.write_text(json.dumps(self.misconfigured_routes()[case]))
        with self.assertRaises(quipu.QuipuError):
            quipu.Client(self.home).knot('', GRAPH, 'example', 'test')
        self.assertEqual([], self.attempts)

    # Home currently rejects these writes after transmission. Each unexpected
    # success fails the suite when the client starts refusing locally.
    @unittest.expectedFailure
    def test_missing_route_should_send_nothing(self):
        self.assert_refused_before_send('missing')

    @unittest.expectedFailure
    def test_wrong_graph_should_send_nothing(self):
        self.assert_refused_before_send('wrong graph')

    @unittest.expectedFailure
    def test_wrong_endpoint_should_send_nothing(self):
        self.assert_refused_before_send('wrong endpoint')

    def test_mixed_batch_refuses_before_http(self):
        with self.assertRaisesRegex(quipu.QuipuError, 'mixed graph batch'):
            quipu.Client(self.home)._request('/knot', {'graphs': [GRAPH, 'urn:local']})
        with self.assertRaisesRegex(quipu.QuipuError, 'no write sent'):
            quipu.Client(self.home)._request('/update', {'update': 'INSERT DATA { GRAPH <urn:local> {} }'})
        self.assertEqual([], self.attempts)
        self.assertEqual({'home': [], 'store': []}, self.writes)

    def test_store_identity_is_read_at_home(self):
        self.config.write_text(json.dumps({quipu.ROOT_GRAPH: {'endpoint': self.store,
                                                              'credential_file': str(self.root / 'credential')}}))
        self.assertEqual((self.home, None), routing.destination(self.home, '/stats', None))
        self.assertEqual(self.store, routing.destination(self.home, '/knot', {})[0])

    def test_an_update_of_one_named_graph_follows_that_graph(self):
        update = {'update': 'DELETE DATA {}'}
        self.assertEqual(self.store, routing.destination(self.home, '/update', {**update, 'graph': GRAPH})[0])
        self.assertEqual((self.home, None), routing.destination(self.home, '/update', {**update, 'graph': 'urn:local'}))
        with self.assertRaises(routing.RoutingError):
            routing.destination(self.home, '/update', {**update, 'graph': ''})

    def test_a_deletion_sends_nothing_for_text_that_is_no_iri(self):
        client = quipu.Client(self.home)
        for subject in ('urn:x> ?p ?o } } ; DROP ALL #', 'urn:x y', '?s', '_:b', ''):
            with self.subTest(subject), patch.object(client, '_request') as sent:
                with self.assertRaisesRegex(quipu.QuipuError, 'not an IRI'):
                    client.delete_subjects(['urn:ok', subject], GRAPH, 'example', 'test')
                sent.assert_not_called()

    def test_home_recall_returns_store_provenance_and_coverage(self):
        result = memory.recall('directive', {}, query='example rule', client=quipu.Client(self.home))
        self.assertEqual(0, result.code)
        self.assertEqual('archive', result.data['rows'][0]['store'])
        self.assertEqual(7, result.data['search_scope'][0]['shards'][0]['as_of_tx'])
        self.down = True
        result = memory.recall('directive', {}, query='example rule', limit=10, client=quipu.Client(self.home))
        self.assertEqual(1, result.code)
        self.assertTrue(result.data['partial'])
        self.assertIn('archive', result.data['warning'])
        self.assertIn(GRAPH, result.data['warning'])

    def test_script_transport_routes_and_keeps_write_id(self):
        with patch.object(planes, 'SERVER', self.home):
            planes._post('/knot', {'graph': GRAPH, 'turtle': ''}, client='example', write_id='a'*64)
        self.assertEqual(['a'*64], self.write_ids)
        self.assertEqual(['store'], self.attempts)
        self.assertEqual(1, len(self.writes['store']))
        self.assertEqual([], self.writes['home'])

    def test_missing_credential_never_falls_back(self):
        (self.root / 'credential').unlink()
        with self.assertRaisesRegex(quipu.QuipuError, 'no fallback'):
            quipu.Client(self.home).knot('', GRAPH, 'example', 'test')
        self.assertEqual({'home': [], 'store': []}, self.writes)

    def test_inline_credentials_rejected_without_echo(self):
        self.config.write_text(json.dumps({GRAPH: {'endpoint': self.store, 'token': 'private-value'}}))
        with self.assertRaises(routing.RoutingError) as error:
            routing.destination(self.home, '/knot', {'graph': GRAPH})
        self.assertNotIn('private-value', str(error.exception))
