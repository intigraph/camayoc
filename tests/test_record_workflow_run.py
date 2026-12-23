"""Stable identities, governed refusals and dry-run isolation for finished runs."""
import contextlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from pyshacl import validate
from rdflib import Graph, URIRef, RDF
from camayoc_cli import cli, quipu, workflow_run as wf

ROOT = Path(__file__).parent / 'fixtures' / 'shuttle'
START = json.loads((ROOT / 'pinned.json').read_text())['record']
PIN = dict(definition_digest=START['definition_digest'], pinned_start=json.dumps(START))

ARGS = dict(run_id='urn:shuttle:run:eph-demo', job_kind='task',
            agent_type='urn:quechua:agent-type:worker-v1', workflow='eph-task',
            workflow_version='1', item='aegis-demo', repo='intigraph/demo',
            head_sha='a'*40, verdict='done', turns='12', duration='32.5',
            shuttle_digest='sha256:'+'b'*64, started_at='2026-11-30T23:30:00-02:00', state='finished')


class Store:
    def __init__(self):
        self.graphs = {}
        self.writes = []

    def knot(self, turtle, graph, actor, source):
        self.writes.append((turtle, graph, actor, source))
        target = self.graphs.setdefault(graph, Graph())
        before = len(target)
        target.parse(data=turtle, format='turtle')
        return {'outcome': 'unchanged' if len(target) == before else 'recorded'}


class WorkflowRunTests(unittest.TestCase):
    def test_jobs_pack_agent_types_are_exact_and_kind_bound(self):
        for kind in ('task', 'review', 'merge', 'triage'):
            args = dict(ARGS, job_kind=kind, agent_type='st:' + kind)
            outcome = wf.record(args, dry_run=True)
            self.assertEqual(outcome.code, 0, outcome.lines)
            self.assertIn('<http://purl.org/dc/terms/conformsTo> <st:' + kind + '>', outcome.data['turtle'])
        for bad in ('st:review', 'st:other', 'st:task>', 'st:task/invented'):
            self.assertEqual(wf.record(dict(ARGS, agent_type=bad), dry_run=True).code, 2)
        self.assertEqual(wf.record(dict(ARGS, job_kind='other', agent_type='st:other'), dry_run=True).code, 2)

    def test_repeated_record_and_shuttle_export_merge_one_run(self):
        store = Store()
        result = wf.record(ARGS, client=store, env={'SHANTY_AGENT': 'tester'})
        self.assertEqual(result.code, 0, result.lines)
        again = wf.record(ARGS, client=store, env={'SHANTY_AGENT': 'tester'})
        self.assertEqual(again.data['status'], 'unchanged')
        self.assertEqual(store.writes[0], store.writes[1])
        graph = store.graphs[result.data['graph']]
        self.assertTrue(result.data['graph'].endswith('/shuttle/runs/2026-11'))
        # Shuttle's exported subject, runOf, createdAt and sourceKind match.
        graph.parse(data='''@prefix a: <https://w3id.org/intigraph/camayoc/core/ns#> .
          @prefix qp: <https://w3id.org/intigraph/quipu/ns#> .
          <urn:shuttle:run:eph-demo> a qp:WorkflowRun ;
            a:runOf <urn:shuttle:workflow:eph-task> ;
            a:createdAt "2026-11-30T23:30:00-02:00" ; a:sourceKind "observed" .''', format='turtle')
        run_type = URIRef('https://w3id.org/intigraph/quipu/ns#WorkflowRun')
        rdf_type = URIRef('http://www.w3.org/1999/02/22-rdf-syntax-ns#type')
        self.assertEqual(list(graph.subjects(rdf_type, run_type)), [URIRef(ARGS['run_id'])])
        self.assertEqual(store.writes[0][3], 'camayoc:cy record workflow-run')
        self.assertIn('currentState> "finished"', store.writes[0][0])

    def test_dry_run_cli_never_contacts_store(self):
        argv = ['record', 'workflow-run', '--dry-run', '--json']
        for key, value in ARGS.items():
            argv += ['--'+key.replace('_', '-'), value]
        with patch.object(quipu.Client, 'knot', side_effect=AssertionError('network')), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(argv), 0)
        self.assertIn('WorkflowRun', output.getvalue())
        self.assertIn('dry-run', output.getvalue())

    def test_namespace_and_start_window_are_parameters(self):
        with patch.dict('os.environ', {'CAMAYOC_PLANE_NS': 'https://example.test/plane/'}):
            result = wf.record(ARGS, dry_run=True)
        self.assertEqual(result.data['graph'], 'https://example.test/window/shuttle/runs/2026-11')

    def test_real_shuttle_export_parity(self):
        predicates = [URIRef(wf.vocabulary.CORE + name) for name in
                      ('runOf', 'currentState', 'createdAt', 'sourceKind')]
        predicates.append(URIRef('http://www.w3.org/1999/02/22-rdf-syntax-ns#type'))
        for kind in ('unpinned', 'pinned'):
            with self.subTest(kind=kind):
                fixture = json.loads((ROOT / (kind + '.json')).read_text())
                exported = fixture['export']
                args = dict(ARGS, **PIN) if kind == 'pinned' else ARGS
                store = Store()
                result = wf.record(args, client=store)
                self.assertEqual(result.code, 0, result.lines)
                wf.record(args, client=store)
                self.assertEqual(store.writes[0], store.writes[1])
                self.assertEqual(result.data['graph'], exported['graph'])
                expected = Graph().parse(data=exported['turtle'], format='turtle')
                actual = store.graphs[result.data['graph']]
                run = URIRef(ARGS['run_id'])
                self.assertEqual(set(expected.subjects(predicates[-1], None)), {run})
                shared = predicates.copy()
                if kind == 'pinned':
                    shared.extend([RDF.value, URIRef(wf.vocabulary.CORE + 'signature')])
                for predicate in shared:
                    want = set(expected.triples((run, predicate, None)))
                    self.assertEqual(set(actual.triples((run, predicate, None))), want)
                    union = actual + expected
                    self.assertEqual(set(union.triples((run, predicate, None))), want)
                    self.assertLessEqual(len(want), 1)
                for name in ('runOf', 'currentState', 'createdAt', 'sourceKind'):
                    self.assertEqual(list(actual.objects(
                        run, URIRef(wf.vocabulary.LEGACY + name))), [])

    def test_shuttle_observed_runs_and_shape(self):
        store = Store()
        unpinned = dict(ARGS, run_id='urn:shuttle:run:other')
        for args in (unpinned, dict(ARGS, **PIN, state='archived')):
            result = wf.record(args, client=store)
            self.assertEqual(result.code, 0, result.lines)
        graph = store.graphs[result.data['graph']]
        expected = {
            (URIRef(unpinned['run_id']), URIRef('urn:shuttle:workflow:eph-task')),
            (URIRef(ARGS['run_id']), URIRef('urn:shuttle:definition:sha256:' + PIN['definition_digest'])),
        }
        self.assertEqual(set(graph.query((ROOT / 'observed-runs.rq').read_text())), expected)
        for _, definition in expected:
            graph.add((definition, RDF.type, URIRef(wf.vocabulary.QUIPU + 'WorkflowDefinition')))
        conforms, _, report = validate(graph, shacl_graph=str(ROOT / 'run.shapes.ttl'))
        self.assertTrue(conforms, report)

    def test_pinned_start_required_and_bound_before_write(self):
        store = Store()
        for pin in [dict(definition_digest=PIN['definition_digest']), dict(pinned_start=PIN['pinned_start']),
                    dict(PIN, pinned_start='bad JSON'), dict(PIN, definition_digest='c'*64),
                    *(dict(PIN, pinned_start=json.dumps(dict(START, **change))) for change in (
                        dict(signature='bad'), dict(run='another'), dict(type='step'),
                        dict(parameters={'value': 'ghp_' + 'A'*36}), dict(agent='x'*131072)))]:
            self.assertEqual(wf.record(dict(ARGS, **pin), client=store).code, 2)
        self.assertEqual(store.writes, [])

    def test_custom_shuttle_namespace(self):
        args = dict(ARGS, run_id='https://example.test/shuttle/run:eph-demo')
        env = {'SHUTTLE_ENTITY_NS': 'https://example.test/shuttle/'}
        for pin, definition in [
            ({}, 'https://example.test/shuttle/workflow:eph-task'),
            (PIN, 'urn:shuttle:definition:sha256:' + PIN['definition_digest']),
        ]:
            result = wf.record(dict(args, **pin), dry_run=True, env=env)
            self.assertEqual(result.code, 0, result.lines)
            self.assertIn('runOf> <' + definition + '>', result.data['turtle'])
        with patch.dict('os.environ', env):
            self.assertEqual(wf.record(args, dry_run=True).code, 0)

    def test_pinned_cli_dry_run(self):
        argv = ['record', 'workflow-run', '--dry-run']
        for key, value in dict(ARGS, **PIN).items():
            argv += ['--'+key.replace('_', '-'), value]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(argv), 0)
        self.assertIn('urn:shuttle:definition:sha256:' + PIN['definition_digest'], output.getvalue())

    def test_invalid_input_refuses_before_writing(self):
        for key, bad in [('run_id', 'urn:bad:run'), ('agent_type', 'unregistered-name'),
                         ('head_sha', 'abc'), ('turns', '-1'), ('duration', 'NaN'),
                         ('verdict', 'running'), ('started_at', '2026-12-01'),
                         ('shuttle_digest', 'not-a-digest'), ('repo', 'bad\x00repo'),
                         ('definition_digest', 'sha256:' + 'c'*64),
                         ('definition_digest', 'C'*64), ('definition_digest', 'c'*63),
                         ('definition_digest', 'c'*64 + '>')]:
            with self.subTest(key=key):
                store = Store()
                result = wf.record(dict(ARGS, **{key: bad}), client=store)
                self.assertEqual(result.code, 2, result.lines)
                self.assertEqual(store.writes, [])

    def test_secret_refusal_does_not_echo_secret(self):
        secret = 'ghp_'+'A'*36
        result = wf.record(dict(ARGS, repo=secret), dry_run=True)
        self.assertEqual(result.code, 2)
        self.assertNotIn(secret, str(result.lines))

    def test_store_refusal_preserved_and_unreachable_stays_unknown(self):
        store = Store()
        with patch.object(store, 'knot', side_effect=quipu.Refused(['shape says no'])):
            result = wf.record(ARGS, client=store)
        self.assertEqual(result.code, 2)
        self.assertEqual(result.lines, ['shape says no'])
        with patch.object(store, 'knot', side_effect=quipu.Unreachable('unavailable')):
            with self.assertRaises(quipu.Unreachable):
                wf.record(ARGS, client=store)


if __name__ == '__main__':
    unittest.main()
