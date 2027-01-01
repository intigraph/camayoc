"""Self-contained desktop memory. No inherited fleet endpoint or interface tools."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import stat
import sys
import time

from . import initialize, mcp, memory, quipu, store_guard

#: A server.log above this size becomes server.previous.log at the next start.
LOG_LIMIT = 5 * 1024 * 1024


def handle(message):
    """Restrict discovery AND dispatch; hidden interface commands cannot be called."""
    if isinstance(message, dict) and message.get('id') is None:
        return None
    if isinstance(message, dict) and message.get('method') == 'tools/list':
        return {'jsonrpc': '2.0', 'id': message.get('id'), 'result': {
            'tools': json.loads(mcp.TOOLS.read_text())['tools']}}
    if isinstance(message, dict) and message.get('method') == 'tools/call':
        params = message.get('params')
        name = params.get('name') if isinstance(params, dict) else None
        if isinstance(params, dict) and not isinstance(name, str):
            return mcp.invalid_params(message['id'], 'tool name must be a string')
        if name is None or name not in mcp._routes():
            return {'jsonrpc': '2.0', 'id': message.get('id'), 'result': {
                'content': [{'type': 'text', 'text': 'Unknown memory tool'}], 'isError': True}}
        args = params.get('arguments')
        args = args if isinstance(args, dict) else {}
        topic = args.get('topic')
        if name.startswith('record_') and isinstance(topic, str) and ':' not in topic and not args.get('dry_run'):
            result = memory.add_topic(topic, [])
            if result.code:
                return {'jsonrpc': '2.0', 'id': message.get('id'), 'result': {
                    'content': [{'type': 'text', 'text': '\n'.join(result.lines)}], 'isError': True}}
    return mcp.handle(message)


def state_directory():
    """Return the platform-owned persistent Desktop directory."""
    if sys.platform == 'win32':
        appdata = os.environ.get('APPDATA')
        if not appdata or not Path(appdata).is_absolute():
            raise quipu.QuipuError('Desktop requires an absolute APPDATA directory.')
        return Path(appdata) / 'Camayoc'
    return Path.home() / 'Library/Application Support/Camayoc'


def main():
    def stop(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    try:
        state = state_directory()
        if any(p.is_symlink() for p in (state, *state.parents)):
            raise quipu.QuipuError('Desktop state directories must not be symlinks.')
        state.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(state, 0o700)
        # The guard holds the persistent database's lock for this stdio session, so
        # a second Desktop instance fails explicitly rather than opening the same
        # store twice. It also stops the server when the client kills this process.
        guard = store_guard.Guard(state, store_guard.DESKTOP_LOCK)
        try:
            return run(state, guard)
        finally:
            guard.close()
    except (quipu.QuipuError, OSError, ValueError) as exc:
        print(f'camayoc: local memory unavailable: {exc}', file=sys.stderr)
        return 3


def _scratch(state):
    # Quipu keeps one private derivation next to the database. Never guess
    # between multiple jobs, follow links or traverse Windows junctions.
    jobs = [p for p in state.iterdir() if re.fullmatch(r'\.owl-job-[0-9a-f]{64}', p.name)]
    if len(jobs) != 1:
        raise quipu.QuipuError('Cannot identify desktop memory scratch data.')
    job = jobs[0]
    info = job.lstat()
    if (not stat.S_ISDIR(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise quipu.QuipuError('Unsafe desktop memory scratch directory.')
    # Quipu replaces the snapshot inside the same directory on a new
    # capture. Compare file identities only, without opening either database.
    snapshot = (job / 'snapshot.sqlite').lstat()
    if (not stat.S_ISREG(snapshot.st_mode)
            or getattr(snapshot, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise quipu.QuipuError('Unsafe desktop memory scratch file.')
    return job, snapshot


def _prepare_log(state):
    """Bound server.log before this session's first server opens it.

    The caller holds the store's lock. Windows cannot rename an open file, so
    this never happens while a server runs, and not before a second server of
    the same session: server.log keeps every line of a start that fails.
    """
    log, previous = state / 'server.log', state / 'server.previous.log'
    for path in (log, previous):
        try:
            regular = stat.S_ISREG(path.lstat().st_mode)
        except FileNotFoundError:
            continue
        if not regular:
            raise quipu.QuipuError(f'Desktop {path.name} must be a regular file, not a link or folder.')
    try:
        if log.exists():
            log.chmod(0o600)
            if log.stat().st_size > LOG_LIMIT:
                try:
                    os.replace(log, previous)
                except OSError as exc:
                    # A long log is no reason to refuse memory. The next start tries again.
                    print(f'camayoc: server.log could not be moved and keeps growing: {exc}', file=sys.stderr)
        os.close(os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))
    except OSError as exc:
        raise quipu.QuipuError(f'Cannot write desktop server.log: {exc}') from exc


def run(state, guard):
    _prepare_log(state)
    try:
        _start(state, guard)
    except initialize.IncompatibleScratch:
        # The guard owns one server for its lifetime. Reacquire the lock
        # after reaping it and reject a replacement job in the intervening gap.
        job, original = _scratch(state)
        guard.close()
        with closing(store_guard.Guard(state, store_guard.DESKTOP_LOCK)) as replacement:
            current, info = _scratch(state)
            if current != job or not os.path.samestat(original, info):
                raise quipu.QuipuError('Desktop memory scratch data changed during restart.')
            job.rename(state / ('.previous-owl-job-' + secrets.token_hex(16)))
            # No recursion. A second refusal ends startup. Keep the old
            # directory intact even if the new server is interrupted.
            _start(state, replacement)
            return _serve()
    return _serve()


def _start(state, guard):
    binary = Path(sys.executable).resolve().parent / ('quipu-server.exe' if sys.platform == 'win32' else 'quipu-server')
    if not binary.is_file():
        raise quipu.QuipuError('Bundled quipu-server is missing.')
    # Ignore inherited remote endpoints, credentials, namespace overrides and
    # offline destination bindings: this extension owns only its local memory.
    for key in list(os.environ):
        if key.startswith(('QUIPU_', 'CAMAYOC_', 'SHANTY_')):
            del os.environ[key]
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    bearer = secrets.token_urlsafe(32)
    os.environ.update(QUIPU_SERVER=f'http://127.0.0.1:{port}', QUIPU_AUTH_TOKEN=bearer,
                      QUIPU_AGENT='claude-desktop')
    config = state / '.bobbin/config.toml'
    config.parent.mkdir(exist_ok=True)
    if config.is_symlink():
        raise quipu.QuipuError('Desktop configuration must not be a symlink.')
    config.write_text('[quipu]\nbase_ns = ' + json.dumps(memory.ns()) +
                      '\n[quipu.shacl]\nvalidate_on_write = true\n[quipu.server]\nauth_token = ' +
                      json.dumps(bearer) + '\n')
    config.chmod(0o600)
    server = guard.start([str(binary), '--db', str(state / 'store.db'), '--bind', f'127.0.0.1:{port}'],
                         state, state / 'server.log')
    client = quipu.Client()
    for _ in range(100):
        if server.poll() is not None:
            raise quipu.QuipuError('Bundled store exited; inspect desktop server.log.')
        try:
            client.health(timeout=0.5)
            break
        except quipu.Unreachable:
            time.sleep(0.1)
    else:
        raise quipu.QuipuError('Bundled store startup timed out.')
    # The bundled store is private to this process and serves no other
    # writer until setup returns, so an inline load blocks nobody. The
    # opt-in still prefers deferred where the bundled store supports it.
    initialize.run('owner', 'claude-desktop', project=state, allow_inline=True)


def _serve():
    for line in sys.stdin:
        try:
            reply = handle(json.loads(line))
        except ValueError:
            reply = {'jsonrpc': '2.0', 'id': None, 'error': {
                'code': -32700, 'message': 'parse error'}}
        except quipu.QuipuError as exc:
            reply = {'jsonrpc': '2.0', 'id': None, 'error': {
                'code': -32603, 'message': str(exc)}}
        if reply is not None:
            print(json.dumps(reply), flush=True)
    return 0
