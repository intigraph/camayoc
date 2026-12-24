"""Offline executable competency questions for the brief interface."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import interface_tools
from pyshacl import validate
from rdflib import Dataset, Graph, Namespace, Literal, URIRef
from camayoc_cli import cli, external_cli, interfaces, mcp

ROOT = Path(__file__).resolve().parents[1]
Q = Namespace(external_cli.Q)
B = Namespace('urn:local:brief#')
C = Namespace('https://w3id.org/intigraph/camayoc/core/ns#')
CALLER = ('rikuy-release-pin', 'resolved-0f3c:intigraph/rikuy#7')


class BriefTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bundles = {}
        interface_tools.generate(bundles=bundles)
        cls.bundle = bundles['brief']

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = patch.dict(os.environ, {'HOME': str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.folder = self.home / '.config/camayoc/interfaces'
        self.folder.mkdir(parents=True)
        self.config = self.folder / 'brief.toml'
        self.receipts = self.folder / 'brief.receipts.nt'
        self.counter = self.home / 'executions'
        self.command = interfaces.definitions()['brief']['commands'][0]
        self.args = {'tag': 'rikuy-v1.2.3'}
        dataset = Dataset()
        dataset.graph('urn:camayoc:interfaces:brief').parse(data=self.bundle, format='nt')
        def lookup(query, *, require_complete):
            self.assertTrue(require_complete)
            return [row.asdict() for row in dataset.query(query)]
        client = patch('camayoc_cli.quipu.Client.query', side_effect=lookup)
        self.lookup = client.start()
        self.addCleanup(client.stop)
        self.configure()

    def configure(self, output=None, extra=''):
        script = self.home / 'rikuy-pin'
        source = (ROOT / 'tests/fixtures/brief/fake_recipe.py').read_text()
        if output is not None:
            source = source.split('print(')[0] + f'print({output!r})\n'
        script.write_text(f'#!{sys.executable}\nimport sys\nsys.argv.insert(1, {str(self.counter)!r})\n' + source)
        script.chmod(0o700)
        self.config.write_text(extra + '\n[programs]\nrikuy-pin = ' + json.dumps(str(script)) + '\n')

    def test_program_evidence_is_required_for_asserted_calls(self):
        self.assertEqual(0, interfaces.call(self.command['name'], self.args).code)
        graph = self.graph()
        rec = next(graph.subjects(Q.callOutcome, Literal('asserted')))
        expected = hashlib.sha256((self.home / 'rikuy-pin').read_bytes()).hexdigest()
        self.assertEqual(Literal(expected), graph.value(rec, Q.programSha256))
        graph.remove((rec, Q.programSha256, None))
        self.assertFalse(validate(graph, shacl_graph=self.shapes())[0])

    def test_mismatched_receipt_refuses_reuse(self):
        self.assertEqual(0, interfaces.call(self.command['name'], self.args).code)
        sha = self.command['recipe']['sha256']
        self.receipts.write_text(self.receipts.read_text().replace('"'+sha+'"', '"'+'0'*64+'"'))
        with patch.object(external_cli.subprocess, 'run') as run:
            result = interfaces.call(self.command['name'], self.args)
            self.assertEqual(2, result.code)
            self.assertIn('mismatch', result.lines[0])
            run.assert_not_called()
        graph = Graph().parse(self.receipts, format='nt').parse(data=self.bundle, format='nt')
        self.assertFalse(validate(graph, shacl_graph=self.shapes())[0])

    def test_changed_graph_or_program_refused(self):
        self.assertEqual(0, interfaces.call(self.command['name'], self.args).code)
        with (self.home / 'rikuy-pin').open('a') as script:
            script.write('\n# changed\n')
        with patch.object(external_cli.subprocess, 'run') as run:
            self.assertEqual(2, interfaces.call(self.command['name'], self.args).code)
            row = self.lookup.side_effect(self.lookup.call_args.args[0], require_complete=True)[0]
            for rows in ([], [row, row], [dict(row, sha='0'*64)], [dict(row, body='["other"]')]):
                self.lookup.side_effect = None
                self.lookup.return_value = rows
                self.assertEqual(2, interfaces.call(self.command['name'], {'tag': 'rikuy-v2.0.0'}).code)
            run.assert_not_called()
        self.graph()

    def shapes(self):
        return Graph().parse(ROOT / 'vendor/quechua/capability.shapes.ttl').parse(
            ROOT / 'camayoc_cli/data/recipes.shapes.ttl')

    def graph(self):
        graph = Graph().parse(self.receipts, format='nt')
        graph.parse(data=self.bundle, format='nt')
        conforms, _, report = validate(graph, shacl_graph=self.shapes())
        self.assertTrue(conforms, report)
        return graph

    def test_declared_competency_cases(self):
        for question in self.command['questions']:
            with self.subTest(case=question['case']):
                self.receipts.unlink(missing_ok=True)
                self.counter.unlink(missing_ok=True)
                self.configure()
                args = dict(self.args)
                case = question['case']
                if case == 'bad-tag':
                    args['tag'] = 'rikuy-v1.2.3;echo unsafe'
                if case == 'malformed-output':
                    self.configure('not JSON')
                if case == 'already-pinned':
                    self.assertEqual(0, interfaces.call('brief.rikuy-pin', args).code)
                before = self.counter.read_text() if self.counter.exists() else None
                result = interfaces.call('brief.rikuy-pin', args)
                graph = self.graph()
                if question['kind'] == 'refusal':
                    self.assertEqual(2, result.code, result.lines)
                    rec = next(graph.subjects(Q.callOutcome, Literal('rejected')))
                    self.assertIsNotNone(graph.value(rec, Q.callRejectionReason))
                    self.assertIsNone(graph.value(rec, B.pinSha))
                    if case == 'bad-tag':
                        self.assertFalse(self.counter.exists())
                else:
                    self.assertEqual(0, result.code, result.lines)
                    evidence = json.loads(result.lines[0])
                    self.assertEqual(case == 'already-pinned', evidence['noOp'])
                    for rec in graph.subjects(Q.callOutcome, Literal('asserted')):
                        for key in self.command['receiptFields']:
                            self.assertEqual(evidence[key], str(graph.value(rec, B[key])))
                    if before is not None:
                        self.assertEqual(before, self.counter.read_text())

    def test_invalid_arguments_never_run(self):
        for args in ({}, {'tag': 1}, {'tag': 'rikuy-v1.2'}, {'tag': 'rikuy-v1.2.3\n'},
                     dict(self.args, extra='x'), {'tag': '{tag}'}):
            with self.subTest(args=args), patch.object(external_cli.subprocess, 'run') as run:
                self.assertEqual(2, interfaces.call('brief.rikuy-pin', args).code)
                run.assert_not_called()
        self.graph()

    def test_missing_and_malformed_evidence(self):
        good = {'pinSha': 'a'*40, 'artifactSha256': 'b'*64,
                'stagingPath': '/synthetic/staging', 'rehearsalRun': 'run'}
        for key in good:
            for value in (None, '', 1, [], '\n'):
                with self.subTest(key=key, value=value):
                    self.configure(json.dumps(dict(good, **{key: value})))
                    self.assertEqual(2, interfaces.call('brief.rikuy-pin', self.args).code)
        for output in ('[]', 'null', '{}', json.dumps(dict(good, noOp='yes'))):
            self.configure(output)
            self.assertEqual(2, interfaces.call('brief.rikuy-pin', self.args).code)
        self.graph()

    def test_recipe_noop_and_new_tag(self):
        good = {'pinSha': 'a'*40, 'artifactSha256': 'b'*64,
                'stagingPath': '/synthetic/staging', 'rehearsalRun': 'run', 'noOp': True}
        self.configure(json.dumps(good))
        result = interfaces.call('brief.rikuy-pin', self.args)
        self.assertEqual(0, result.code, result.lines)
        self.assertTrue(json.loads(result.lines[0])['noOp'])
        self.configure()
        self.assertEqual(0, interfaces.call('brief.rikuy-pin', {'tag': 'rikuy-v2.0.0'}).code)
        self.assertIn('rikuy-v2.0.0', self.counter.read_text())
        self.graph()

    def test_cli_mcp_and_schema(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, cli.main(['brief', 'rikuy-pin', self.args['tag']]))
        self.assertFalse(json.loads(out.getvalue())['noOp'])
        result = mcp.call('brief_rikuy_pin', self.args)
        self.assertEqual(0, result.code)
        self.assertTrue(json.loads(result.lines[0])['noOp'])
        tool = next(t for t in mcp.tools() if t['name'] == 'brief_rikuy_pin')
        self.assertEqual(['tag'], tool['inputSchema']['required'])
        self.assertEqual(self.command['parameters']['tag']['pattern'], tool['inputSchema']['properties']['tag']['pattern'])
        self.assertTrue(tool['annotations']['openWorldHint'])
        self.assertFalse(tool['annotations']['readOnlyHint'])

    def test_validate_all_before_run_and_sink_failure(self):
        self.config.write_text('[commands.rikuy-pin]\nsteps = [["/synthetic"], ["/synthetic", "{missing}"]]\n')
        with patch.object(external_cli.subprocess, 'run') as run:
            self.assertEqual(2, interfaces.call('brief.rikuy-pin', self.args).code)
            run.assert_not_called()
        self.configure()
        self.receipts.chmod(0o644)
        with patch.object(external_cli.subprocess, 'run') as run:
            self.assertEqual(2, interfaces.call('brief.rikuy-pin', self.args).code)
            run.assert_not_called()

    def cy(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['brief', *argv])
        return code, out.getvalue(), err.getvalue()

    def contexts(self, graph):
        """(outcome, reaction, event) per receipt reached from the declared command."""
        rows = []
        for call in graph.subjects(Q.callsCommand, URIRef('urn:camayoc:command:brief.rikuy-pin')):
            rec = graph.value(predicate=Q.receiptFor, object=call)
            rows.append(tuple(None if v is None else str(v) for v in (
                graph.value(rec, Q.callOutcome), graph.value(rec, C.callerReaction), graph.value(rec, Q.eventId))))
        return sorted(rows, key=str)

    def test_caller_context_on_asserted_noop_and_rejected_receipts(self):
        flags = ('--caller-reaction', CALLER[0], '--caller-event', CALLER[1])
        self.assertEqual(0, self.cy(*flags, 'rikuy-pin', self.args['tag'])[0])
        self.assertEqual(0, self.cy(*flags, 'rikuy-pin', self.args['tag'])[0])
        self.assertEqual(2, self.cy(*flags, 'rikuy-pin', 'bad-tag')[0])
        self.configure('not JSON')
        self.assertEqual(2, self.cy(*flags, 'rikuy-pin', 'rikuy-v2.0.0')[0])
        self.config.unlink()
        self.assertEqual(2, self.cy(*flags, 'rikuy-pin', self.args['tag'])[0])
        self.assertEqual([('asserted', *CALLER)] * 2 + [('rejected', *CALLER)] * 3, self.contexts(self.graph()))

    def test_missing_bound_parameter_is_refused_with_its_caller(self):
        for arguments in ({}, {'tag': None}, {'other': 'rikuy-v1.2.3'}):
            with self.subTest(arguments=arguments):
                self.receipts.unlink(missing_ok=True)
                self.assertEqual(2, interfaces.call('brief.rikuy-pin', arguments, CALLER).code)
                graph = self.graph()
                self.assertEqual([('rejected', *CALLER)], self.contexts(graph))
                self.assertEqual([Literal('validation')], list(graph.objects(None, Q.callRejectionReason)))
        self.assertFalse(self.counter.exists())

    def test_direct_calls_carry_no_caller_context(self):
        self.assertEqual(0, self.cy('rikuy-pin', self.args['tag'])[0])
        self.assertEqual(2, self.cy('rikuy-pin', 'bad-tag')[0])
        self.assertEqual(0, mcp.call('brief_rikuy_pin', self.args).code)
        self.assertEqual([('asserted', None, None)] * 2 + [('rejected', None, None)], self.contexts(self.graph()))

    def test_invalid_caller_context_never_runs_or_is_stored(self):
        good = CALLER[0]
        bad = [(good, None), (None, good), ('', good), (good, ''), (good, 'a b'), (good, 'x\n'), (good, 'x" .\n<urn:x>'),
               (good, '-x'), (good, '{tag}'), (good, 'caf\u00e9'), (good, '\U0001f600'), (good, 'x' * 257),
               (good, 1), (good, [good]), (good,), (good, good, good), good, {}, ()]
        with patch.object(external_cli.subprocess, 'run') as run:
            for caller in bad:
                with self.subTest(caller=caller):
                    self.receipts.unlink(missing_ok=True)
                    self.lookup.reset_mock()
                    result = interfaces.call('brief.rikuy-pin', self.args, caller)
                    self.assertEqual((2, ['REFUSED: invalid caller context']), (result.code, result.lines))
                    self.lookup.assert_not_called()
                    graph = self.graph()
                    self.assertEqual([('rejected', None, None)], self.contexts(graph))
                    self.assertEqual([Literal('validation')], list(graph.objects(None, Q.callRejectionReason)))
            run.assert_not_called()
        for flags in (('--caller-reaction', good), ('--caller-event', good), ('--caller-reaction', good, '--caller-event=')):
            with self.subTest(flags=flags):
                code, _, err = self.cy(*flags, 'rikuy-pin', self.args['tag'])
                self.assertEqual((2, 'REFUSED: invalid caller context\n'), (code, err))
        self.assertFalse(self.counter.exists())
        accepted = interfaces.call('brief.rikuy-pin', self.args, ('r' * 256, 'e' * 256))
        self.assertEqual(0, accepted.code, accepted.lines)
        self.graph()

    def test_caller_context_changes_nothing_but_the_receipt(self):
        seen = []
        real = external_cli.subprocess.run

        def run(vector, **kwargs):
            seen.append((vector, kwargs['env']))
            return real(vector, **kwargs)

        observed = []
        with patch.object(external_cli.subprocess, 'run', side_effect=run), \
                patch('camayoc_cli.grant.observe', side_effect=lambda *a: observed.append(a) or a[1]):
            receipts, outputs = [], []
            for caller in (None, CALLER):
                self.receipts.unlink(missing_ok=True)
                outcome = interfaces.call('brief.rikuy-pin', self.args, caller)
                outputs.append((outcome.code, outcome.lines, outcome.data))
                self.assertEqual(0o600, self.receipts.stat().st_mode & 0o777)
                receipts.append(sorted((str(p), str(o)) for _, p, o in Graph().parse(self.receipts, format='nt')
                                       if p not in (Q.receiptFor, Q.assertedAt, Q.receivedAt)))
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(seen[0], seen[1])
        self.assertEqual([('brief.rikuy-pin', self.args)] * 2, observed)
        extra = [(str(C.callerReaction), CALLER[0]), (str(Q.eventId), CALLER[1])]
        self.assertEqual(receipts[1], sorted(receipts[0] + extra))

    def test_evidence_reuse_ignores_the_event(self):
        for event in ('event-1', 'event-2'):
            result = interfaces.call('brief.rikuy-pin', self.args, (CALLER[0], event))
            self.assertEqual(event == 'event-2', json.loads(result.lines[0])['noOp'])
        self.assertEqual(1, len(self.counter.read_text().split()))
        self.assertEqual([('asserted', CALLER[0], 'event-1'), ('asserted', CALLER[0], 'event-2')],
                         self.contexts(self.graph()))

    def test_shape_refuses_half_a_pair(self):
        for predicate in (C.callerReaction, Q.eventId):
            self.receipts.unlink(missing_ok=True)
            interfaces.call('brief.rikuy-pin', self.args, CALLER)
            graph = self.graph()
            graph.remove((None, predicate, None))
            self.assertFalse(validate(graph, shacl_graph=self.shapes())[0])
