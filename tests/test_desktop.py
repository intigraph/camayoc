"""Desktop discovery and dispatch must enforce the same memory-only boundary."""
import json
import unittest
from unittest.mock import patch

from camayoc_cli import desktop, mcp, memory


class DesktopTools(unittest.TestCase):
    def test_notifications_do_not_get_replies(self):
        self.assertIsNone(desktop.handle({'method': 'tools/list'}))

    def test_malformed_call_does_not_crash(self):
        for params in ([], 'bad', {'name': 'record_decision', 'arguments': []}):
            result = desktop.handle({'id': 5, 'method': 'tools/call', 'params': params})
            self.assertTrue(result['result']['isError'])

    def assert_invalid_then_list(self, handle, method, params):
        request = {'jsonrpc': '2.0', 'method': method, 'params': params}
        self.assertIsNone(handle(request))
        reply = handle(dict(request, id=0))
        self.assertEqual(reply['jsonrpc'], '2.0')
        self.assertEqual(reply['id'], 0)
        self.assertEqual(reply['error']['code'], -32602)
        self.assertTrue(reply['error']['message'])
        self.assertNotIn('result', reply)
        listed = handle({'id': 'next', 'method': 'tools/list'})
        self.assertEqual(listed['id'], 'next')
        self.assertTrue(listed['result']['tools'])

    def test_invalid_names_stop_before_routing(self):
        with patch.object(mcp, '_routes') as routes, patch.object(mcp, 'handle') as dispatch, \
                patch.object(memory, 'add_topic') as write:
            for name in ([], {}, None, False, 7):
                with self.subTest(name=name):
                    self.assert_invalid_then_list(desktop.handle, 'tools/call', {
                        'name': name, 'arguments': {'topic': 'new-topic'}})
            routes.assert_not_called()
            dispatch.assert_not_called()
            write.assert_not_called()

    def test_invalid_initialize_params_leave_discovery_available(self):
        with patch.object(mcp, 'tools', return_value=[{'name': 'record_decision'}]), \
                patch('camayoc_cli.local_store.active') as active, patch.object(mcp, 'call') as call:
            for handle in (desktop.handle, mcp.handle):
                for params in ([1], [], 'bad', 0, True, None):
                    with self.subTest(handler=handle.__module__, params=params):
                        self.assert_invalid_then_list(handle, 'initialize', params)
            active.assert_not_called()
            call.assert_not_called()

    def test_initialize_defaults_and_client_version(self):
        with patch('camayoc_cli.local_store.active', return_value=False):
            request = {'id': 1, 'method': 'initialize'}
            self.assertEqual(desktop.handle(request)['result']['protocolVersion'], mcp.PROTOCOL)
            request['params'] = {'protocolVersion': '2025-03-26'}
            self.assertEqual(desktop.handle(request)['result']['protocolVersion'], '2025-03-26')

    def test_exact_memory_surface_without_loading_interfaces(self):
        with patch('camayoc_cli.interfaces.definitions', side_effect=AssertionError('interface loaded')):
            result = desktop.handle({'id': 1, 'method': 'tools/list'})
        expected = json.loads(mcp.TOOLS.read_text())['tools']
        self.assertEqual(result['result']['tools'], expected)

    def test_hidden_interface_call_is_refused_before_dispatch(self):
        with patch.object(mcp, 'handle', side_effect=AssertionError('dispatched')):
            result = desktop.handle({'id': 2, 'method': 'tools/call',
                                     'params': {'name': 'job_run', 'arguments': {}}})
        self.assertTrue(result['result']['isError'])

    def test_topic_refusal_is_not_hidden_by_record(self):
        with patch.object(memory, 'add_topic', return_value=memory.Outcome(2, ['topic refused'])), \
                patch.object(mcp, 'handle', side_effect=AssertionError('dispatched')):
            result = desktop.handle({'id': 3, 'method': 'tools/call', 'params': {
                'name': 'record_decision', 'arguments': {'topic': 'new-topic'}}})
        self.assertTrue(result['result']['isError'])
        self.assertIn('topic refused', result['result']['content'][0]['text'])

    def test_dry_run_does_not_register_topic(self):
        with patch.object(memory, 'add_topic', side_effect=AssertionError('write')), \
                patch.object(mcp, 'handle', return_value={'result': 'dry'}) as dispatch:
            desktop.handle({'id': 4, 'method': 'tools/call', 'params': {
                'name': 'record_decision', 'arguments': {'topic': 'new', 'dry_run': True}}})
        dispatch.assert_called_once()


class DesktopState(unittest.TestCase):
    def test_macos_path_unchanged(self):
        from pathlib import Path
        with patch.object(desktop.sys, 'platform', 'darwin'), \
                patch.object(Path, 'home', return_value=Path('/Users/example')):
            self.assertEqual(desktop.state_directory(), Path('/Users/example/Library/Application Support/Camayoc'))

    def test_windows_appdata(self):
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(desktop.sys, 'platform', 'win32'), \
                patch.dict(desktop.os.environ, {'APPDATA': tmp}):
            self.assertEqual(desktop.state_directory(), Path(tmp) / 'Camayoc')

    def test_windows_missing_or_relative_appdata_refused(self):
        for value in ('', 'relative'):
            with patch.object(desktop.sys, 'platform', 'win32'), \
                    patch.dict(desktop.os.environ, {'APPDATA': value}):
                with self.assertRaises(desktop.quipu.QuipuError):
                    desktop.state_directory()
