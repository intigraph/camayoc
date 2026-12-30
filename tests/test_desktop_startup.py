"""Native startup with a stub store, independent of released server binaries.

`RealStore` alone needs a real `quipu-server`, and is skipped without one.
"""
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

from process_probe import alive, find, gone
from quipu_bin_guard import QUIPU_SERVER, requires_quipu_server
from camayoc_cli import desktop, locking, offline, quipu, store_guard

ROOT = Path(__file__).resolve().parents[1]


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
            guard = Mock()
            guard.start.return_value.poll.return_value = None
            stdin = io.StringIO(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}) + '\n')
            stdout = io.StringIO()
            with patch.dict(os.environ, {'QUIPU_SERVER': 'https://example.invalid'}), \
                    patch.object(desktop, 'state_directory', return_value=state), \
                    patch.object(desktop.sys, 'executable', str(root / 'cy.exe')), \
                    patch.object(desktop.sys, 'stdin', stdin), contextlib.redirect_stdout(stdout), \
                    patch.object(desktop.store_guard, 'Guard', return_value=guard) as owner, \
                    patch.object(desktop.quipu, 'Client') as client, \
                    patch.object(desktop.initialize, 'run') as provision:
                self.assertEqual(desktop.main(), 0)
                provision.assert_called_once_with('owner', 'claude-desktop', project=state,
                                                  allow_inline=True)
                client.return_value.health.assert_called_once()
                self.assertTrue(os.environ['QUIPU_SERVER'].startswith('http://127.0.0.1:'))
            owner.assert_called_once_with(state, 'desktop.lock')
            self.assertEqual(guard.start.call_args.args[0][0], str(binary))
            self.assertTrue((state / '.bobbin/config.toml').is_file())
            self.assertTrue(json.loads(stdout.getvalue())['result']['tools'])
            guard.close.assert_called_once_with()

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


class DesktopGuard(unittest.TestCase):
    """The shared guard on the desktop lock with a stand-in server, on every platform."""

    SERVER = 'import time; time.sleep(120)'
    HOLD = ('import sys; from camayoc_cli import store_guard as g; s = sys.argv[1]; '
            f'o = g.Guard(s, g.DESKTOP_LOCK).start([sys.executable, "-c", {SERVER!r}], s, s + "/log"); '
            'print(o.pid, flush=True); sys.stdin.read()')

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Path(temp.name)
        self.lock = self.store / store_guard.DESKTOP_LOCK

    def test_a_killed_owner_ends_its_server_and_frees_the_lock(self):
        self.owner = subprocess.Popen([sys.executable, '-c', self.HOLD, str(self.store)], text=True,
                                      env={**os.environ, 'PYTHONPATH': str(ROOT)},
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(self.owner.stdout.close)
        self.addCleanup(self.owner.wait, timeout=10)
        self.addCleanup(self.owner.stdin.close)
        self.addCleanup(self.owner.kill)
        self.server = int(self.owner.stdout.readline())
        self.owner.kill()
        # The guard gives the lock back only after it has stopped the server.
        with store_guard.owned(self.lock, wait=10):
            if os.name != 'nt':
                self.assertFalse(alive(self.server))

    @contextlib.contextmanager
    def live_guard(self):
        # Waiting for an intermediate owner leaves the guard free to outlive
        # the directory. Guard.close waits for the process holding the file.
        with contextlib.closing(store_guard.Guard(self.store, store_guard.DESKTOP_LOCK)) as guard:
            guard.start([sys.executable, '-c', self.SERVER], self.store, self.store / 'log')
            yield guard

    def test_a_live_lock_refuses_this_version_and_earlier_ones(self):
        with self.live_guard():
            with self.assertRaisesRegex(quipu.QuipuError, 'already in use'):
                store_guard.Guard(self.store, store_guard.DESKTOP_LOCK)
            with self.lock.open('a+b') as stream, self.assertRaises(OSError):
                with locking.exclusive(stream, blocking=False):  # what earlier versions do
                    pass

    def test_failed_assertion_waits_for_delayed_guard_release(self):
        with contextlib.ExitStack() as stack:
            with self.assertRaisesRegex(AssertionError, 'forced failure'), self.live_guard() as guard:
                # Keep the guard alive past stdin.close until teardown actually waits.
                writer = stack.enter_context(os.fdopen(os.dup(guard.process.stdin.fileno()), 'wb'))
                wait = guard.process.wait

                def release_and_wait(timeout):
                    self.assertGreater(timeout, 0)
                    self.assertIsNone(guard.poll())
                    writer.close()
                    return wait(timeout=timeout)

                stack.enter_context(patch.object(guard.process, 'wait', release_and_wait))
                self.fail('forced failure')
            self.assertIsNotNone(guard.poll())
            with store_guard.owned(self.lock, wait=0):
                pass
            self.lock.unlink(missing_ok=True)


@unittest.skipIf(os.name == 'nt', 'signals and process listings are POSIX')
@requires_quipu_server
class RealStore(unittest.TestCase):
    """`desktop.main` against a real server and synthetic homes."""

    # Only the bundle location is replaced: the server must sit beside the frozen `cy`.
    LAUNCH = ('import sys, types; from camayoc_cli import desktop; '
              'desktop.sys = types.SimpleNamespace(executable=sys.argv[1], platform="darwin", '
              'stdin=sys.stdin, stderr=sys.stderr); sys.exit(desktop.main())')

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.state = self.home / 'Library/Application Support/Camayoc'
        self.bundle = self.home / 'bundle'
        self.bundle.mkdir()
        (self.bundle / 'quipu-server').symlink_to(QUIPU_SERVER)
        self.addCleanup(self.kill_servers)

    def kill_servers(self):
        for pid in self.servers():
            os.kill(pid, signal.SIGKILL)

    def servers(self):
        return find('quipu-server', str(self.state / 'store.db'))

    def open(self, home=None):
        home = home or self.home
        proc = subprocess.Popen([sys.executable, '-c', self.LAUNCH, str(self.bundle / 'cy')], text=True,
                                env={'PATH': os.environ['PATH'], 'HOME': str(home), 'PYTHONPATH': str(ROOT)},
                                cwd=home, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            self.addCleanup(pipe.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def call(self, proc, name, **arguments):
        proc.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                     'params': {'name': name, 'arguments': arguments}}) + '\n')
        proc.stdin.flush()
        line = proc.stdout.readline()
        self.assertTrue(line, 'cy desktop-mcp did not answer')
        result = json.loads(line)['result']
        self.assertFalse(result.get('isError'), result)
        return json.dumps(result)

    def record(self, proc):
        self.call(proc, 'record_decision', by='owner', about='owner', topic='notes',
                  door='two-way', chose='Keep notes here.')
        [server] = self.servers()
        return server

    def recalls(self, proc):
        self.assertIn('Keep notes here.', self.call(proc, 'recall_decision', topic='notes'))

    def test_two_profiles_recall_only_their_own_decision_after_restart(self):
        profiles = [(self.home / 'alpha', 'Choose apricots.'), (self.home / 'beta', 'Choose blueberries.')]
        for home, choice in profiles:
            home.mkdir()
            client = self.open(home)
            self.call(client, 'record_decision', by='owner', about='owner', topic='notes',
                      door='two-way', chose=choice)
            client.stdin.close()
            self.assertEqual(0, client.wait(timeout=15))

        for home, choice in profiles:
            with self.subTest(profile=home.name):
                client = self.open(home)
                recalled = self.call(client, 'recall_decision', topic='notes')
                client.stdin.close()
                self.assertEqual(0, client.wait(timeout=15))
                self.assertIn(choice, recalled)
                for other, foreign_choice in profiles:
                    if other != home:
                        self.assertNotIn(foreign_choice, recalled)

    def test_server_crash_leaves_the_other_profile_running(self):
        def close(client):
            client.stdin.close()
            self.assertEqual(0, client.wait(timeout=15))

        def session(home):
            client = self.open(home)
            self.addCleanup(close, client)
            return client

        def check(client, own, foreign):
            recalled = self.call(client, 'recall_decision', topic='notes')
            self.assertIn(own, recalled)
            self.assertNotIn(foreign, recalled)

        other = self.home / 'beta'
        other.mkdir()
        alpha = session(self.home)
        beta = session(other)
        first, second = 'Choose apricots.', 'Choose blueberries.'
        for client, choice in ((alpha, first), (beta, second)):
            self.call(client, 'record_decision', by='owner', about='owner', topic='notes',
                      door='two-way', chose=choice)

        [server] = self.servers()
        os.kill(server, signal.SIGKILL)
        self.assertTrue(gone(server))
        check(beta, second, first)
        close(alpha)
        check(session(self.home), first, second)
        check(beta, second, first)

    def test_a_killed_client_ends_the_server(self):
        client = self.open()
        server = self.record(client)
        client.kill()
        self.assertTrue(gone(server), 'the server outlived its client')

    def test_the_next_session_starts_after_a_crash(self):
        client = self.open()
        server = self.record(client)
        client.kill()
        # At once, with no pause and no unlock.
        client = self.open()
        self.recalls(client)
        self.assertFalse(alive(server), 'two servers had the same store open')
        # Everything dies together, as in a power loss: the lock file stays behind.
        [server] = self.servers()
        [guard] = find('store-guard', str(self.state / 'desktop.lock'))
        for pid in (guard, server, client.pid):
            os.kill(pid, signal.SIGKILL)
        self.assertTrue(gone(server))
        self.assertTrue((self.state / 'desktop.lock').exists())
        self.recalls(self.open())

    def test_a_second_session_is_refused_and_disturbs_nothing(self):
        client = self.open()
        server = self.record(client)
        second = self.open()
        self.assertEqual(3, second.wait(timeout=30))
        self.assertIn('already in use', second.stderr.read())
        self.recalls(client)
        self.assertEqual([server], self.servers())
        client.stdin.close()
        self.assertEqual(0, client.wait(timeout=15))
        self.assertFalse(alive(server))
