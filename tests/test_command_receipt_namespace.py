"""The core namespace document declares the caller terms that receipts carry."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

from rdflib import Graph, Literal, RDF, RDFS, URIRef, XSD

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from build_stable_namespaces import combined_ledger, stable_bundle
from camayoc_cli import external_cli

CORE = 'https://w3id.org/intigraph/camayoc/core/ns#'
TERMS = {URIRef(external_cli.CALLER_REACTION): ('callerReaction', 'caller reaction'),
         URIRef(external_cli.CALLER_ATTEMPT): ('callerAttempt', 'caller attempt')}
SOURCE = 'ontology/command-receipts.ttl'
DOCUMENT = 'camayoc/core/ns.ttl'


class CommandReceiptNamespace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.artifacts = stable_bundle(ROOT)

    def test_core_document_declares_the_terms_receipts_use(self):
        graph = Graph().parse(data=self.artifacts[DOCUMENT], format='turtle')
        for term, (name, label) in TERMS.items():
            with self.subTest(term=name):
                self.assertEqual(CORE + name, str(term))
                self.assertIn((term, RDF.type, RDF.Property), graph)
                self.assertIn((term, RDFS.range, XSD.string), graph)
                self.assertIn((term, RDFS.label, Literal(label)), graph)
                self.assertIn('Attribution only', str(graph.value(term, RDFS.comment)))
                self.assertFalse(list(graph.objects(term, RDFS.domain)))
                # Documentation only: no shape in the document constrains or targets it.
                self.assertFalse(list(graph.subjects(None, term)))

    def test_document_and_receipt_shapes_declare_the_same_terms(self):
        shapes = Graph().parse(ROOT / 'camayoc_cli/data/recipes.shapes.ttl')
        declared = {triple for term in TERMS for triple in shapes.triples((term, None, None))}
        self.assertEqual(declared, set(Graph().parse(ROOT / SOURCE)))

    def test_new_terms_claim_no_legacy_identifier(self):
        pairs = combined_ledger(ROOT)['pairs']
        for term in TERMS:
            self.assertFalse([row for row in pairs if row['new'] == str(term)])
            self.assertNotIn(str(term).encode(), self.artifacts['compatibility/aliases.ttl'])

    def test_only_the_source_file_supplies_the_terms(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for folder in ('ontology', 'shapes', 'namespaces'):
                shutil.copytree(ROOT / folder, root / folder)
            (root / SOURCE).write_text('')
            graph = Graph().parse(data=stable_bundle(root)[DOCUMENT], format='turtle')
            for term in TERMS:
                self.assertFalse(list(graph.triples((term, None, None))))


if __name__ == '__main__':
    unittest.main()
