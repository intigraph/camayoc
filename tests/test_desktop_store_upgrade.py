"""Linux store compatibility. Point QUIPU_SERVER_0_14_1, QUIPU_SERVER_0_19_13
and QUIPU_SERVER_0_19_27 at the corresponding quipu-server executables.
"""
from contextlib import closing
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from camayoc_cli import desktop, initialize, memory, planes, quipu, store_guard


def binary(version):
    key = 'QUIPU_SERVER_' + version.replace('.', '_')
    if key not in os.environ:
        raise unittest.SkipTest(f'Set {key} to the Quipu {version} server executable')
    path = Path(os.environ[key]).resolve(strict=True)
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError(f'{key} must name an executable')
    return path


def tool(name, **arguments):
    reply = desktop.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                            'params': {'name': name, 'arguments': arguments}})
    result = reply['result']
    if result.get('isError'):
        raise AssertionError(reply)
    return result['structuredContent']


def recall():
    decisions = tool('recall_decision', about='owner')['rows']
    preferences = tool('recall_preference', person='owner')['rows']
    return [(kind, row['iri'], row['body'])
            for kind, rows in [('decision', decisions), ('preference', preferences)]
            for row in rows]


@unittest.skipUnless(sys.platform == 'linux', 'Linux store-format test')
class DesktopStoreUpgrade(unittest.TestCase):
    def session(self, home, version, action=None, *, starts=1):
        home.mkdir(exist_ok=True)
        server = home / 'quipu-server'
        server.unlink(missing_ok=True)
        server.symlink_to(binary(version))

        env = {'HOME': str(home), 'PATH': os.environ['PATH']}
        bundle = SimpleNamespace(executable=str(home / 'cy'), platform='linux', stdin=())
        with patch.dict(os.environ, env, clear=True), patch.object(desktop, 'sys', bundle):
            state = desktop.state_directory()
            state.mkdir(parents=True, exist_ok=True)
            with closing(store_guard.Guard(state, store_guard.DESKTOP_LOCK)) as guard:
                self.run_session(state, guard, version, action, starts)

    def run_session(self, state, guard, version, action, starts):
        setup = initialize.run
        start = store_guard.Guard.start
        servers = []

        def track_start(owner, *args, **kwargs):
            server = start(owner, *args, **kwargs)
            servers.append(server)
            return server

        def interrupt(*args):
            # The guard reaps the actual server, leaving the database in place.
            self.assertEqual(len(servers), starts)
            os.kill(servers[-1].pid, signal.SIGKILL)
            self.assertEqual(servers[-1].wait(timeout=10), 1)
            raise InterruptedError('killed during setup')

        def on_ready(*args, **kwargs):
            answer = quipu.Client()._request('/version')
            print(f'{Path.home().name} /version: {answer["version"]}', flush=True)
            self.assertEqual(answer['version'], version, answer)
            if action is None:
                with patch.object(initialize, 'register_queries', interrupt):
                    with self.assertRaisesRegex(InterruptedError, 'killed during setup'):
                        setup(*args, **kwargs)
                return
            setup(*args, **kwargs)
            action()

        with patch.object(store_guard.Guard, 'start', track_start), patch.object(
                initialize, 'run', side_effect=on_ready) as started:
            desktop.run(state, guard)
            self.assertEqual(started.call_count, starts)

    def check_gate(self):
        client = quipu.Client()
        ns = memory.ns()
        graph = planes.plane_for('declared')
        with self.assertRaises(quipu.Refused) as refused:
            client.knot(f'''@prefix m: <{ns}> .
                m:invalid a m:Decision ; m:chose "No door" ; m:sourceKind "declared" ;
                    m:decidedBy m:owner ; m:about m:owner ; m:topic m:notes .''',
                        graph, 'claude-desktop', 'upgrade test')
        self.assertIn('--door', str(refused.exception.issues))
        self.assertEqual(client.query(
            f'SELECT ?p FROM <{graph}> WHERE {{ <{ns}invalid> ?p ?o }}'), [])
        with self.assertRaisesRegex(quipu.QuipuError, 'HTTP 400 SHACL validation failed'):
            client._request('/episode', {
                'name': 'missing-door', 'episode_body': 'Invalid decision', 'source': 'test',
                'nodes': [{'name': 'doorless', 'type': 'Decision',
                           'properties': {'sourceKind': 'declared', 'chose': 'No door'}},
                          {'name': 'owner', 'type': 'Person'}],
                'edges': [{'source': 'doorless', 'target': 'owner', 'relation': 'about'}]})
        self.assertEqual(client.query(f'SELECT ?p WHERE {{ <{ns}doorless> ?p ?o }}'), [])

    def exercise(self, old, new, *, starts=1):
        binary(old)
        binary(new)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        home = root / 'upgrade'
        expected = []

        def compare(rows):
            self.assertCountEqual(rows, expected)

        def check():
            compare(recall())

        def decision(topic, body):
            saved = tool('record_decision', by='owner', about='owner', topic=topic,
                         door='two-way', chose=body)
            self.assertEqual(saved['status'], 'recorded')
            expected.append(('decision', saved['iri'], body))

        def seed():
            decision('notes', 'Garder les idées à Zürich.')
            body = 'Thé vert 🍵'
            saved = tool('record_preference', person='owner', topic='tea', context='chat', prefers=body)
            self.assertEqual(saved['status'], 'recorded')
            expected.append(('preference', saved['iri'], body))
            check()

        def upgrade():
            check()
            self.check_gate()
            decision('fruit', 'Choose piñas.')

        self.session(home, old, seed)
        interrupted = shutil.copytree(home, root / 'interrupted')
        self.session(interrupted, new, starts=starts)
        self.session(interrupted, new, check)
        self.session(home, new, upgrade, starts=starts)
        self.session(home, new, check)
        rollback = shutil.copytree(home, root / 'rollback')
        self.session(rollback, old, check, starts=starts)
        self.session(rollback, new, check, starts=starts)

        def negative_control():
            rows = recall()
            self.assertEqual(rows, [])
            with self.assertRaises(AssertionError):
                compare(rows)

        self.session(root / 'empty', new, negative_control)

    def test_0141_to_01913(self):
        self.exercise('0.14.1', '0.19.13')

    def test_0141_to_01927(self):
        self.exercise('0.14.1', '0.19.27')

    def test_01913_to_01927_restarts_and_preserves_memory(self):
        self.exercise('0.19.13', '0.19.27', starts=2)
