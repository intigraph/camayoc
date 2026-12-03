"""Offline jobs snapshot, recruitment admission and query refusal controls."""
import hashlib
import json
from pathlib import Path
import unittest

from pyshacl import validate
from rdflib import Graph, Literal, Namespace, RDF, SH, XSD

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'packs/jobs'
A = Namespace('http://aegis.gastown.local/ontology/')
J = Namespace('https://w3id.org/intigraph/camayoc/id/jobs/')
ST = Namespace('st:')
SCHEMA = Namespace('https://schema.org/')
# shantytown/pr_events.py JOB_REASONS at this source revision, not guessed routes.
SOURCE_COMMIT = '3da971304f8aa3c3ab4eb0820a3b64f4a69e8e00'
JOB_REASONS = {
    'review': ('new-head-unreviewed',),
    'task': ('changes-requested', 'ci-red'),
    'triage': ('pr-old', 'pr-dirty', 'pr-blocked', 'ci-red'),
    'merge': ('green-and-approved',),
    'auto-merge': ('review-satisfied',),
}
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

    def test_every_agent_workflow_step_and_reaction_validates(self):
        self.assertEqual(set(self.data.subjects(RDF.type, A.AgentType)),
                         {ST.task, ST.review, ST.merge, ST.triage})
        self.assertEqual(len(set(self.data.subjects(RDF.type, A.Reaction))), 10)
        self.assertTrue(self.conforms())
        bounds = {'task': (40, 5400), 'review': (40, 3600),
                  'merge': (2, 2400), 'triage': (40, 3600)}
        for kind, (turns, seconds) in bounds.items():
            row, = self.query('by-kind.rq', kind=kind)
            self.assertEqual((str(row.harness), int(row.turns), int(row.seconds)), ('codex', turns, seconds))
            self.assertEqual(row.agentType, ST[kind])
            words = set(self.data.items(self.data.value(row.verdict, SH['in'])))
            self.assertEqual({str(word) for word in words}, VERDICTS)

    def test_missing_budget_and_wrong_workflow_are_refused(self):
        self.data.remove((ST.task, A.turnBudget, None))
        self.assertFalse(self.conforms())
        self.setUp()
        reaction = next(self.data.subjects(RDF.type, A.Reaction))
        self.data.set((reaction, A.assignsWorkflow, ST.task))  # AgentType is not WorkflowDefinition
        self.assertFalse(self.conforms())

    def test_reason_coverage_exactly_matches_allowed_pairs_plus_main_red(self):
        expected = {(reason, 'merge' if job == 'auto-merge' else job)
                    for job, reasons in JOB_REASONS.items() for reason in reasons}
        expected.add(('main-red', 'task'))
        rows = self.query('by-reason.rq')
        self.assertEqual({(str(row.reason), str(row.kind)) for row in rows}, expected)
        self.assertEqual(len(rows), len(expected))
        self.assertEqual({str(row.kind) for row in self.query('by-reason.rq', reason='ci-red')},
                         {'task', 'triage'})
        for row in rows:
            self.assertEqual(self.data.value(row.reaction, A.enabled), Literal(False))
        self.assertEqual(self.query('by-reason.rq', reason='unknown'), [])
        self.assertEqual(self.query('by-kind.rq', kind='unknown'), [])

    def test_review_reuses_packaged_contract(self):
        self.assertEqual(self.data.value(ST.review, A.capabilityProfile), ST['review-kit'])
        self.assertEqual(self.data.value(ST.review, A.verdictShape), ST['review-verdict'])
        self.assertEqual(self.data.value(ST['review-verdict'], SH.nodeKind), SH.Literal)
        self.assertEqual(self.data.value(ST['review-verdict'], SH.datatype), XSD.string)

    def test_workflow_references_resolve_published_names_and_versions(self):
        for row in self.query('by-reason.rq'):
            workflow = self.data.value(row.reaction, A.assignsWorkflow)
            expected = 'st-ephemeral-review-v1' if str(row.kind) == 'review' else 'st-ephemeral-task-v1'
            self.assertEqual(str(self.data.value(workflow, SCHEMA.identifier)), expected)
            self.assertEqual(str(self.data.value(workflow, SCHEMA.version)), '1')
            step, = self.data.objects(workflow, A.hasStep)
            self.assertEqual(self.data.value(step, A.stepPerformer), row.agentType)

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
