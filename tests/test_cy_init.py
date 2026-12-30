"""A fresh installed CLI store must support memory without manual shape loads."""
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from test_cy_cli import free_port, run_cy
from quipu_bin_guard import QUIPU_SERVER, requires_quipu_server
from camayoc_cli import desktop, initialize, quipu

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from init_resources import payload


class ResourceTests(unittest.TestCase):
    def test_wheel_resources_match_sources(self):
        self.assertEqual(payload(), json.loads((ROOT / 'camayoc_cli/data/init-resources.json').read_text()))

    def test_gate_requires_structured_source_kind_refusal(self):
        client = mock.Mock()
        for result in ({}, {'conforms': True}, {'conforms': False},
                       {'conforms': False, 'issues': [{'path': 'label'}]},
                       {'conforms': True, 'issues': [{'path': 'sourceKind'}]}):
            client._request.return_value = result
            with self.subTest(result=result), self.assertRaises(quipu.QuipuError):
                initialize.prove_gate(client)
        client._request.return_value = {'conforms': False, 'issues': [{'path': 'sourceKind'}]}
        initialize.prove_gate(client)
        for error in (quipu.Unreachable('offline'), quipu.QuipuError('HTTP 401')):
            client._request.side_effect = error
            with self.assertRaises(quipu.QuipuError):
                initialize.prove_gate(client)

    def test_remote_unreachable_does_not_start(self):
        client = mock.Mock(base='https://store.example')
        client.health.side_effect = quipu.Unreachable('offline')
        with tempfile.TemporaryDirectory() as project, mock.patch.object(subprocess, 'Popen') as start:
            with self.assertRaisesRegex(quipu.QuipuError, 'remote store'):
                initialize.ensure_server(client, Path(project))
            start.assert_not_called()

    def test_portless_loopback_does_not_start_or_create_state(self):
        for host in ('localhost', '127.0.0.1'):
            for suffix in ('', '/'):
                with self.subTest(host=host, suffix=suffix), tempfile.TemporaryDirectory() as temp:
                    project = Path(temp)
                    client = mock.Mock(base=f'http://{host}{suffix}')
                    client.health.side_effect = quipu.Unreachable('offline')
                    env = {'HOME': temp, 'QUIPU_AUTH_TOKEN_FILE': str(project / 'token')}
                    with mock.patch.dict(os.environ, env), mock.patch.object(subprocess, 'Popen') as start:
                        with self.assertRaisesRegex(quipu.QuipuError, 'explicit port'):
                            initialize.ensure_server(client, project)
                        start.assert_not_called()
                    self.assertEqual([], list(project.iterdir()))

    def test_timeout_does_not_start(self):
        client = mock.Mock(base='http://127.0.0.1:3030')
        client.health.side_effect = quipu.TimedOut('unknown')
        with tempfile.TemporaryDirectory() as project, mock.patch.object(subprocess, 'Popen') as start:
            with self.assertRaises(quipu.TimedOut):
                initialize.ensure_server(client, Path(project))
            start.assert_not_called()


def server_defers():
    out = subprocess.run([QUIPU_SERVER, '--version'], capture_output=True, text=True).stdout
    match = re.search(r'(\d+)\.(\d+)\.(\d+)', out)
    return bool(match) and tuple(map(int, match.groups())) >= initialize.DEFERRED_SINCE


VOCAB = '@prefix ex: <urn:ex:> .\nex:Thing a <http://www.w3.org/2002/07/owl#Class> .\n'


class DeferredVocabularyTests(unittest.TestCase):
    """cy init must not derive inline under the quipu writer lock."""

    def client(self, version='0.19.28', load=None, present='0'):
        client = mock.Mock()
        client.query.return_value = [{'n': present}]
        writes = []

        def request(path, body=None):
            if path == '/version':
                if isinstance(version, Exception):
                    raise version
                return {'version': version}
            writes.append((path, body))
            return load if load is not None else {
                'materialize': 'deferred', 'materialization': {'complete': True}}
        client._request.side_effect = request
        return client, writes

    def test_supported_store_gets_a_deferred_load(self):
        client, writes = self.client()
        initialize.load_vocabulary(client, VOCAB, 'ontology/x.ttl')
        self.assertEqual([('/ontology', {'action': 'load', 'name': 'camayoc-x', 'turtle': VOCAB,
                                         'materialize': 'deferred'})], writes)

    def test_present_vocabulary_writes_nothing(self):
        client, writes = self.client(version=AssertionError('no version read needed'), present='1')
        initialize.load_vocabulary(client, VOCAB, 'ontology/x.ttl')
        self.assertEqual([], writes)

    def test_incomplete_materialization_is_a_failure(self):
        for load in ({'materialize': 'deferred', 'materialization': {'complete': False,
                      'error': 'snapshot failed', 'retry': {'action': 'materialize'}}},
                     {'materialize': 'deferred', 'materialization': {}},
                     {'materialize': 'deferred', 'materialization': {'complete': 'true'}}):
            client, _ = self.client(load=load)
            with self.subTest(load=load), self.assertRaisesRegex(quipu.QuipuError, 'incomplete'):
                initialize.load_vocabulary(client, VOCAB, 'ontology/x.ttl')

    def test_desktop_materializes_once_and_requires_explicit_completion(self):
        load = {'materialize': 'deferred', 'materialization': {
            'complete': False, 'retry': {'action': 'materialize'}}}
        for reply in ({'action': 'materialize', 'complete': True},
                      {'action': 'materialize', 'complete': False},
                      {'action': 'materialize', 'complete': 'true'},
                      {'action': 'materialize', 'complete': True, 'error': 'failed'},
                      {}, None, quipu.TimedOut('timeout')):
            with self.subTest(reply=reply):
                client = mock.Mock()
                client._request.side_effect = [{'version': '0.19.27'}, load, reply]
                if reply == {'action': 'materialize', 'complete': True}:
                    self.assertTrue(initialize.load_vocabulary(client, VOCAB, 'x.ttl', desktop=True))
                else:
                    with self.assertRaisesRegex(quipu.QuipuError, 'Desktop memory') as failure:
                        initialize.load_vocabulary(client, VOCAB, 'x.ttl', desktop=True)
                    self.assertNotIn('/ontology', str(failure.exception))
                self.assertEqual(client._request.call_count, 3)
                client._request.assert_called_with('/ontology', {'action': 'materialize'}, timeout=15)

    def test_no_implicit_materialization(self):
        for desktop, can_retry, progress in (
                (False, True, {'complete': False, 'retry': {'action': 'materialize'}}),
                (True, False, {'complete': False, 'retry': {'action': 'materialize'}}),
                (True, True, {'complete': False}),
                (True, True, {'retry': {'action': 'materialize'}})):
            client, writes = self.client(load={'materialize': 'deferred', 'materialization': progress})
            with self.subTest(desktop=desktop, progress=progress), self.assertRaises(quipu.QuipuError):
                initialize.load_vocabulary(client, VOCAB, 'x.ttl', allow_inline=True,
                                           desktop=desktop, can_retry=can_retry)
            self.assertEqual([body['action'] for _, body in writes], ['load'])

    def test_only_exact_desktop_mismatch_requests_restart(self):
        mismatch = 'OWL scratch generation/engine/ontology changed'
        for private, detail, expected in (
                (True, mismatch, initialize.IncompatibleScratch),
                (False, mismatch, quipu.QuipuError),
                (True, mismatch + ' or unknown', quipu.QuipuError)):
            with self.subTest(private=private, detail=detail):
                client = mock.Mock()
                client.query.return_value = [{'n': '0'}]
                progress = {'complete': False, 'error': detail, 'retry': {'action': 'materialize'}}
                client._request.side_effect = [
                    {'version': '0.19.27'},
                    {'materialize': 'deferred', 'materialization': progress},
                    quipu.QuipuError('refused')]
                with self.assertRaises(quipu.QuipuError) as failure:
                    initialize.load_vocabulary(client, VOCAB, 'x.ttl', desktop=private)
                self.assertIs(type(failure.exception), expected)
                if detail == mismatch:
                    self.assertEqual(client._request.call_count, 2)

    def test_desktop_restarts_once_with_old_scratch_preserved(self):
        for outcome in (None, initialize.IncompatibleScratch('again'), InterruptedError()):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as temp:
                state = Path(temp)
                job = state / ('.owl-job-' + 'a' * 64)
                job.mkdir()
                (job / 'snapshot.sqlite').write_bytes(b'prior')
                guard = mock.Mock()
                replacement = mock.Mock()

                def acquire(*args):
                    guard.close.assert_called_once()
                    self.assertTrue(job.exists())
                    return replacement

                def start(path, owner):
                    if owner is guard:
                        raise initialize.IncompatibleScratch('changed')
                    self.assertIs(owner, replacement)
                    self.assertFalse(job.exists())
                    if outcome:
                        raise outcome

                with mock.patch.object(desktop.store_guard, 'Guard', side_effect=acquire), \
                        mock.patch.object(desktop, '_start', side_effect=start) as setup, \
                        mock.patch.object(desktop, '_serve') as serve:
                    if outcome:
                        with self.assertRaises(type(outcome)):
                            desktop.run(state, guard)
                        serve.assert_not_called()
                    else:
                        desktop.run(state, guard)
                        serve.assert_called_once()
                    self.assertEqual(setup.call_count, 2)
                    replacement.close.assert_called_once()
                saved, = state.glob('.previous-owl-job-*')
                self.assertEqual((saved / 'snapshot.sqlite').read_bytes(), b'prior')

    def test_new_capture_during_lock_handoff_is_left_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            job = state / ('.owl-job-' + 'a' * 64)
            job.mkdir()
            snapshot = job / 'snapshot.sqlite'
            snapshot.write_bytes(b'old')
            guard = mock.Mock()

            def replace():
                snapshot.rename(job / 'old')
                snapshot.write_bytes(b'new')

            guard.close.side_effect = replace
            with mock.patch.object(desktop.store_guard, 'Guard'), \
                    mock.patch.object(desktop, '_start', side_effect=initialize.IncompatibleScratch('changed')), \
                    self.assertRaisesRegex(quipu.QuipuError, 'changed during restart'):
                desktop.run(state, guard)
            self.assertEqual(snapshot.read_bytes(), b'new')

    def test_reject_ambiguous_or_linked_scratch(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            job = state / ('.owl-job-' + 'a' * 64)
            job.mkdir()
            other = state / ('.owl-job-' + 'b' * 64)
            other.mkdir()
            with self.assertRaises(quipu.QuipuError):
                desktop._scratch(state)
            if os.name != 'nt':
                other.rmdir()
                job.rmdir()
                job.symlink_to(state)
                with self.assertRaises(quipu.QuipuError):
                    desktop._scratch(state)

    def test_unconfirmed_deferred_load_is_a_failure(self):
        for load in ({}, {'materialized': {'total': 3}}, {'materialize': 'deferred'},
                     {'materialization': {'complete': True}}):
            client, _ = self.client(load=load)
            with self.subTest(load=load), self.assertRaisesRegex(quipu.QuipuError, 'did not confirm'):
                initialize.load_vocabulary(client, VOCAB, 'ontology/x.ttl')

    def test_refused_deferred_load_is_a_failure(self):
        client, _ = self.client(load={'error': 'scheduled OWL materialisation requires a read pool'})
        with self.assertRaisesRegex(quipu.QuipuError, 'refused setup'):
            initialize.load_vocabulary(client, VOCAB, 'ontology/x.ttl')

    def test_store_without_deferred_is_refused_before_any_write(self):
        for version in ('0.17.9', '0.14.1', None, 'dev', quipu.QuipuError('/version failed: HTTP 404')):
            client, writes = self.client(version=version)
            with self.subTest(version=version), \
                    self.assertRaisesRegex(quipu.QuipuError, 'No setup write attempted.*allow-inline-materialize'):
                initialize.load_vocabulary(client, VOCAB, 'ontology/x.ttl')
            self.assertEqual([], writes)

    def test_explicit_flag_falls_back_to_inline_only_without_deferred(self):
        client, writes = self.client(version='0.16.6', load={'materialized': {'total': 3}})
        initialize.load_vocabulary(client, VOCAB, 'ontology/x.ttl', allow_inline=True)
        self.assertEqual([('/ontology', {'action': 'load', 'name': 'camayoc-x', 'turtle': VOCAB})], writes)
        # The flag never downgrades a store that supports deferred loads.
        client, writes = self.client(version='0.18.0')
        initialize.load_vocabulary(client, VOCAB, 'ontology/x.ttl', allow_inline=True)
        self.assertEqual('deferred', writes[0][1]['materialize'])

    def test_inline_environment_switch_is_exact(self):
        for value, expected in (('1', True), (' 1 ', True), ('', False), ('0', False),
                                ('true', False), (None, False)):
            env = {} if value is None else {initialize.INLINE_ENV: value}
            with self.subTest(value=value):
                self.assertIs(expected, initialize.allow_inline_from_env(env))

    def test_cli_flag_reaches_init(self):
        from camayoc_cli import cli
        with mock.patch.object(initialize, 'run', return_value=mock.Mock(code=0, lines=[])) as run, \
                mock.patch.object(cli, '_emit', return_value=0):
            cli.main(['init', '--person', 'p', '--agent', 'a', '--allow-inline-materialize'])
            self.assertIs(True, run.call_args.kwargs['allow_inline'])
            cli.main(['init', '--person', 'p', '--agent', 'a'])
            self.assertIsNone(run.call_args.kwargs['allow_inline'])


@requires_quipu_server
class InitStoreTests(unittest.TestCase):
    def test_fresh_store_rerun_and_record(self):
        self.exercise(False, fresh_token=True)

    def test_core_only_store_gets_memory(self):
        self.exercise(True)

    def exercise(self, preload, fresh_token=False):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp)
            token = project / 'token'
            token.write_text('test-init-credential')
            env = {'QUIPU_SERVER': f'http://127.0.0.1:{free_port()}',
                   'QUIPU_AUTH_TOKEN': '', 'QUIPU_AUTH_TOKEN_FILE': '' if fresh_token else str(token),
                   'QUIPU_SERVER_BIN': QUIPU_SERVER, 'HOME': temp,
                   'XDG_STATE_HOME': str(project / 'state')}
            if not server_defers():
                # CI pins quipu-server releases that predate deferred loads.
                env[initialize.INLINE_ENV] = '1'
            old = Path.cwd()
            os.chdir(project)
            try:
                if preload:
                    with mock.patch.dict(os.environ, env):
                        client = quipu.Client()
                        initialize.ensure_server(client, project)
                        client.knot((ROOT / 'ontology/core.ttl').read_text(), None, 'test', 'core-only')
                        client._request('/shapes', {'action': 'load', 'name': 'camayoc-core',
                            'turtle': (ROOT / 'shapes/core.shapes.ttl').read_text()})
                for _ in range(2):
                    code, out, err = run_cy('init', '--person', 'person-test', '--agent', 'agent-test', env=env)
                    self.assertEqual(0, code, out + err)
                    self.assertIn('gate proved', out)
                if fresh_token:
                    self.assertEqual(0o400, (project / '.config/quipu/token').stat().st_mode & 0o777)
                code, out, err = run_cy('topic', 'add', 'test-topic', env=env)
                self.assertEqual(0, code, out + err)
                code, out, err = run_cy('record', 'decision', '--by', 'person-test', '--about', 'agent-test',
                    '--door', 'two-way', '--topic', 'test-topic', '--chose', 'Use working memory.', env=env)
                self.assertEqual(0, code, out + err)
                self.assertNotIn('queued', out)
                code, out, err = run_cy('recall', 'decision', '--topic', 'test-topic', env=env)
                self.assertEqual(0, code, out + err)
                self.assertIn('Use working memory.', out)
            finally:
                os.chdir(old)
                pid = project / '.quipu/server.pid'
                if pid.exists():
                    os.kill(int(pid.read_text()), 15)
