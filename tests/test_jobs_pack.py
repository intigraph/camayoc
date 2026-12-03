"""Offline jobs snapshot, recruitment admission and query refusal controls."""
import hashlib
import json
from pathlib import Path
import unittest

from pyshacl import validate
from rdflib import Graph, Literal, Namespace, RDF, SH

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'packs/jobs'
A = Namespace('http://aegis.gastown.local/ontology/')
J = Namespace('https://w3id.org/intigraph/camayoc/id/jobs/')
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
                         {J.task, J.review, J.merge, J.triage})
        self.assertEqual(len(set(self.data.subjects(RDF.type, A.Reaction))), 10)
        self.assertTrue(self.conforms())
        for kind in ('task', 'review', 'merge', 'triage'):
            row, = self.query('by-kind.rq', kind=kind)
            self.assertEqual((str(row.harness), int(row.turns), int(row.seconds)), ('codex', 40, 3600))
            words = set(self.data.items(self.data.value(
                next(self.data.objects(row.verdict, SH.property)), SH['in'])))
            self.assertEqual({str(word) for word in words}, VERDICTS)

    def test_missing_budget_and_wrong_workflow_are_refused(self):
        self.data.remove((J.task, A.turnBudget, None))
        self.assertFalse(self.conforms())
        self.setUp()
        reaction = next(self.data.subjects(RDF.type, A.Reaction))
        self.data.set((reaction, A.assignsWorkflow, J.task))  # AgentType is not WorkflowDefinition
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

    def test_verdict_shape_rejects_unknown_and_missing_outcomes(self):
        shape = Graph() + self.data
        shape.add((J.verdict, SH.targetNode, J.report))
        self.assertFalse(validate(Graph(), shacl_graph=shape)[0])
        report = Graph()
        report.add((J.report, A.outcome, Literal('invented')))
        self.assertFalse(validate(report, shacl_graph=shape)[0])
        report.set((J.report, A.outcome, Literal('done')))
        self.assertTrue(validate(report, shacl_graph=shape)[0])

    def test_run_query_is_explicitly_pending_ingress(self):
        self.assertEqual(self.query('run-conclusion.rq'), [])
        self.assertIn('PLACEHOLDER', (PACK / 'queries/run-conclusion.rq').read_text())
