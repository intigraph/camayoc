"""Fresh-profile stdio acceptance and controls for managed local memory."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from quipu_bin_guard import QUIPU_SERVER, requires_quipu_server
from camayoc_cli import interfaces, local_store, mcp, quipu

ROOT = Path(__file__).resolve().parents[1]
BASE = 'https://w3id.org/intigraph/local/'


def request(mid, name, arguments):
    return {'jsonrpc': '2.0', 'id': mid, 'method': 'tools/call',
            'params': {'name': name, 'arguments': arguments}}


class LocalControls(unittest.TestCase):
    def test_plain_install_hides_and_refuses_interfaces_existing_config_opts_in(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'HOME': temp}, clear=True):
            self.assertFalse(any(t['name'].startswith('brief_') for t in mcp.tools()))
            with patch.object(interfaces, 'call') as call:
                self.assertEqual(2, mcp.call('brief_rikuy_pin', {}).code)
                call.assert_not_called()
            config = Path(temp) / '.config/camayoc/interfaces'
            config.mkdir(parents=True)
            (config / 'brief.toml').write_text('')
            self.assertIn('brief_rikuy_pin', {t['name'] for t in mcp.tools()})

    def test_explicit_endpoint_never_initializes(self):
        with patch.dict(os.environ, {'QUIPU_SERVER': 'https://example.org'}, clear=True):
            with patch.object(local_store.initialize, 'run') as run:
                with local_store.session():
                    self.assertFalse(local_store.active())
                run.assert_not_called()
                with self.assertRaisesRegex(quipu.QuipuError, 'not both'):
                    with local_store.session('/unused'):
                        pass

    def test_lock_and_legacy_store_are_preserved(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            project = Path(temp)
            lock = project / '.mcp-lock'
            lock.mkdir()
            with self.assertRaisesRegex(quipu.QuipuError, 'already in use'):
                with local_store.session(temp):
                    pass
            self.assertTrue(lock.is_dir())
            lock.rmdir()
            (project / '.quipu').mkdir()
            with self.assertRaisesRegex(quipu.QuipuError, 'Existing store'):
                with local_store.session(temp):
                    pass
            self.assertTrue((project / '.quipu').is_dir())
            self.assertFalse(lock.exists())
            self.assertFalse((project / 'memory.json').exists())

    def test_bad_record_does_not_register_topic_and_dry_run_is_read_only(self):
        with patch.object(local_store, '_active', True), patch.object(mcp.memory, 'add_topic') as add:
            self.assertEqual(2, mcp.call('record_decision', {'topic': 'new'}).code)
            mcp.call('record_decision', {'topic': 'new', 'dry_run': True})
            add.assert_not_called()


@requires_quipu_server
class LocalAcceptance(unittest.TestCase):
    def test_fresh_stdio_decision_directive_and_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp)
            env = {key: value for key, value in os.environ.items()
                   if key in ('PATH', 'SYSTEMROOT', 'WINDIR', 'TMP', 'TEMP')}
            env.update(HOME=temp, USERPROFILE=temp, PYTHONPATH=str(ROOT),
                       XDG_DATA_HOME=str(project / 'data'), QUIPU_SERVER_BIN=QUIPU_SERVER)
            store = project / 'data/camayoc'
            # Set the override too, so this acceptance uses the same path on every OS.
            env['CAMAYOC_DATA_DIR'] = str(store)
            # CI's pinned quipu-server may predate deferred loads; accept inline explicitly.
            env['CAMAYOC_ALLOW_INLINE_MATERIALIZE'] = '1'
            calls = [{'id': 1, 'method': 'initialize'}, {'id': 2, 'method': 'tools/list'},
                     request(3, 'record_decision', {'door': 'two-way', 'chose': 'Use a private local store.',
                         'by': BASE + 'person', 'about': BASE + 'assistant', 'topic': 'lease'}),
                     request(4, 'recall_decision', {'topic': 'lease'}),
                     request(5, 'record_directive', {'rule': 'Ask before sharing documents.',
                         'issuedBy': BASE + 'person', 'appliesTo': BASE + 'assistant', 'topic': 'privacy'}),
                     request(6, 'recall_directive', {'appliesTo': BASE + 'assistant'})]
            def session(requests):
                proc = subprocess.run([sys.executable, '-m', 'camayoc_cli', 'mcp'],
                    input=''.join(json.dumps(r) + '\n' for r in requests), env=env, cwd=temp,
                    capture_output=True, text=True, timeout=45)
                self.assertEqual(0, proc.returncode, proc.stderr)
                return {r['id']: r['result'] for r in map(json.loads, proc.stdout.splitlines())}
            self.assertFalse((store / '.quipu/store.db').exists())
            results = session(calls)
            self.assertTrue((store / '.quipu/store.db').is_file())
            self.assertFalse((store / '.mcp-lock').exists())
            self.assertFalse(any(t['name'].startswith('brief_') for t in results[2]['tools']))
            for mid in (3, 4, 5, 6):
                self.assertFalse(results[mid]['isError'], results[mid])
            self.assertEqual('recorded', results[3]['structuredContent']['status'])
            self.assertTrue(results[3]['structuredContent']['iri'].startswith(BASE))
            self.assertIn('Use a private local store.', str(results[4]))
            self.assertIn('Ask before sharing documents.', str(results[6]))
            self.assertIn(BASE + 'person', results[1]['instructions'])
            restored = session([request(7, 'recall_decision', {'topic': 'lease'})])
            self.assertIn('Use a private local store.', str(restored[7]))
            print('local MCP: absent store -> created; decision recorded -> recalled after restart; home/job tools=0')
