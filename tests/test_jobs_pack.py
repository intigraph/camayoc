"""Offline jobs snapshot, recruitment admission and query refusal controls."""
import hashlib
import json
from pathlib import Path
import unittest

from pyshacl import validate
from rdflib import Graph, Literal, Namespace, PROV, RDF, RDFS, SH, XSD

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'packs/jobs'
A = Namespace('http://aegis.gastown.local/ontology/')
J = Namespace('https://w3id.org/intigraph/camayoc/id/jobs/')
ST = Namespace('st:')
SCHEMA = Namespace('https://schema.org/')
SOURCE_COMMIT = '3da971304f8aa3c3ab4eb0820a3b64f4a69e8e00'
VERDICTS = {'approve', 'request-changes', 'merged', 'blocked', 'done', 'failed', 'enqueued'}


class JobsPack(unittest.TestCase):
    def setUp(self):
        self.data = Graph().parse(PACK / 'jobs.ttl')
        self.shapes = Graph().parse(PACK / 'vendor/recruitment-shapes.ttl')

    def query(self, name, **bindings):
        return list(self.data.query((PACK / 'queries' / name).read_text(),
                                   initBindings={k: Literal(v) for k, v in bindings.items()}))

    def conforms(self):
        return validate(self.data, shacl_graph=self.shapes)[0]

    def test_source_pins_and_manifest_paths(self):
        manifest = json.loads((PACK / 'manifest.json').read_text())
        self.assertEqual(manifest['sources']['shantytown']['commit'], SOURCE_COMMIT)
        self.assertEqual(hashlib.sha256((PACK / manifest['shapes'][0]).read_bytes()).hexdigest(),
                         manifest['sources']['quechua']['sha256'])
        for path in manifest['data'] + manifest['shapes'] + manifest['queries'] + [manifest['competency']]:
            self.assertTrue((PACK / path).is_file(), path)

    def test_shared_shapes_admit_every_carried_class(self):
        # A governed receiver admits an rdf:type only when a loaded shape set
        # names it via sh:targetClass or rdfs:subClassOf; one unnamed class
        # quarantines the whole repository share. prov:Plan is named by the
        # engine ontology (AgentType rdfs:subClassOf prov:Plan), not this pack.
        manifest = json.loads((PACK / 'manifest.json').read_text())
        engine = {PROV.Plan}

        def unadmitted(shape_paths):
            named = set(engine)
            for path in shape_paths:
                graph = Graph().parse(PACK / path)
                named |= set(graph.objects(None, SH.targetClass))
                named |= set(graph.objects(None, RDFS.subClassOf))
            return set(self.data.objects(None, RDF.type)) - named

        self.assertEqual(unadmitted(manifest['shapes']), set())
        # The control must be able to fail: vendored shapes alone leave the
        # profile and verdict nodes unadmitted, as the receiver reported.
        self.assertEqual(unadmitted(['vendor/recruitment-shapes.ttl']), {SH.NodeShape})
        profiles = Graph().parse(PACK / 'profile-shapes.ttl')
        self.assertTrue(validate(self.data, shacl_graph=profiles)[0])
        self.assertGreaterEqual(len(set(self.data.subjects(RDF.type, SH.NodeShape))), 4)

    def test_every_agent_validates_with_current_bounds(self):
        self.assertEqual(set(self.data.subjects(RDF.type, A.AgentType)),
                         {ST.task, ST.review, ST.merge, ST.triage})
        self.assertTrue(self.conforms())
        bounds = {'task': (40, 5400), 'review': (40, 3600),
                  'merge': (2, 2400), 'triage': (40, 3600)}
        for kind, (turns, seconds) in bounds.items():
            row, = self.query('by-kind.rq', kind=kind)
            self.assertEqual((str(row.harness), int(row.turns), int(row.seconds)), ('codex', turns, seconds))
            self.assertEqual(row.agentType, ST[kind])
            words = set(self.data.items(self.data.value(row.verdict, SH['in'])))
            self.assertEqual({str(word) for word in words}, VERDICTS)

    def test_missing_budget_is_refused(self):
        self.data.remove((ST.task, A.turnBudget, None))
        self.assertFalse(self.conforms())

    def test_pack_contains_no_reactions_workflows_or_steps(self):
        for record_type in (A.Reaction, A.WorkflowDefinition, A.Step):
            self.assertEqual(set(self.data.subjects(RDF.type, record_type)), set())
        for predicate in (A.assignsWorkflow, A.hasStep, A.stepPerformer):
            self.assertEqual(list(self.data.triples((None, predicate, None))), [])
        self.assertEqual(self.query('by-kind.rq', kind='unknown'), [])

    def test_review_reuses_packaged_contract(self):
        self.assertEqual(self.data.value(ST.review, A.capabilityProfile), ST['review-kit'])
        self.assertEqual(self.data.value(ST.review, A.verdictShape), ST['review-verdict'])
        self.assertEqual(self.data.value(ST['review-verdict'], SH.nodeKind), SH.Literal)
        self.assertEqual(self.data.value(ST['review-verdict'], SH.datatype), XSD.string)

    def test_verdict_shapes_validate_literal_contract(self):
        for verdict in set(self.data.objects(None, A.verdictShape)):
            for word in VERDICTS | {'invented'}:
                with self.subTest(shape=verdict, outcome=word):
                    shape = Graph() + self.data
                    shape.add((verdict, SH.targetNode, Literal(word)))
                    self.assertEqual(validate(Graph(), shacl_graph=shape)[0], word in VERDICTS)
            shape = Graph() + self.data
            shape.add((verdict, SH.targetNode, J.report))
            self.assertFalse(validate(Graph(), shacl_graph=shape)[0])

    def test_run_query_is_explicitly_pending_ingress(self):
        self.assertEqual(self.query('run-conclusion.rq'), [])
        self.assertIn('PLACEHOLDER', (PACK / 'queries/run-conclusion.rq').read_text())
