"""Bundled memory starts without the parent process's routing overrides."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from camayoc_cli import desktop


@contextmanager
def mocked_startup(state, parent, port, session_token):
    """Isolate one launch: a synthetic parent environment, port and session token.

    Yields the mocked client class. No process, socket or store is opened.
    """
    (state / ('quipu-server.exe' if sys.platform == 'win32' else 'quipu-server')).touch()
    env = dict(parent, HOME=str(state), USERPROFILE=str(state))
    with (
        patch.dict(os.environ, env, clear=True),
        patch.object(sys, 'executable', str(state / 'cy.exe')),
        patch.object(sys, 'stdin', io.StringIO()),
        patch.object(desktop.socket, 'socket') as socket,
        patch.object(desktop.secrets, 'token_urlsafe', return_value=session_token),
        patch.object(desktop.quipu, 'Client') as client,
        patch.object(desktop.initialize, 'run'),
    ):
        socket.return_value.__enter__.return_value.getsockname.return_value = ('127.0.0.1', port)
        yield client


class DesktopEnvironment(unittest.TestCase):
    def test_isolates_memory_before_guard_start(self):
        overrides = {
            'QUIPU_SESSION': 'parent-session',
            'QUIPU_AUTH_TOKEN_FILE': 'parent-token-file',
            'SHANTY_AGENT': 'parent-agent',
            'SHANTY_MODEL': 'parent-model',
            'CAMAYOC_PLANE_NS': 'https://parent.invalid/plane/',
            'CAMAYOC_INSTANCE_BASE': 'https://parent.invalid/memory/',
            'CAMAYOC_GRAPH_ROUTES': 'parent-routes.json',
            'CAMAYOC_DATA_DIR': 'parent-store',
        }

        def start(command, cwd, log):
            self.assertEqual(overrides.keys() & os.environ.keys(), set())
            self.assertEqual(os.environ['QUIPU_SERVER'], 'http://127.0.0.1:12345')
            self.assertEqual(os.environ['QUIPU_AGENT'], 'claude-desktop')
            self.assertEqual(os.environ['UNRELATED_SENTINEL'], 'preserved')
            return Mock(poll=Mock(return_value=None))

        guard = Mock()
        guard.start.side_effect = start
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            parent = dict(overrides, QUIPU_SERVER='https://parent.invalid', QUIPU_AGENT='parent',
                          UNRELATED_SENTINEL='preserved')
            with mocked_startup(state, parent, 12345, 'dummy-token'):
                self.assertEqual(desktop.run(state, guard), 0)
                guard.start.assert_called_once()

    def test_parent_tokens_never_reach_guard_client_or_diagnostics(self):
        inline, from_file, session = 'dummy-parent-inline', 'dummy-parent-file', 'dummy-session'
        for exit_code, expected in ((None, 0), (1, 3)):
            with self.subTest(store_exit=exit_code), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp).resolve()
                token_file = state / 'parent-token'
                token_file.write_text(from_file)
                seen = []

                def observe(where):
                    self.assertNotIn('QUIPU_AUTH_TOKEN_FILE', os.environ)
                    self.assertFalse({inline, from_file, str(token_file)} & set(os.environ.values()))
                    seen.append((where, os.environ['QUIPU_AUTH_TOKEN'], desktop.quipu.token()))

                def start(command, cwd, log):
                    observe('guard')
                    self.assertFalse([part for part in command for value in (inline, from_file, session)
                                      if value in part])
                    return Mock(poll=Mock(return_value=exit_code))

                def construct():
                    observe('client')
                    return Mock()

                guard = Mock()
                guard.start.side_effect = start
                parent = {'QUIPU_AUTH_TOKEN': inline, 'QUIPU_AUTH_TOKEN_FILE': str(token_file)}
                output = io.StringIO()
                with (
                    mocked_startup(state, parent, 12345, session) as client,
                    patch.object(desktop, 'state_directory', return_value=state),
                    patch.object(desktop.store_guard, 'Guard', return_value=guard),
                    patch.object(desktop.signal, 'signal'),
                    redirect_stdout(output), redirect_stderr(output),
                ):
                    client.side_effect = construct
                    self.assertEqual(desktop.main(), expected)
                self.assertEqual(seen, [('guard', session, session), ('client', session, session)])
                if expected:
                    self.assertIn('local memory unavailable', output.getvalue())
                for value in (inline, from_file, session):
                    self.assertNotIn(value, output.getvalue())

    def test_second_start_uses_only_its_own_endpoint_and_identity(self):
        launches = (('first', 12345, 'dummy-first'), ('second', 23456, 'dummy-second'))
        # The second launch inherits everything that the first one left behind.
        parent = {'UNRELATED_SENTINEL': 'preserved'}
        with tempfile.TemporaryDirectory() as tmp:
            configs = []
            for (name, port, session), (_, other_port, other_session) in zip(launches, launches[::-1]):
                with self.subTest(launch=name):
                    state = Path(tmp).resolve() / name
                    state.mkdir()
                    seen = []

                    def observe(where):
                        self.assertEqual(os.environ['UNRELATED_SENTINEL'], 'preserved')
                        self.assertEqual(os.environ['QUIPU_AGENT'], 'claude-desktop')
                        for value in os.environ.values():
                            self.assertNotIn(other_session, value)
                            self.assertNotIn(str(other_port), value)
                        seen.append((where, desktop.quipu.server(), desktop.quipu.token()))

                    def start(command, cwd, log):
                        observe('guard')
                        self.assertEqual(command[1:], ['--db', str(state / 'store.db'),
                                                       '--bind', f'127.0.0.1:{port}'])
                        self.assertEqual((cwd, log), (state, state / 'server.log'))
                        return Mock(poll=Mock(return_value=None))

                    def construct():
                        observe('client')
                        return Mock()

                    guard = Mock()
                    guard.start.side_effect = start
                    with mocked_startup(state, parent, port, session) as client:
                        client.side_effect = construct
                        self.assertEqual(desktop.run(state, guard), 0)
                        parent = dict(os.environ)
                    endpoint = f'http://127.0.0.1:{port}'
                    self.assertEqual(seen, [('guard', endpoint, session), ('client', endpoint, session)])
                    configs.append((state / '.bobbin/config.toml', session))
            for config, session in configs:
                self.assertIn(f'auth_token = "{session}"', config.read_text())
