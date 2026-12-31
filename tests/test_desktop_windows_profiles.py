"""Windows profile isolation at the `desktop.main` boundary, SIMULATED on POSIX.

Only `camayoc_cli.desktop` is told that it runs on win32. The guard process, its
lock, the HTTP health check and the files are real, but they are POSIX ones, and
`quipu-server.exe` is a shell script that starts a stub. So this proves which
profile directory and which server file `cy desktop-mcp` chooses, and that a
failed start gives the store back. It does NOT prove Windows acceptance: msvcrt
locking, CreateProcess, ACLs, a real %APPDATA% and the packaged launcher need a
Windows machine. No network beyond loopback and no real home directory is used.
"""
import contextlib
import io
import json
import os
from pathlib import Path, PureWindowsPath
import shlex
import signal
import sys
import tempfile
import tomllib
import types
import unittest
from unittest.mock import patch

from process_probe import alive
from camayoc_cli import desktop, quipu, store_guard

# Adds one line to its --db for each launch, then answers every GET with {}.
STUB = '''
import http.server, json, os, pathlib, sys, time
binary, args = sys.argv[1], sys.argv[2:]
option = dict(zip(args[::2], args[1::2]))
mode = pathlib.Path(binary).with_name('mode').read_text()
if mode == 'exit':
    sys.exit(1)
with open(option['--db'], 'a') as db:
    db.write(json.dumps({'binary': binary, 'cwd': os.getcwd(), 'pid': os.getpid()}) + '\\n')
if mode == 'silent':
    time.sleep(120)
class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Length', '2')
        self.end_headers()
        self.wfile.write(b'{}')
    def log_message(self, *args):
        pass
host, port = option['--bind'].split(':')
http.server.HTTPServer((host, int(port)), Health).serve_forever()
'''

REQUEST = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}) + '\n'


@unittest.skipIf(os.name == 'nt', 'a simulation for POSIX hosts; Windows needs its own acceptance run')
class SimulatedWindowsProfiles(unittest.TestCase):
    def setUp(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / 'home'
        self.work = self.root / 'work'
        self.bundle = self.root / 'Program Files' / 'camayoc'
        for path in (self.home, self.work, self.bundle):
            path.mkdir(parents=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.work)
        stub = self.root / 'stub.py'
        stub.write_text(STUB)
        self.exe = self.bundle / 'quipu-server.exe'
        self.exe.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(stub))} "$0" "$@"\n')
        self.exe.chmod(0o755)
        self.mode('serve')
        self.first = self.root / 'Users' / 'First Person' / 'AppData' / 'Roaming'
        self.second = self.root / 'Users' / 'second' / 'AppData' / 'Roaming'
        self.guards = []

    def mode(self, value):
        (self.bundle / 'mode').write_text(value)

    def launch(self, appdata, setup=None, requests=None, **patches):
        """Run `desktop.main` for one session. Returns its exit code, replies and error text.

        `requests` yields the session's input lines. The session stays open while it runs.
        """
        out, err = io.StringIO(), io.StringIO()
        windows = types.SimpleNamespace(platform='win32', executable=str(self.bundle / 'cy.exe'),
                                        stdin=requests or [REQUEST], stderr=err)
        env = {'PATH': os.environ['PATH'], 'HOME': str(self.home), 'QUIPU_SERVER': 'http://remote.invalid'}
        if appdata is not None:
            env['APPDATA'] = str(appdata)
        real = store_guard.Guard

        def guard(*args):
            # The reference keeps a guard that main forgot alive, so the leak shows.
            self.guards.append(real(*args))
            self.addCleanup(self.guards[-1].close)
            return self.guards[-1]

        with patch.dict(os.environ, env, clear=True), patch.multiple(desktop, sys=windows, **patches), \
                patch.object(store_guard, 'Guard', guard), \
                patch.object(desktop.initialize, 'run', side_effect=setup) as self.setup, \
                contextlib.redirect_stdout(out):
            code = desktop.main()
        return code, [json.loads(line) for line in out.getvalue().splitlines()], err.getvalue()

    def serves(self, appdata):
        code, replies, err = self.launch(appdata)
        self.assertEqual((0, ''), (code, err))
        self.assertTrue(replies[0]['result']['tools'])
        self.setup.assert_called_once_with('owner', 'claude-desktop', project=appdata / 'Camayoc', allow_inline=True)

    def launches(self, appdata):
        return [json.loads(line) for line in (appdata / 'Camayoc/store.db').read_text().splitlines()]

    def bearer(self, appdata):
        config = tomllib.loads((appdata / 'Camayoc/.bobbin/config.toml').read_text())
        return config['quipu']['server']['auth_token']

    def existing(self, appdata):
        """Give the profile one finished session and saved data. Returns what a reopen must keep."""
        self.serves(appdata)
        with open(appdata / 'Camayoc/store.db', 'a') as store:
            store.write(json.dumps({'sentinel': appdata.parts[-3]}) + '\n')
        return self.kept(appdata)

    def kept(self, appdata):
        """The saved bytes, and which directory and file on disk hold them."""
        state = appdata / 'Camayoc'
        store = state / 'store.db'
        return store.read_bytes(), [(p.stat().st_dev, p.stat().st_ino) for p in (state, store)]

    def assert_kept(self, before, appdata, starts):
        """Same directory, same file, same earlier bytes, and only `starts` new launch lines after them."""
        (old, identity), (new, now) = before, self.kept(appdata)
        self.assertEqual(identity, now, 'the profile was replaced')
        self.assertEqual(old, new[:len(old)], 'the saved data changed')
        added = [json.loads(line) for line in new[len(old):].splitlines()]
        self.assertEqual([str(appdata / 'Camayoc')] * starts, [row['cwd'] for row in added])

    def tree(self):
        return sorted(self.root.rglob('*'))

    def assert_released(self, appdata, guard=None):
        """The guard process has ended and its lock is free NOW, without waiting."""
        self.assertIsNotNone((guard or self.guards[-1]).poll(), 'the guard outlived its session')
        self.assertFalse((appdata / 'Camayoc' / store_guard.DESKTOP_LOCK).exists(), 'a lock file was left')
        with store_guard.owned(appdata / 'Camayoc' / store_guard.DESKTOP_LOCK, wait=0):
            pass

    def test_each_appdata_keeps_its_own_state(self):
        self.serves(self.first)
        first = self.launches(self.first)
        bearer = self.bearer(self.first)
        self.assertFalse(self.second.exists())

        self.serves(self.second)
        self.assertEqual(first, self.launches(self.first), 'the second profile touched the first store')
        self.assertEqual(bearer, self.bearer(self.first))
        self.assertNotEqual(bearer, self.bearer(self.second))
        self.assertEqual(1, len(self.launches(self.second)))

        self.serves(self.first)
        self.assertEqual(first, self.launches(self.first)[:1], 'the first profile lost its state')
        self.assertEqual([2, 1], [len(self.launches(p)) for p in (self.first, self.second)])
        for profile in (self.first, self.second):
            self.assertEqual({str(profile / 'Camayoc')}, {row['cwd'] for row in self.launches(profile)})
        self.assertEqual([], [*self.home.iterdir(), *self.work.iterdir()])

    def test_a_profile_in_use_does_not_block_another(self):
        state = self.first / 'Camayoc'
        state.mkdir(parents=True)
        with store_guard.owned(state / store_guard.DESKTOP_LOCK, wait=0):
            self.serves(self.second)
        self.assertFalse((state / 'store.db').exists())

    def test_the_exe_is_chosen_beside_the_launcher(self):
        decoy = self.bundle / 'quipu-server'
        decoy.write_text('#!/bin/sh\nexit 1\n')
        decoy.chmod(0o755)
        self.serves(self.first)
        self.assertEqual([str(self.exe)], [row['binary'] for row in self.launches(self.first)])

        self.exe.unlink()
        code, replies, err = self.launch(self.second)
        self.assertEqual((3, []), (code, replies))
        self.assertIn('Bundled quipu-server is missing', err)
        self.assertFalse((self.second / 'Camayoc/store.db').exists())

    def test_missing_or_relative_appdata_creates_nothing(self):
        before = self.tree()
        for value in (None, '', '.', 'Roaming', 'App Data/Roaming', '../Roaming'):
            with self.subTest(appdata=value):
                self.assert_refused(value)
                self.assertEqual(before, self.tree())

    def test_windows_spelled_relative_appdata_creates_nothing(self):
        # PureWindowsPath applies the Windows meaning of "absolute" on any host.
        before = self.tree()
        for value in ('C:Roaming', r'\Users\First Person\AppData\Roaming', r'AppData\Roaming'):
            with self.subTest(appdata=value):
                self.assert_refused(value, Path=PureWindowsPath)
                self.assertEqual(before, self.tree())

    def assert_refused(self, value, **patches):
        code, replies, err = self.launch(value, **patches)
        self.assertEqual((3, []), (code, replies))
        self.assertIn('absolute APPDATA', err)
        self.assertEqual([], self.guards)
        self.setup.assert_not_called()

    def test_a_failed_start_releases_the_profile_before_a_retry(self):
        def no_exe():
            self.exe.rename(self.exe.with_suffix('.away'))

        def restore_exe():
            self.exe.with_suffix('.away').rename(self.exe)

        cases = {
            'missing server': (no_exe, restore_exe, {}, 'is missing', 0),
            'server exits': (lambda: self.mode('exit'), lambda: self.mode('serve'), {}, 'store exited', 0),
            # Without the pauses the hundred refused connections take no time.
            'server never answers': (lambda: self.mode('silent'), lambda: self.mode('serve'),
                                     {'time': types.SimpleNamespace(sleep=lambda seconds: None)}, 'timed out', None),
            'setup refused': (lambda: None, lambda: None,
                              {'setup': quipu.QuipuError('setup refused')}, 'setup refused', 1),
        }
        for number, (name, (break_it, repair, options, message, started)) in enumerate(cases.items()):
            with self.subTest(name):
                profile = self.root / f'Profile {number}'
                break_it()
                code, replies, err = self.launch(profile, **options)
                self.assertEqual((3, []), (code, replies))
                self.assertIn(message, err)
                self.assert_released(profile)
                store = profile / 'Camayoc/store.db'
                # The silent stub may be stopped before its first line, so its count is open.
                count = len(self.launches(profile)) if store.exists() else 0
                if started is not None:
                    self.assertEqual(started, count)
                for row in self.launches(profile) if count else []:
                    self.assertFalse(alive(row['pid']), 'the server outlived the failed start')
                repair()
                self.serves(profile)
                self.assertEqual(count + 1, len(self.launches(profile)))
                self.assert_released(profile)

    def test_a_refused_setup_on_reopen_keeps_the_existing_profile(self):
        before = self.existing(self.first)
        files = self.tree()

        code, replies, err = self.launch(self.first, setup=quipu.QuipuError('setup refused'))
        self.assertEqual((3, []), (code, replies))
        self.assertIn('setup refused', err)
        # The refused setup was for the same owner, agent and directory as a good one.
        self.setup.assert_called_once_with('owner', 'claude-desktop', project=self.first / 'Camayoc',
                                           allow_inline=True)
        self.assert_kept(before, self.first, starts=1)
        self.assertEqual(files, self.tree(), 'the failed reopen added, moved or removed a file')
        self.assertFalse(alive(self.launches(self.first)[-1]['pid']), 'the server outlived the failed reopen')
        self.assert_released(self.first)

        self.serves(self.first)
        self.assert_kept(before, self.first, starts=2)
        self.assertEqual(files, self.tree())
        self.assert_released(self.first)

    def test_another_active_profile_survives_a_failed_reopen_and_its_recovery(self):
        first, second = self.existing(self.first), self.existing(self.second)
        lock = self.second / 'Camayoc' / store_guard.DESKTOP_LOCK
        held = []

        def assert_active():
            """The second session still owns its store, and its own server answers."""
            guard, bearer, inode = held
            self.assertIsNone(guard.poll(), 'the second guard ended')
            self.assertTrue(alive(guard.pid), 'the second server ended')
            self.assertEqual({}, quipu.Client().health(timeout=5))
            self.assertTrue(lock.exists(), 'the second lock file is gone')
            self.assertEqual(inode, lock.stat().st_ino, 'the second lock file was replaced')
            with self.assertRaises(store_guard.Busy), store_guard.owned(lock, wait=0):
                pass
            self.assertEqual(bearer, self.bearer(self.second))
            self.assert_kept(second, self.second, starts=1)

        def requests():
            # Runs inside the second session, between two of its requests.
            held.extend((self.guards[-1], self.bearer(self.second), lock.stat().st_ino))
            assert_active()
            yield REQUEST
            starts = 0
            for mode, setup, message, started in (('serve', quipu.QuipuError('setup refused'), 'setup refused', 1),
                                                  ('exit', None, 'store exited', 0)):
                self.mode(mode)
                code, replies, err = self.launch(self.first, setup=setup)
                self.assertEqual((3, []), (code, replies))
                self.assertIn(message, err)
                starts += started
                self.assert_kept(first, self.first, starts)
                self.assert_released(self.first)
                assert_active()

                self.mode('serve')
                self.serves(self.first)
                starts += 1
                self.assert_kept(first, self.first, starts)
                self.assert_released(self.first)
                assert_active()
            yield REQUEST

        code, replies, err = self.launch(self.second, requests=requests())
        self.assertEqual((0, ''), (code, err))
        self.assertEqual(2, len(replies))
        for reply in replies:
            self.assertTrue(reply['result']['tools'])
        self.assertFalse(alive(held[0].pid), 'the second server outlived its session')
        self.assert_released(self.second, held[0])
        self.assert_kept(second, self.second, starts=1)


if __name__ == '__main__':
    unittest.main()
