"""Bundled memory starts without the parent process's routing overrides."""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from camayoc_cli import desktop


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
            (state / ('quipu-server.exe' if sys.platform == 'win32' else 'quipu-server')).touch()
            env = dict(overrides, HOME=str(state), USERPROFILE=str(state),
                       QUIPU_SERVER='https://parent.invalid', QUIPU_AGENT='parent',
                       UNRELATED_SENTINEL='preserved')
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(sys, 'executable', str(state / 'cy.exe')),
                patch.object(sys, 'stdin', io.StringIO()),
                patch.object(desktop.socket, 'socket') as socket,
                patch.object(desktop.secrets, 'token_urlsafe', return_value='dummy-token'),
                patch.object(desktop.quipu, 'Client'),
                patch.object(desktop.initialize, 'run'),
            ):
                socket.return_value.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 12345)
                self.assertEqual(desktop.run(state, guard), 0)
                guard.start.assert_called_once()
