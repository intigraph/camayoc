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
import uuid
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
ATTEMPTS = ('3f2b8c1e-5d47-4a90-8e6b-0c9d1f2a3b4c', '9a0b1c2d-3e4f-4051-a263-7485960718f9')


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
        os.environ.pop('CAMAYOC_GRANT', None)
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

    @patch.dict(os.environ, CAMAYOC_GRANT='synthetic')
    def test_fixture_isolates_and_restores_the_grant(self):
        fixture = BriefTests()
        try:
            fixture.setUp()
            self.assertNotIn('CAMAYOC_GRANT', os.environ)
        finally:
            fixture.doCleanups()
        self.assertEqual('synthetic', os.environ['CAMAYOC_GRANT'])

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

    def attempts(self, graph):
        """(receipt, outcome, no-op, reaction, event, attempt) for every receipt of the command."""
        rows = []
        for call in graph.subjects(Q.callsCommand, URIRef('urn:camayoc:command:brief.rikuy-pin')):
            rec = graph.value(predicate=Q.receiptFor, object=call)
            rows.append((str(rec), *(None if v is None else str(v) for v in (
                graph.value(rec, Q.callOutcome), graph.value(rec, B.noOp), graph.value(rec, C.callerReaction),
                graph.value(rec, Q.eventId), graph.value(rec, C.callerAttempt)))))
        return rows

    def attempt_flags(self, attempt):
        return ('--caller-reaction', CALLER[0], '--caller-event', CALLER[1], '--caller-attempt', attempt)

    def test_attempt_is_recorded_on_asserted_noop_and_rejected_receipts(self):
        ids = [str(uuid.uuid4()) for _ in range(5)]
        self.assertEqual(0, self.cy(*self.attempt_flags(ids[0]), 'rikuy-pin', self.args['tag'])[0])
        self.assertEqual(0, self.cy(*self.attempt_flags(ids[1]), 'rikuy-pin', self.args['tag'])[0])
        self.assertEqual(2, self.cy(*self.attempt_flags(ids[2]), 'rikuy-pin', 'bad-tag')[0])
        self.configure('not JSON')
        self.assertEqual(2, self.cy(*self.attempt_flags(ids[3]), 'rikuy-pin', 'rikuy-v2.0.0')[0])
        self.config.unlink()
        self.assertEqual(2, self.cy(*self.attempt_flags(ids[4]), 'rikuy-pin', self.args['tag'])[0])
        rows = {row[5]: row[1:5] for row in self.attempts(self.graph())}
        self.assertEqual({ids[0]: ('asserted', 'false', *CALLER), ids[1]: ('asserted', 'true', *CALLER),
                          **{i: ('rejected', None, *CALLER) for i in ids[2:]}}, rows)

    def test_retries_of_one_event_keep_separate_receipts(self):
        # A refused attempt and its repeat share the pair; only the attempt tells them apart.
        self.assertEqual(2, interfaces.call('brief.rikuy-pin', {}, (*CALLER, ATTEMPTS[0])).code)
        self.assertEqual(0, interfaces.call('brief.rikuy-pin', self.args, (*CALLER, ATTEMPTS[1])).code)
        rows = self.attempts(self.graph())
        self.assertEqual([('rejected', ATTEMPTS[0]), ('asserted', ATTEMPTS[1])],
                         sorted(((r[1], r[5]) for r in rows), reverse=True))
        self.assertEqual(2, len({r[0] for r in rows}))
        # The attempt is never the receipt identity.
        self.assertFalse({r[0] for r in rows} & {'urn:uuid:' + a for a in ATTEMPTS})

    def test_attempt_gives_no_idempotency_or_reuse_authority(self):
        # Same attempt value, different arguments: both run, each with its own receipt.
        for tag in ('rikuy-v1.2.3', 'rikuy-v1.2.4'):
            self.assertEqual(0, interfaces.call('brief.rikuy-pin', {'tag': tag}, (*CALLER, ATTEMPTS[0])).code)
        self.assertEqual(2, len(self.counter.read_text().split()))
        self.assertEqual(2, len({r[0] for r in self.attempts(self.graph())}))

    def test_attempt_changes_nothing_but_the_receipt(self):
        seen, observed, outputs, receipts = [], [], [], []
        real = external_cli.subprocess.run

        def run(vector, **kwargs):
            seen.append((vector, kwargs['env']))
            return real(vector, **kwargs)

        with patch.object(external_cli.subprocess, 'run', side_effect=run), \
                patch('camayoc_cli.grant.observe', side_effect=lambda *a: observed.append(a) or a[1]):
            for caller in (CALLER, (*CALLER, ATTEMPTS[0])):
                self.receipts.unlink(missing_ok=True)
                outcome = interfaces.call('brief.rikuy-pin', self.args, caller)
                outputs.append((outcome.code, outcome.lines, outcome.data))
                self.assertEqual(0o600, self.receipts.stat().st_mode & 0o777)
                receipts.append(sorted((str(p), str(o)) for _, p, o in Graph().parse(self.receipts, format='nt')
                                       if p not in (Q.receiptFor, Q.assertedAt, Q.receivedAt)))
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(seen[0], seen[1])
        self.assertEqual([('brief.rikuy-pin', self.args)] * 2, observed)
        self.assertEqual(receipts[1], sorted(receipts[0] + [(str(C.callerAttempt), ATTEMPTS[0])]))

    def test_invalid_or_incomplete_attempt_never_runs_or_is_stored(self):
        good = ATTEMPTS[0]
        bad = [(*CALLER, value) for value in (
            None, '', good.upper(), good.replace('-', ''), '{' + good + '}', 'urn:uuid:' + good, good + '\n', ' ' + good,
            good[:-1], good + '0', good[:14] + '1' + good[15:], good[:19] + 'c' + good[20:], good[:-1] + '\u0661',
            '00000000-0000-0000-0000-000000000000', uuid.UUID(good), 4, [good])]
        bad += [(None, None, good), (CALLER[0], None, good), (None, CALLER[1], good), ('', CALLER[1], good),
                (CALLER[0], 'a b', good), (*CALLER, good, good), {'attempt': good}]
        with patch.object(external_cli.subprocess, 'run') as run:
            for caller in bad:
                with self.subTest(caller=caller):
                    self.receipts.unlink(missing_ok=True)
                    self.lookup.reset_mock()
                    result = interfaces.call('brief.rikuy-pin', self.args, caller)
                    self.assertEqual((2, ['REFUSED: invalid caller context']), (result.code, result.lines))
                    self.lookup.assert_not_called()
                    graph = Graph().parse(self.receipts, format='nt')
                    self.assertEqual([('rejected', None, None, None, None)], [r[1:] for r in self.attempts(graph)])
                    self.assertEqual([Literal('validation')], list(graph.objects(None, Q.callRejectionReason)))
                    self.assertNotIn(good, self.receipts.read_text())
            pair = ('--caller-reaction', CALLER[0], '--caller-event', CALLER[1])
            for flags in (('--caller-attempt', good), (*pair[:2], '--caller-attempt', good),
                          (*pair[2:], '--caller-attempt', good), (*pair, '--caller-attempt='),
                          (*pair, '--caller-attempt', good.upper())):
                with self.subTest(flags=flags):
                    code, _, err = self.cy(*flags, 'rikuy-pin', self.args['tag'])
                    self.assertEqual((2, 'REFUSED: invalid caller context\n'), (code, err))
            run.assert_not_called()
        self.assertFalse(self.counter.exists())
        self.graph()

    def test_interface_help_advertises_the_attempt_option(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as stop:
            cli.main(['brief', '--help'])
        self.assertEqual(0, stop.exception.code)
        self.assertIn('--caller-attempt', out.getvalue())

    def test_shape_accepts_an_attempt_only_with_a_complete_pair(self):
        interfaces.call('brief.rikuy-pin', self.args, (*CALLER, ATTEMPTS[0]))
        rec = next(self.graph().subjects(C.callerAttempt, None))
        term = C.callerAttempt

        def broken(change):
            graph = self.graph()
            change(graph)
            return validate(graph, shacl_graph=self.shapes())[0]

        self.assertTrue(broken(lambda g: None))
        self.assertTrue(broken(lambda g: g.remove((rec, term, None))))
        for predicate in (C.callerReaction, Q.eventId):
            self.assertFalse(broken(lambda g: g.remove((rec, predicate, None))))
        self.assertFalse(broken(lambda g: [g.remove((rec, p, None)) for p in (C.callerReaction, Q.eventId)]))
        self.assertFalse(broken(lambda g: g.add((rec, term, Literal(ATTEMPTS[1])))))
        for value in (ATTEMPTS[0].upper(), 'x', ATTEMPTS[0][:14] + '1' + ATTEMPTS[0][15:]):
            self.assertFalse(broken(lambda g: g.set((rec, term, Literal(value)))))
        self.assertFalse(broken(lambda g: g.set((rec, term, URIRef('urn:uuid:' + ATTEMPTS[0])))))
