"""Native startup with a stub store, independent of released server binaries."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import signal
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from camayoc_cli import desktop, offline


class DesktopStartup(unittest.TestCase):
    def test_cli_imports_and_help(self):
        result = subprocess.run([sys.executable, '-m', 'camayoc_cli', '--help'],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('desktop-mcp', result.stdout)

    def test_stdio_start_provision_discover_stop(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / 'state'
            binary = root / ('quipu-server.exe' if sys.platform == 'win32' else 'quipu-server')
            binary.touch()
            process = Mock()
            process.poll.return_value = None
            process.wait.return_value = 0
            stdin = io.StringIO(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}) + '\n')
            stdout = io.StringIO()
            with patch.dict(os.environ, {'QUIPU_SERVER': 'https://example.invalid'}), \
                    patch.object(desktop, 'state_directory', return_value=state), \
                    patch.object(desktop.sys, 'executable', str(root / 'cy.exe')), \
                    patch.object(desktop.sys, 'stdin', stdin), contextlib.redirect_stdout(stdout), \
                    patch.object(desktop.subprocess, 'Popen', return_value=process) as launch, \
                    patch.object(desktop.quipu, 'Client') as client, \
                    patch.object(desktop.initialize, 'run') as provision:
                self.assertEqual(desktop.main(), 0)
                provision.assert_called_once_with('owner', 'claude-desktop', project=state,
                                                  allow_inline=True)
                client.return_value.health.assert_called_once()
                self.assertTrue(os.environ['QUIPU_SERVER'].startswith('http://127.0.0.1:'))
            self.assertEqual(launch.call_args.args[0][0], str(binary))
            self.assertTrue((state / '.bobbin/config.toml').is_file())
            self.assertTrue(json.loads(stdout.getvalue())['result']['tools'])
            process.terminate.assert_called_once()
            process.wait.assert_called_once_with(timeout=5)
            with (state / 'desktop.lock').open('a+b') as stream:
                with desktop.locking.exclusive(stream, blocking=False):
                    pass

    def test_native_queue_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'queue.jsonl'
            first = {'text': 'A decision with Unicode: café'}
            second = {'text': 'Next decision'}
            self.assertEqual(offline.enqueue(first, path=path), 1)
            self.assertEqual(offline.enqueue(second, path=path), 2)
            self.assertEqual(offline.head(path), first)
            offline.acknowledge(path, first)
            self.assertEqual(offline.head(path), second)
            offline.acknowledge(path, second)
            self.assertIsNone(offline.head(path))
            self.assertEqual(path.read_bytes(), b'')
