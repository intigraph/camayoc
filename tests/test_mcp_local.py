"""Fresh-profile stdio acceptance and controls for managed local memory."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from quipu_bin_guard import QUIPU_SERVER, requires_quipu_server
from camayoc_cli import interfaces, local_store, mcp, quipu, store_guard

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
            # A directory lock comes from an older cy and names no owner: never guess.
            with self.assertRaisesRegex(quipu.QuipuError, 'older cy'):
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


def alive(pid):
    """Whether `pid` still runs. A zombie has ended."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout
    return bool(state.strip()) and not state.strip().startswith('Z')


def gone(pid, seconds=8):
    deadline = time.monotonic() + seconds
    while alive(pid):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


@unittest.skipIf(os.name == 'nt', 'signals and inherited locks are POSIX')
class StoreGuard(unittest.TestCase):
    """The guard with a stand-in server, so every platform with signals runs it."""

    IDLE = 'import time; print("up", flush=True); time.sleep(120)'
    STUBBORN = 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print("up", flush=True); time.sleep(120)'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Path(temp.name)
        self.lock = self.store / store_guard.LOCK

    def start(self, code=IDLE):
        guard = store_guard.Guard(self.store)
        self.addCleanup(guard.close)
        guard.start([sys.executable, '-c', code], self.store, self.store / 'log')
        deadline = time.monotonic() + 10
        while 'up' not in (self.store / 'log').read_text() and time.monotonic() < deadline:
            time.sleep(0.02)
        return guard

    def refused(self, wait=0.2):
        with self.assertRaisesRegex(store_guard.Busy, 'already in use'):
            with store_guard.owned(self.lock, wait=wait):
                pass

    def test_a_normal_end_stops_the_server_and_removes_the_lock(self):
        guard = self.start()
        # A signal to the client's group must not cut the server's orderly stop short.
        self.assertNotEqual(os.getpgid(0), os.getpgid(guard.pid))
        self.refused()
        guard.close()
        self.assertFalse(alive(guard.pid))
        self.assertFalse(self.lock.exists())

    def test_a_server_that_ignores_the_request_is_killed(self):
        guard = self.start(self.STUBBORN)
        guard.close()
        self.assertFalse(alive(guard.pid))

    def test_a_lock_file_without_an_owner_is_taken_whatever_its_age(self):
        self.lock.write_text('')
        with store_guard.owned(self.lock, wait=0):
            self.refused(wait=0)
        for age in (0, 10 ** 9):
            self.lock.write_text('')
            os.utime(self.lock, (time.time() - age,) * 2)
            with store_guard.owned(self.lock, wait=0):
                pass

    def test_an_old_lock_with_a_live_owner_is_refused(self):
        self.start()
        os.utime(self.lock, (0, 0))
        self.refused()

    def test_a_server_that_outlives_its_guard_keeps_the_store_closed(self):
        guard = self.start()
        guard.process.kill()
        guard.process.wait()
        self.assertTrue(alive(guard.pid))
        self.refused()
        os.kill(guard.pid, signal.SIGKILL)
        with store_guard.owned(self.lock):
            pass

    def test_a_new_session_waits_for_the_last_one_to_finish_stopping(self):
        guard = self.start(self.STUBBORN)
        guard.terminate()
        with store_guard.owned(self.lock):
            self.assertFalse(alive(guard.pid))

    def test_a_server_that_cannot_start_is_reported_and_leaves_no_lock(self):
        guard = store_guard.Guard(self.store)
        with self.assertRaises(quipu.QuipuError):
            guard.start([str(self.store / 'missing')], self.store, self.store / 'log')
        guard.close()
        self.assertFalse(self.lock.exists())


@unittest.skipIf(os.name == 'nt', 'signals and process groups are POSIX')
@requires_quipu_server
class ClientEnds(unittest.TestCase):
    """Stdio sessions one after the other, ended the way MCP clients end them."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.store = self.home / 'store'

    def open(self):
        env = {'PATH': os.environ['PATH'], 'HOME': str(self.home), 'PYTHONPATH': str(ROOT),
               'QUIPU_SERVER_BIN': QUIPU_SERVER, 'CAMAYOC_ALLOW_INLINE_MATERIALIZE': '1'}
        proc = subprocess.Popen([sys.executable, '-m', 'camayoc_cli', 'mcp', '--data-dir', str(self.store)],
                                env=env, cwd=self.home, text=True, start_new_session=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def clean():
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                pipe.close()
        self.addCleanup(clean)
        return proc

    def ask(self, proc, message):
        proc.stdin.write(json.dumps(message) + '\n')
        proc.stdin.flush()
        line = proc.stdout.readline()
        self.assertTrue(line, 'cy mcp did not answer')
        return json.loads(line)['result']

    def server(self):
        return int((self.store / '.quipu/server.pid').read_text())

    def test_sessions_follow_each_other_however_the_last_one_ended(self):
        first = self.open()
        self.ask(first, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
        recorded = self.ask(first, request(2, 'record_decision', {
            'door': 'two-way', 'chose': 'Keep notes here.', 'by': BASE + 'person',
            'about': BASE + 'assistant', 'topic': 'notes'}))
        self.assertFalse(recorded['isError'], recorded)
        iri = recorded['structuredContent']['iri']
        ends = [
            # Codex closes the input and signals the process group at once.
            lambda p: (p.stdin.close(), os.killpg(p.pid, signal.SIGTERM)),
            lambda p: os.killpg(p.pid, signal.SIGKILL),
            lambda p: p.stdin.close(),
        ]
        current = first
        for end in ends:
            server = self.server()
            self.assertTrue(alive(server))
            end(current)
            # The next session starts at once, with no pause and no unlock.
            current = self.open()
            recalled = self.ask(current, request(3, 'recall_decision', {'topic': 'notes'}))
            self.assertIn(iri, str(recalled))
            self.assertFalse(alive(server), 'the last session left its server behind')
        server = self.server()
        # A second client while one is open is refused and disturbs nothing.
        second = self.open()
        self.assertEqual(3, second.wait(timeout=30))
        self.assertIn('already in use', second.stderr.read())
        self.assertIn(iri, str(self.ask(current, request(4, 'recall_decision', {'topic': 'notes'}))))
        self.assertEqual(server, self.server())
        os.killpg(current.pid, signal.SIGTERM)
        self.assertTrue(gone(server))
        with store_guard.owned(self.store / store_guard.LOCK):
            pass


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
            with store_guard.owned(store / store_guard.LOCK, wait=0):
                pass  # free again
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
