"""Managed per-user MCP store, using the same provisioning as `cy init`."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import sys

from . import initialize, memory, quipu

_active = False


def active():
    return _active


def default_directory():
    if sys.platform == 'win32':
        root = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local'))
    elif sys.platform == 'darwin':
        root = Path.home() / 'Library/Application Support'
    else:
        root = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
    return root / 'camayoc'


@contextmanager
def session(data_dir=None):
    """An explicit endpoint retains the existing remotely managed behavior.

    One process owns a local directory at a time. Never guess ownership from a
    failed health check, reuse a foreign listener, or silently migrate a store.
    """
    global _active
    directory = data_dir or os.environ.get('CAMAYOC_DATA_DIR')
    if os.environ.get('QUIPU_SERVER'):
        if directory:
            raise quipu.QuipuError('Choose QUIPU_SERVER or a local data directory, not both.')
        yield
        return
    project = Path(directory).expanduser().absolute() if directory else default_directory()
    if project.is_symlink() or any(p.is_symlink() for p in project.parents):
        raise quipu.QuipuError('Local store directories must not be symlinks.')
    project.mkdir(parents=True, mode=0o700, exist_ok=True)
    lock = project / '.mcp-lock'
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        raise quipu.QuipuError('Local store is already in use (or has a stale .mcp-lock); preserve it and check its owner.') from None
    saved = dict(os.environ)
    proc = None
    try:
        settings = project / 'memory.json'
        if settings.is_symlink():
            raise quipu.QuipuError('Local memory settings must not be a symlink.')
        if settings.exists():
            base = json.loads(settings.read_text())['instance_base']
            requested = os.environ.get(memory.ENV_INSTANCE_BASE)
            if requested and requested != base:
                raise quipu.QuipuError('Existing store keeps its instance base; use another directory for a new base.')
        else:
            if (project / '.quipu').exists() or (project / '.bobbin/config.toml').exists():
                raise quipu.QuipuError('Existing store has no memory settings; use QUIPU_SERVER to preserve its configuration.')
            base = os.environ.get(memory.ENV_INSTANCE_BASE, 'https://w3id.org/intigraph/local/')
        os.environ[memory.ENV_INSTANCE_BASE] = base
        memory.instance_base()  # validate before writing settings or starting a server
        if not settings.exists():
            with os.fdopen(os.open(settings, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as out:
                json.dump({'instance_base': base}, out)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        os.environ['QUIPU_SERVER'] = f'http://127.0.0.1:{port}'
        # A private store owns its credential; never inherit a remote bearer.
        os.environ.pop('QUIPU_AUTH_TOKEN', None)
        token = project / 'token'
        if token.is_symlink():
            raise quipu.QuipuError('Local credential must not be a symlink.')
        if not token.exists():
            import secrets
            with os.fdopen(os.open(token, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400), 'w') as out:
                out.write(secrets.token_urlsafe(32) + '\n')
        os.environ['QUIPU_AUTH_TOKEN_FILE'] = str(token)
        proc = initialize.ensure_server(quipu.Client(), project)
        if proc is None:
            raise quipu.QuipuError('Local endpoint was already owned; no setup attempted.')
        initialize.run(base + 'person', base + 'assistant', project=project)
        _active = True
        yield
    finally:
        _active = False
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except __import__('subprocess').TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        os.environ.clear()
        os.environ.update(saved)
        lock.rmdir()
