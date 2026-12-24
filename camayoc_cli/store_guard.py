"""One small process that owns a private store while `cy mcp` or `cy desktop-mcp` uses it.

An MCP client may end `cy` with a signal, so `cy` cannot be the one that cleans
up. This process holds the store's lock and is the parent of its quipu-server.
It ends the server and gives the lock back when its input closes, and the
operating system closes that input however `cy` ends.

The lock is a kernel file lock on the store's lock file, so its state is the proof: it can
be taken only when every process that held it is gone. On POSIX the server holds
the same lock, so a server that outlives this process still keeps the store
closed. A leftover file without a lock means nothing, whatever its age.

Protocol, one JSON value per line. Out: {"locked": true} or {"error": text}.
In: {"argv", "cwd", "log", "env"}. Out: {"pid": n} or {"error": text}.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

from . import locking, quipu

#: How long the server may take to stop before it is killed.
STOP_SECONDS = 3
#: How long a new session waits for the one before it to finish stopping.
WAIT_SECONDS = 6
#: The lock file of `cy mcp`.
LOCK = '.mcp-lock'
#: The lock file of `cy desktop-mcp`. Earlier versions lock the same file.
DESKTOP_LOCK = 'desktop.lock'


class Busy(Exception):
    pass


@contextmanager
def owned(path, wait=WAIT_SECONDS):
    """Hold the lock file at `path`. Yields the open file."""
    deadline = time.monotonic() + wait
    while True:
        if path.is_symlink():
            raise OSError('The store lock must not be a symlink.')
        if path.is_dir():
            # Versions up to 0.1.20 made a directory here, which names no owner.
            raise Busy('An older cy made .mcp-lock as a directory, which cannot show whether its owner is alive. '
                       'Stop that cy and its quipu-server, then remove the empty directory once.')
        stream = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT, 0o600), 'r+b')
        with stream:
            hold = locking.exclusive(stream, blocking=False)
            try:
                hold.__enter__()
            except OSError:
                if time.monotonic() >= deadline:
                    raise Busy('Local store is already in use by a running cy or its quipu-server.') from None
                time.sleep(0.05)
                continue
            try:
                try:
                    current = os.path.samestat(os.fstat(stream.fileno()), os.stat(path))
                except FileNotFoundError:
                    current = False
                if not current:
                    continue  # The last owner removed this file after we opened it.
                try:
                    yield stream
                finally:
                    if os.name != 'nt':
                        path.unlink(missing_ok=True)
            finally:
                hold.__exit__(None, None, None)
        # Windows cannot remove an open file, so a free one may stay. It locks nothing.
        return


def stop(server):
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(timeout=STOP_SECONDS)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def main(argv):
    """The guard process. Its only argument is the lock file."""
    def ended(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, ended)
    signal.signal(signal.SIGINT, signal.SIG_IGN)

    def say(value):
        print(json.dumps(value), flush=True)

    server = None
    try:
        with owned(Path(argv[0])) as lock:
            say({'locked': True})
            line = sys.stdin.readline()
            if not line:
                return 0
            order = json.loads(line)
            keep = {'pass_fds': (lock.fileno(),)} if os.name != 'nt' else {}
            try:
                with open(order['log'], 'ab') as log:
                    server = subprocess.Popen(order['argv'], cwd=order['cwd'], env=order['env'],
                                              stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **keep)
                say({'pid': server.pid})
                threading.Thread(target=lambda: (sys.stdin.read(), stop(server)), daemon=True).start()
                return 0 if server.wait() == 0 else 1
            finally:
                if server is not None:
                    stop(server)
    except (Busy, OSError, ValueError) as exc:
        try:
            say({'error': str(exc)})
        except OSError:
            pass
        return 1


class Guard:
    """The `cy` side: takes the store, starts its server, and gives both back."""

    def __init__(self, project, lock=LOCK):
        command = [sys.executable] if getattr(sys, 'frozen', False) else \
            [sys.executable, str(Path(__file__).with_name('__main__.py'))]
        self.pid = None
        # Its own session: a signal to the client's process group must not reach it.
        self.process = subprocess.Popen([*command, 'store-guard', str(Path(project) / lock)], text=True, encoding='utf-8',
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            self._reply()
        except BaseException:
            self.close()
            raise

    def _reply(self):
        line = self.process.stdout.readline()
        reply = json.loads(line) if line else {'error': 'The store guard ended without an answer.'}
        if 'error' in reply:
            raise quipu.QuipuError(reply['error'])
        return reply

    def start(self, argv, cwd, log):
        """Start the server. Returns this object, which stands for the server."""
        self.process.stdin.write(json.dumps({'argv': argv, 'cwd': str(cwd), 'log': str(log),
                                             'env': dict(os.environ)}) + '\n')
        self.process.stdin.flush()
        self.pid = self._reply()['pid']
        return self

    def poll(self):
        return self.process.poll()

    def terminate(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass  # The guard has already ended.

    def wait(self, timeout=None):
        return self.process.wait(timeout)

    def close(self):
        """Returns only when the server has ended and the lock is free."""
        self.terminate()
        self.process.wait(timeout=STOP_SECONDS + 10)
        self.process.stdout.close()
