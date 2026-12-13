"""Stored-query drift: packaged vs served, the sync that clears it, and the gauge."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from camayoc_cli import query_drift, quipu  # noqa: E402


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

    def test_the_packaged_set_is_what_init_registers(self):
        resources = json.loads(query_drift.RESOURCES.read_text())
        names = {json.loads(t)['name'] for p, t in resources.items() if p.startswith('queries/')}
        self.assertEqual(set(query_drift.packaged()), names)


if __name__ == '__main__':
    unittest.main()
