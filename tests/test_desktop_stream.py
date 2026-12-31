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
    def exchange(self, frames):
        """Serve frames in one isolated session: one startup, no memory writes."""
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
                patch.object(desktop.initialize, 'run') as setup,
                patch.object(memory, 'add_topic') as add_topic,
                patch.object(memory, 'record') as record,
                patch.object(memory, 'record_or_queue') as queue,
            ):
                socket.return_value.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 12345)
                self.assertEqual(desktop.run(state, guard), 0)
                self.assertEqual(stdin.read(), '')
                guard.start.assert_called_once()
                client.return_value.health.assert_called_once()
                setup.assert_called_once()
                add_topic.assert_not_called()
                record.assert_not_called()
                queue.assert_not_called()
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    def assert_discovery(self, reply, request_id):
        self.assertIs(type(reply['id']), type(request_id))
        self.assertEqual(reply, {'jsonrpc': '2.0', 'id': request_id, 'result': {
            'tools': json.loads(mcp.TOOLS.read_text())['tools']}})

    def test_recovery_after_bad_json(self):
        frames = [
            '{',
            json.dumps({'jsonrpc': '2.0', 'method': 'tools/call', 'params': {
                'name': 'record_decision', 'arguments': {'topic': 'silent'}}}),
            json.dumps({'jsonrpc': '2.0', 'id': 'bad-call', 'method': 'tools/call', 'params': []}),
            json.dumps({'jsonrpc': '2.0', 'id': 0, 'method': 'tools/list'}),
        ]
        replies = self.exchange(frames)
        self.assertEqual(len(replies), 3)
        parse, malformed, discovery = replies
        self.assertEqual(parse, {'jsonrpc': '2.0', 'id': None, 'error': {
            'code': -32700, 'message': 'parse error'}})
        self.assertEqual(malformed['id'], 'bad-call')
        self.assertIs(malformed['result']['isError'], True)
        self.assert_discovery(discovery, 0)

    def test_numeric_and_string_ids_stay_distinct(self):
        replies = self.exchange([
            json.dumps({'jsonrpc': '2.0', 'id': 0, 'method': 'tools/list'}),
            json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized'}),
            json.dumps({'jsonrpc': '2.0', 'id': '0', 'method': 'tools/list'}),
        ])
        self.assertEqual(len(replies), 2)
        self.assert_discovery(replies[0], 0)
        self.assert_discovery(replies[1], '0')

    def test_recovery_after_consecutive_bad_json(self):
        replies = self.exchange([
            '{',
            '{"jsonrpc": "2.0", "id": 7, "method": ',
            json.dumps({'jsonrpc': '2.0', 'id': 'after', 'method': 'tools/list'}),
        ])
        self.assertEqual(len(replies), 3)
        for reply in replies[:2]:
            self.assertEqual(reply, {'jsonrpc': '2.0', 'id': None, 'error': {
                'code': -32700, 'message': 'parse error'}})
        self.assert_discovery(replies[2], 'after')
