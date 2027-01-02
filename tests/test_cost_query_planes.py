"""Cost queries compose observed usage with root metadata, excluding other planes."""
import importlib.util
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from rdflib_guard import HAVE_RDFLIB, requires_rdflib
import test_competency_queries as competency
from test_competency_queries import FIXTURE, ROOT, run

if HAVE_RDFLIB:
    import rdflib

spec = importlib.util.spec_from_file_location('query_manifest', ROOT / 'scripts/query_manifest.py')
sys.path.insert(0, str(ROOT / 'scripts'))
manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manifest)


@requires_rdflib
class NamedPlaneCostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = rdflib.Graph().parse(FIXTURE)
        cls.graph = rdflib.Dataset()
        usage = set(fixture.subjects(rdflib.RDF.type, rdflib.URIRef(
            'http://aegis.gastown.local/ontology/UsageRecord')))
        for triple in fixture:
            plane = 'urn:test:observed' if triple[0] in usage else 'urn:quipu:graph:root'
            cls.graph.graph(rdflib.URIRef(plane)).add(triple)
            # A separate, unselected plane contains a full duplicate fixture.
            cls.graph.graph(rdflib.URIRef('urn:test:inferred')).add(triple)
        cls.graph.default_graph.add((rdflib.URIRef('urn:decoy'), rdflib.RDF.type,
                                      rdflib.URIRef('urn:Unused')))

    def test_default_graph_only_mutant_misses_named_usage(self):
        data = json.loads((ROOT / 'queries/camayoc_work_item_token_cost.json').read_text())
        query = data['template'].replace(
            ' FROM <{records}> FROM <urn:quipu:graph:root>', '')
        query = query.replace('{workitem}', 'http://camayoc.test/fixture/item-guard-fix')
        self.assertEqual([], list(self.graph.query(query)))
        self.assertEqual('50000', run(self.graph, data['name'],
                         workitem='http://camayoc.test/fixture/item-guard-fix')[0][1])

    def test_legacy_root_usage_and_duplicate_triples_are_counted_once(self):
        dataset = rdflib.Dataset()
        root = dataset.graph(rdflib.URIRef('urn:quipu:graph:root'))
        observed = dataset.graph(rdflib.URIRef('urn:test:observed'))
        for triple in rdflib.Graph().parse(FIXTURE):
            root.add(triple)
            observed.add(triple)
        self.assertEqual('50000', run(dataset, 'camayoc_work_item_token_cost',
                         workitem='http://camayoc.test/fixture/item-guard-fix')[0][1])
        dataset.remove_graph(observed)
        self.assertEqual('50000', run(dataset, 'camayoc_work_item_token_cost',
                         workitem='http://camayoc.test/fixture/item-guard-fix')[0][1])

    def test_request_evidence_uses_observed_plane(self):
        rows = run(self.graph, 'camayoc_work_item_usage_records',
                   workitem='http://camayoc.test/fixture/item-guard-fix')
        self.assertEqual(2, len(rows))
        self.assertEqual(50000, sum(int(row[2]) for row in rows))


# Replay every existing cost assertion with usage and metadata in separate planes.
for name in dir(competency.CompetencyQueryExecutionTests):
    if any(name.startswith(f'test_q{n}_') for n in range(16, 22)):
        setattr(NamedPlaneCostTests, name, getattr(competency.CompetencyQueryExecutionTests, name))


class CostManifestDefaultsTests(unittest.TestCase):
    def test_bootstrap_defaults_use_publisher_routing_without_mutating_source(self):
        for name in manifest.COST_QUERIES:
            source = json.loads((ROOT / 'queries' / f'{name}.json').read_text())
            with patch.object(manifest.planes, 'plane_for', return_value='urn:configured:observed') as route:
                resolved = manifest.resolve(source)
            route.assert_called_once_with('observed')
            param = next(p for p in resolved['params'] if p['name'] == 'records')
            self.assertEqual('urn:configured:observed', param['default'])
            self.assertFalse(param['required'])
            self.assertTrue(next(p for p in source['params'] if p['name'] == 'records')['required'])

    def test_namespace_override_is_resolved_in_a_fresh_process(self):
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/query_manifest.py'),
                                 str(ROOT / 'queries/camayoc_work_item_token_cost.json')],
                                env={**os.environ, 'CAMAYOC_PLANE_NS': 'https://example.test/planes/'},
                                capture_output=True, text=True, check=True)
        self.assertEqual('https://example.test/planes/crew/records',
                         json.loads(result.stdout)['params'][-1]['default'])

    def test_unrelated_manifest_is_unchanged(self):
        source = {'name': 'unrelated', 'params': []}
        self.assertEqual(source, manifest.resolve(source))
