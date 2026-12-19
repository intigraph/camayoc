"""Self-contained desktop memory. No inherited fleet endpoint or interface tools."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time

from . import initialize, locking, mcp, memory, quipu


def handle(message):
    """Restrict discovery AND dispatch; hidden interface commands cannot be called."""
    if isinstance(message, dict) and message.get('id') is None:
        return None
    if isinstance(message, dict) and message.get('method') == 'tools/list':
        return {'jsonrpc': '2.0', 'id': message.get('id'), 'result': {
            'tools': json.loads(mcp.TOOLS.read_text())['tools']}}
    if isinstance(message, dict) and message.get('method') == 'tools/call':
        params = message.get('params')
        params = params if isinstance(params, dict) else {}
        name = params.get('name')
        if name not in mcp._routes():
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
    state = state_directory()
    if any(p.is_symlink() for p in (state, *state.parents)):
        raise quipu.QuipuError('Desktop state directories must not be symlinks.')
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(state, 0o700)
    # Lock the persistent database for this stdio session. A second Desktop
    # instance fails explicitly rather than opening the same store twice.
    with (state / 'desktop.lock').open('a+b') as lock, locking.exclusive(lock, blocking=False):
        return run(state)


def run(state):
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
    with (state / 'server.log').open('ab') as log:
        proc = subprocess.Popen([str(binary), '--db', str(state / 'store.db'),
                                 '--bind', f'127.0.0.1:{port}'], cwd=state,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        try:
            client = quipu.Client()
            for _ in range(100):
                if proc.poll() is not None:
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
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
