"""Desktop stdio keeps request IDs aligned across damaged input."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from camayoc_cli import desktop, mcp, memory


class DesktopStream(unittest.TestCase):
    def test_recovery_after_bad_json(self):
        frames = [
            '{',
            json.dumps({'jsonrpc': '2.0', 'method': 'tools/call', 'params': {
                'name': 'record_decision', 'arguments': {'topic': 'silent'}}}),
            json.dumps({'jsonrpc': '2.0', 'id': 'bad-call', 'method': 'tools/call', 'params': []}),
            json.dumps({'jsonrpc': '2.0', 'id': 0, 'method': 'tools/list'}),
        ]
        stdin = io.StringIO('\n'.join(frames) + '\n')
        stdout = io.StringIO()
        guard = Mock()
        guard.start.return_value.poll.return_value = None
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            (state / ('quipu-server.exe' if sys.platform == 'win32' else 'quipu-server')).touch()
            with (
                patch.dict(os.environ, clear=True),
                patch.object(sys, 'executable', str(state / 'cy.exe')),
                patch.object(sys, 'stdin', stdin),
                patch.object(sys, 'stdout', stdout),
                patch.object(desktop.socket, 'socket') as socket,
                patch.object(desktop.quipu, 'Client') as client,
                patch.object(desktop.initialize, 'run'),
                patch.object(memory, 'add_topic') as add_topic,
                patch.object(memory, 'record') as record,
                patch.object(memory, 'record_or_queue') as queue,
            ):
                socket.return_value.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 12345)
                self.assertEqual(desktop.run(state, guard), 0)
                self.assertEqual(stdin.read(), '')
                client.return_value.health.assert_called_once()
                add_topic.assert_not_called()
                record.assert_not_called()
                queue.assert_not_called()

        replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual(len(replies), 3)
        parse, malformed, discovery = replies
        self.assertEqual(parse, {'jsonrpc': '2.0', 'id': None, 'error': {
            'code': -32700, 'message': 'parse error'}})
        self.assertEqual(malformed['id'], 'bad-call')
        self.assertIs(malformed['result']['isError'], True)
        self.assertIs(type(discovery['id']), int)
        self.assertEqual(discovery['id'], 0)
        self.assertEqual(discovery['result']['tools'], json.loads(mcp.TOOLS.read_text())['tools'])
