"""The core namespace document declares the reaction term that receipts carry."""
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

TERM = URIRef(external_cli.CALLER_REACTION)
SOURCE = 'ontology/command-receipts.ttl'
DOCUMENT = 'camayoc/core/ns.ttl'


class CommandReceiptNamespace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.artifacts = stable_bundle(ROOT)

    def test_core_document_declares_the_term_receipts_use(self):
        self.assertEqual('https://w3id.org/intigraph/camayoc/core/ns#callerReaction', str(TERM))
        graph = Graph().parse(data=self.artifacts[DOCUMENT], format='turtle')
        self.assertIn((TERM, RDF.type, RDF.Property), graph)
        self.assertIn((TERM, RDFS.range, XSD.string), graph)
        self.assertIn((TERM, RDFS.label, Literal('caller reaction')), graph)
        self.assertIn('Attribution only', str(graph.value(TERM, RDFS.comment)))
        self.assertFalse(list(graph.objects(TERM, RDFS.domain)))
        # Documentation only: no shape in the document constrains or targets it.
        self.assertFalse(list(graph.subjects(None, TERM)))

    def test_document_and_receipt_shapes_declare_the_same_term(self):
        shapes = Graph().parse(ROOT / 'camayoc_cli/data/recipes.shapes.ttl')
        self.assertEqual(set(shapes.triples((TERM, None, None))), set(Graph().parse(ROOT / SOURCE)))

    def test_new_term_claims_no_legacy_identifier(self):
        self.assertFalse([row for row in combined_ledger(ROOT)['pairs'] if row['new'] == str(TERM)])
        self.assertNotIn(str(TERM).encode(), self.artifacts['compatibility/aliases.ttl'])

    def test_only_the_source_file_supplies_the_term(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for folder in ('ontology', 'shapes', 'namespaces'):
                shutil.copytree(ROOT / folder, root / folder)
            (root / SOURCE).write_text('')
            graph = Graph().parse(data=stable_bundle(root)[DOCUMENT], format='turtle')
            self.assertFalse(list(graph.triples((TERM, None, None))))


if __name__ == '__main__':
    unittest.main()
