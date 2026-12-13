"""Stored-query drift: packaged vs served, the sync that clears it, and the gauge."""
import copy
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from camayoc_cli import initialize, query_drift, quipu  # noqa: E402


def manifest(name, template='SELECT ?s WHERE { ?s ?p ?o }', default=None):
    params = [{'name': 'item', 'type': 'iri', 'required': True, 'description': 'Item IRI.'}]
    if default is not None:
        params.append({'name': 'records', 'type': 'iri', 'required': False, 'default': default,
                       'description': 'Records plane.'})
    return {'action': 'load', 'name': name, 'description': f'{name} query',
            'template': template, 'params': params}


class FakeStore:
    """Serves /queries list|get|load the way quipu answers them."""

    def __init__(self, *manifests, refuse=None):
        self.rows = {m['name']: copy.deepcopy(m) for m in manifests}
        self.refuse = refuse
        self.loads = []

    def _catalog(self, m):
        return {'name': m['name'], 'description': m['description'], 'dataset': m.get('dataset'),
                'source': 'stored',
                'params': [{'name': p['name'], 'type': p['type'], 'required': p['required'],
                            'default': p.get('default'), 'description': p['description']}
                           for p in m['params']]}

    def _request(self, path, body):
        assert path == '/queries'
        if self.refuse == body['action']:
            raise quipu.QuipuError('refused')
        if body['action'] == 'list':
            return {'queries': [self._catalog(m) for m in self.rows.values()]}
        if body['action'] == 'get':
            m = self.rows[body['name']]
            return {'query': self._catalog(m), 'template': m['template']}
        if body['action'] == 'load':
            self.loads.append(body['name'])
            self.rows[body['name']] = copy.deepcopy(body)
            return {'loaded': body['name'], 'params': len(body['params'])}
        raise AssertionError(body)


EXPECTED = {m['name']: m for m in (manifest('a'), manifest('b', default='https://x.test/records'))}


class QueryDriftTest(unittest.TestCase):
    def test_a_store_serving_the_packaged_definitions_is_clean(self):
        report = query_drift.check(FakeStore(*EXPECTED.values()), EXPECTED)
        self.assertEqual((report.checked, report.missing, report.differ), (2, [], {}))

    def test_a_missing_query_and_a_changed_template_or_default_are_drift(self):
        stale_b = manifest('b', template='SELECT ?s WHERE { ?s ?p ?o } LIMIT 1', default='https://x.test/old')
        report = query_drift.check(FakeStore(stale_b), EXPECTED)
        self.assertEqual(report.missing, ['a'])
        self.assertEqual(report.differ, {'b': ['template', 'params']})

    def test_a_store_query_camayoc_does_not_package_is_neither_checked_nor_loaded(self):
        store = FakeStore(*EXPECTED.values(), manifest('someone_elses'))
        loaded, after = query_drift.sync(store, EXPECTED)
        self.assertEqual((loaded, after.checked, store.loads), ([], 2, []))

    def test_sync_loads_only_what_drifted_and_then_reads_clean(self):
        store = FakeStore(manifest('b', default='https://x.test/old'))
        loaded, after = query_drift.sync(store, EXPECTED)
        self.assertEqual(loaded, ['a', 'b'])
        self.assertTrue(after.clean)

    def test_an_unread_store_is_unknown_not_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            prom = Path(tmp) / 'drift.prom'
            code = query_drift.run('check', textfile=str(prom), client=FakeStore(refuse='list'))
            text = prom.read_text()
        self.assertEqual(code, 3)
        self.assertIn('camayoc_stored_query_drift_check_success 0', text)
        self.assertNotIn('camayoc_stored_queries{', text)

    def test_the_gauge_counts_missing_and_differing(self):
        stale_b = manifest('b', template='SELECT ?o WHERE { ?s ?p ?o }', default='https://x.test/records')
        with tempfile.TemporaryDirectory() as tmp:
            prom = Path(tmp) / 'drift.prom'
            report = query_drift.check(FakeStore(stale_b), EXPECTED)
            query_drift.write_textfile(prom, query_drift.gauge_text(report, now=1.0))
            text = prom.read_text()
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ['drift.prom'])
        self.assertIn('camayoc_stored_queries{state="missing"} 1', text)
        self.assertIn('camayoc_stored_queries{state="differ"} 1', text)
        self.assertIn('camayoc_stored_query_drift_check_success 1', text)

    def test_the_packaged_set_is_exactly_what_init_registers(self):
        """Drive init's own registration and compare every body it sends."""
        resources = json.loads(query_drift.RESOURCES.read_text())
        plane = 'https://planes.test/ns/'
        store = FakeStore()
        initialize.register_queries(store, resources, plane)
        sent = {name: store.rows[name] for name in store.loads}
        self.assertEqual(len(store.loads), len(sent))
        self.assertEqual(sent, query_drift.packaged(resources, plane))
        self.assertTrue(query_drift.check(store, plane_ns=plane).clean)

    def test_the_plane_namespace_is_part_of_the_definition(self):
        resources = json.loads(query_drift.RESOURCES.read_text())
        store = FakeStore()
        initialize.register_queries(store, resources, 'https://planes.test/a/')
        report = query_drift.check(store, plane_ns='https://planes.test/b/')
        self.assertTrue(report.differ)
        from camayoc_cli import query_manifest
        self.assertEqual(set(report.differ), query_manifest.COST_QUERIES & set(query_drift.packaged(resources)))
        self.assertEqual({tuple(v) for v in report.differ.values()}, {('params',)})
        self.assertEqual(report.plane_ns, 'https://planes.test/b/')

    def checkout(self, tmp, *manifests, extra=None):
        queries = Path(tmp) / 'queries'
        queries.mkdir()
        for m in manifests:
            (queries / f"{m['name']}.json").write_text(json.dumps(m))
        for name, text in (extra or {}).items():
            (queries / name).write_text(text)
        return tmp

    def test_a_checkout_ahead_of_the_store_is_drift_until_synced_from_it(self):
        """A query changed on main reads as drift until delivery registers it, then clean."""
        changed = manifest('a', template='SELECT ?s WHERE { ?s ?p ?o } LIMIT 5')
        store = FakeStore(*EXPECTED.values())
        with tempfile.TemporaryDirectory() as tmp:
            source = self.checkout(tmp, changed, EXPECTED['b'], extra={'notes.rq': 'SELECT * {}'})
            with mock.patch('sys.stdout'):
                self.assertEqual(query_drift.run('check', client=store, source=source), 1)
                self.assertEqual(store.loads, [])
                self.assertEqual(query_drift.run('sync', client=store, source=source), 0)
                self.assertEqual(store.loads, ['a'])
                self.assertEqual(query_drift.run('check', client=store, source=source), 0)

    def test_the_gauge_names_the_checkout_as_its_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = self.checkout(tmp, *EXPECTED.values())
            prom = Path(tmp) / 'drift.prom'
            with mock.patch('sys.stdout'):
                query_drift.run('check', textfile=str(prom), client=FakeStore(), source=source)
            text = prom.read_text()
        self.assertIn('camayoc_stored_query_drift_source_info{source="checkout"} 1', text)
        self.assertIn('camayoc_stored_queries{state="missing"} 2', text)

    def test_an_unreadable_or_ambiguous_checkout_is_unknown_not_zero(self):
        dup = dict(EXPECTED['a'])
        for extra in ({}, {'broken.json': '{'}, {'dup.json': json.dumps(dup)}):
            with self.subTest(extra=sorted(extra)), tempfile.TemporaryDirectory() as tmp:
                source = self.checkout(tmp, *(EXPECTED.values() if extra else ()), extra=extra)
                store = FakeStore()
                prom = Path(tmp) / 'drift.prom'
                with mock.patch('sys.stderr'):
                    code = query_drift.run('sync', textfile=str(prom), client=store, source=source)
                text = prom.read_text()
                self.assertEqual((code, store.loads), (3, []))
                self.assertIn('camayoc_stored_query_drift_check_success 0', text)
                self.assertNotIn('camayoc_stored_queries{', text)

    def test_this_checkout_matches_the_packaged_resources(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(query_drift.packaged(query_drift.source_resources(root)), query_drift.packaged())

    def assert_unknown(self, client):
        with tempfile.TemporaryDirectory() as tmp:
            prom = Path(tmp) / 'drift.prom'
            with mock.patch('sys.stderr'):
                code = query_drift.run('sync', textfile=str(prom), client=client)
            text = prom.read_text()
        self.assertEqual(code, 3)
        self.assertIn('camayoc_stored_query_drift_check_success 0', text)
        self.assertNotIn('camayoc_stored_queries{', text)

    def test_a_store_answering_200_with_non_json_is_unknown(self):
        class NotJson(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length'] or 0))
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.end_headers()
                self.wfile.write(b'<html>proxy error page</html>')

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), NotJson)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with mock.patch.dict(os.environ, {'QUIPU_AUTH_TOKEN': ''}):
                self.assert_unknown(quipu.Client(f'http://127.0.0.1:{server.server_port}', timeout=5))
        finally:
            server.shutdown()
            server.server_close()

    def test_a_list_entry_without_a_name_is_unknown(self):
        store = FakeStore(*EXPECTED.values())
        real = store._request
        store._request = lambda path, body: ({'queries': [{'description': 'x'}]}
                                             if body['action'] == 'list' else real(path, body))
        self.assert_unknown(store)

    def test_an_unconfirmed_load_is_unknown_not_drift(self):
        store = FakeStore(manifest('b'))
        real = store._request
        store._request = lambda path, body: ({'loaded': 'other'} if body['action'] == 'load'
                                             else real(path, body))
        self.assert_unknown(store)


if __name__ == '__main__':
    unittest.main()
