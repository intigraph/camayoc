"""Stable identities, governed refusals and dry-run isolation for finished runs."""
import contextlib
import io
import unittest
from unittest.mock import patch

from rdflib import Graph, URIRef
from camayoc_cli import cli, quipu, workflow_run as wf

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
        graph.parse(data='''@prefix a: <http://aegis.gastown.local/ontology/> .
          <urn:shuttle:run:eph-demo> a a:WorkflowRun ;
            a:runOf <urn:shuttle:workflow:eph-task> ;
            a:createdAt "2026-11-30T23:30:00-02:00" ; a:sourceKind "observed" .''', format='turtle')
        run_type = URIRef('http://aegis.gastown.local/ontology/WorkflowRun')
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

    def test_pinned_and_unpinned_export_keep_one_definition(self):
        # Identity fixtures from Shuttle export.start_turtle and
        # pinned_runs.start_turtle / definitions.content_address. No live store.
        for digest, definition in [
            (None, 'urn:shuttle:workflow:eph-task'),
            ('c'*64, 'urn:shuttle:definition:sha256:' + 'c'*64),
        ]:
            with self.subTest(digest=digest):
                args = dict(ARGS, definition_digest=digest)
                store = Store()
                result = wf.record(args, client=store)
                self.assertEqual(result.code, 0, result.lines)
                wf.record(args, client=store)
                self.assertEqual(store.writes[0], store.writes[1])
                graph = store.graphs[result.data['graph']]
                predicate = URIRef('http://aegis.gastown.local/ontology/runOf')
                run = URIRef(ARGS['run_id'])
                self.assertEqual(set(graph.objects(run, predicate)), {URIRef(definition)})
                graph.parse(data=f'<{run}> <{predicate}> <{definition}> .', format='turtle')
                self.assertEqual(set(graph.objects(run, predicate)), {URIRef(definition)})
                schema = 'https://schema.org/'
                for key in ('workflow', 'workflow_version'):
                    node = URIRef(str(run) + '/metadata/' + key)
                    self.assertEqual(str(graph.value(node, URIRef(schema + 'value'))), args[key])

    def test_custom_shuttle_namespace(self):
        args = dict(ARGS, run_id='https://example.test/shuttle/run:eph-demo')
        env = {'SHUTTLE_ENTITY_NS': 'https://example.test/shuttle/'}
        for digest, definition in [
            (None, 'https://example.test/shuttle/workflow:eph-task'),
            ('c'*64, 'urn:shuttle:definition:sha256:' + 'c'*64),
        ]:
            result = wf.record(dict(args, definition_digest=digest), dry_run=True, env=env)
            self.assertEqual(result.code, 0, result.lines)
            self.assertIn('runOf> <' + definition + '>', result.data['turtle'])
        with patch.dict('os.environ', env):
            self.assertEqual(wf.record(args, dry_run=True).code, 0)

    def test_pinned_cli_dry_run(self):
        argv = ['record', 'workflow-run', '--dry-run', '--definition-digest', 'c'*64]
        for key, value in ARGS.items():
            argv += ['--'+key.replace('_', '-'), value]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(argv), 0)
        self.assertIn('urn:shuttle:definition:sha256:' + 'c'*64, output.getvalue())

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
