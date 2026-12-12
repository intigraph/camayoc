"""Signed gate metadata has explicit owners without activating a writer/profile."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

from rdflib import Graph, OWL, RDF, RDFS, URIRef

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from build_stable_namespaces import (alias_graph, combined_ledger,
                                     gate_attribution_ledger, stable_bundle)

A = 'http://aegis.gastown.local/ontology/'
BASE = 'https://w3id.org/intigraph/camayoc/'
OWNERS = {'aboutGitHubEntity': 'delivery', 'authorAgent': 'core',
          'authoredByAgent': 'core', 'evidence': 'core', 'recordedAt': 'core'}


class GateAttribution(unittest.TestCase):
    def test_exact_owners_and_real_property_bridges(self):
        ledger = combined_ledger(ROOT)
        mappings = {row['old']: row['new'] for row in ledger['pairs']}
        aliases = alias_graph(ledger)
        for name, owner in OWNERS.items():
            old, new = URIRef(A + name), URIRef(BASE + owner + '/ns#' + name)
            self.assertEqual(mappings[str(old)], str(new))
            self.assertIn((old, OWL.sameAs, new), aliases)
            self.assertIn((old, OWL.equivalentProperty, new), aliases)
        self.assertNotIn(A + 'recordedAt', ledger['gate_attribution'])
        self.assertIn(A + 'recordedAt', ledger['agent_memory'])
        self.assertEqual(len(ledger['gate_attribution']), 4)

    def test_source_declarations_render_without_domains_or_shape_activation(self):
        artifacts = stable_bundle(ROOT)
        for name, owner in OWNERS.items():
            graph = Graph().parse(data=artifacts[f'camayoc/{owner}/ns.ttl'], format='turtle')
            new = URIRef(BASE + owner + '/ns#' + name)
            self.assertIn((new, RDF.type, RDF.Property), graph)
            self.assertFalse(list(graph.objects(new, RDFS.domain)))
            self.assertNotIn((URIRef(A + name), RDF.type, RDF.Property), graph)
        manifest = json.loads(artifacts['manifest.json'])
        self.assertFalse(manifest['automatic_load'])
        self.assertEqual(manifest['gate_attribution_sha256'], hashlib.sha256(
            (ROOT / 'namespaces/intigraph/gate-attribution.json').read_bytes()).hexdigest())

    def test_about_github_entity_reuses_existing_source_declaration(self):
        original = Graph().parse(ROOT / 'shapes/github.shapes.ttl')
        declaration = Graph().parse(ROOT / 'ontology/github-attribution.ttl')
        self.assertEqual(set(original.triples((URIRef(A + 'aboutGitHubEntity'), None, None))),
                         set(declaration))

    def test_recorded_at_reuses_existing_declaration(self):
        original = Graph().parse(ROOT / 'ontology/agent-memory.ttl')
        declaration = Graph().parse(ROOT / 'ontology/gate-attribution.ttl')
        node = URIRef(A + 'recordedAt')
        self.assertEqual(set(original.triples((node, None, None))),
                         set(declaration.triples((node, None, None))))

    def test_colliding_mapping_and_missing_shared_disposition_refuse(self):
        ledger = combined_ledger(ROOT)
        with self.assertRaisesRegex(ValueError, 'collides'):
            gate_attribution_ledger(ROOT, ledger['pairs'])
        existing = [r for r in ledger['pairs'] if r['old'] not in ledger['gate_attribution']
                    and r['old'] != A + 'recordedAt']
        with self.assertRaisesRegex(ValueError, 'recordedAt'):
            gate_attribution_ledger(ROOT, existing)

    def test_changed_disposition_refuses_before_build(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / 'namespaces/intigraph'
            target.mkdir(parents=True)
            source = ROOT / 'namespaces/intigraph/gate-attribution.json'
            (target / source.name).write_bytes(source.read_bytes() + b'\n')
            with self.assertRaisesRegex(ValueError, 'pinned snapshot'):
                gate_attribution_ledger(root, [])

    def test_missing_declaration_refuses_instead_of_publishing_alias_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for folder in ('ontology', 'shapes', 'namespaces'):
                shutil.copytree(ROOT / folder, root / folder)
            (root / 'ontology/gate-attribution.ttl').write_text('')
            with self.assertRaisesRegex(ValueError, 'no declared source term'):
                stable_bundle(root)


if __name__ == '__main__':
    unittest.main()
