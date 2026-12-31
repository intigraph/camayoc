#!/usr/bin/env python3
"""Unpack and launch exactly the manifest command, with a clean HOME and PATH."""
import argparse
from contextlib import contextmanager
import hashlib
import itertools
import json
from pathlib import Path
import os
import platform
import queue
import shutil
import threading
import subprocess
import stat
import sys
import tempfile
import zipfile

# Real accounts have names like this. Neither folder fits one legacy code page.
BUNDLE_FOLDER = 'extension with spaces é 拡張'
PROFILE_FOLDER = 'Zoë 記憶'


def unpack(artifact, bundle):
    with zipfile.ZipFile(artifact) as archive:
        if sys.platform == 'darwin' and any(stat.S_ISLNK(i.external_attr >> 16) for i in archive.infolist()):
            subprocess.run(['ditto', '-x', '-k', str(artifact), str(bundle)], check=True)
        else:
            archive.extractall(bundle)
            for info in archive.infolist():
                mode = info.external_attr >> 16
                if not info.is_dir() and mode:
                    (bundle / info.filename).chmod(mode & 0o777)


def profile(root):
    """Create the isolated profile. Return its environment and state folder."""
    home = root / PROFILE_FOLDER
    home.mkdir()
    env = {'HOME': str(home), 'PATH': '/usr/bin:/bin', 'LANG': 'en_US.UTF-8'}
    if sys.platform == 'win32':
        env.update({key: os.environ[key] for key in ('SystemRoot', 'WINDIR') if key in os.environ})
        env.update(USERPROFILE=str(home), APPDATA=str(home / 'AppData/Roaming'),
                   LOCALAPPDATA=str(home / 'AppData/Local'), TEMP=str(root), TMP=str(root),
                   PATH=str(Path(os.environ['SystemRoot']) / 'System32'))
        return env, home / 'AppData/Roaming/Camayoc'
    return env, home / 'Library/Application Support/Camayoc'


@contextmanager
def session(bundle, root, env, state):
    """Run the manifest command once, from launch to a clean exit. Yields the tool caller."""
    manifest = json.loads((bundle / 'manifest.json').read_text())
    config = manifest['server']['mcp_config']
    command = [config['command'], *config.get('args', [])]
    command = [s.replace('${__dirname}', str(bundle)) for s in command]
    proc = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    replies = queue.Queue()
    ids = itertools.count(1)

    def read_replies():
        for line in proc.stdout:
            replies.put(line)
        replies.put(b'')
    reader = threading.Thread(target=read_replies, daemon=True)
    reader.start()

    def request(method, params=None):
        mid = next(ids)
        proc.stdin.write((json.dumps({'jsonrpc': '2.0', 'id': mid, 'method': method,
                                     'params': params or {}}) + '\n').encode())
        proc.stdin.flush()
        try:
            line = replies.get(timeout=45)
        except queue.Empty:
            raise AssertionError('Manifest launch timed out') from None
        if not line:
            raise AssertionError('Manifest process exited before replying')
        reply = json.loads(line)
        if reply.get('id') != mid or 'error' in reply or 'result' not in reply:
            raise AssertionError(f'Invalid manifest reply for {method}')
        return reply['result']

    def call(name, **arguments):
        return request('tools/call', {'name': name, 'arguments': arguments})
    try:
        request('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                               'clientInfo': {'name': 'bundle-proof', 'version': '1'}})
        tools = request('tools/list')['tools']
        expected = {t['name'] for t in manifest['tools']}
        if {t['name'] for t in tools} != expected:
            raise AssertionError('Tool list differs from manifest')
        if not all(name.startswith(('record_', 'recall_')) for name in expected):
            raise AssertionError('Manifest exposes non-memory tools')
        yield call
        refused = call('job_run')
        if refused.get('isError') is not True:
            raise AssertionError('Expected job_run refusal')
        if not (state / 'store.db').is_file():
            raise AssertionError('Desktop store missing')
        proc.stdin.close()
        exit_code = proc.wait(timeout=10)
        if exit_code != 0:
            raise AssertionError(f'Manifest process exited with status {exit_code}')
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        reader.join(timeout=5)
        proc.stdin.close()
        proc.stdout.close()
        # A path in a legacy code page must not hide the failure it explains.
        diagnostics = proc.stderr.read().decode(errors='replace')
        proc.stderr.close()
        if diagnostics:
            print(diagnostics, file=sys.stderr)


def smoke(artifact):
    with tempfile.TemporaryDirectory(prefix='camayoc-desktop-') as tmp:
        # macOS temporary paths may traverse /var -> /private/var. The
        # isolated HOME must use physical parents to satisfy desktop state checks.
        root = Path(tmp).resolve()
        bundle = root / BUNDLE_FOLDER
        unpack(artifact, bundle)
        env, state = profile(root)
        decision = 'Keep desktop decisions locally.'
        for attempt in range(2):  # same persisted store survives a full restart
            with session(bundle, root, env, state) as call:
                if attempt == 0:
                    result = call('record_decision', by='owner', about='owner', topic='first-desktop-topic',
                                  door='two-way', chose=decision)
                    if result.get('isError'):
                        raise AssertionError('Decision record failed')
                    if 'queued' in json.dumps(result).lower():
                        raise AssertionError('Decision was queued')
                result = call('recall_decision', topic='first-desktop-topic')
                if result.get('isError'):
                    raise AssertionError('Decision recall failed')
                if decision not in json.dumps(result):
                    raise AssertionError(f'Missing decision in session {attempt + 1}')
        print('Manifest proof passed: first-use store, new topic, record/recall, memory-only, restart.')


def record(call, kind, body, **arguments):
    """Record one entry. Return what a later recall must find."""
    result = call(f'record_{kind}', **arguments)
    if result.get('isError'):
        raise AssertionError(f'{kind} record failed: {result}')
    saved = result['structuredContent']
    if saved.get('status') != 'recorded':
        raise AssertionError(f'{kind} was not recorded: {result}')
    return saved['iri'], body


def check_recall(call, kind, saved, when, **filters):
    result = call(f'recall_{kind}', **filters)
    if result.get('isError'):
        raise AssertionError(f'{kind} recall failed {when}: {result}')
    rows = result.get('structuredContent', {}).get('rows', [])
    if [(row['iri'], row['body']) for row in rows] != [saved]:
        raise AssertionError(f'{kind} lost {when}: {result}')


def smoke_upgrade(artifact, previous):
    """Records of the previous bundle must survive its replacement by the new one."""
    for role, path in (('previous', previous), ('new', artifact)):
        with zipfile.ZipFile(path) as archive:
            version = json.loads(archive.read('manifest.json'))['version']
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        print(f'Upgrade proof on {platform.platform()}: {role} bundle {version} sha256 {digest}', flush=True)
    with tempfile.TemporaryDirectory(prefix='camayoc-desktop-') as tmp:
        root = Path(tmp).resolve()
        bundle = root / BUNDLE_FOLDER
        env, state = profile(root)
        unpack(previous, bundle)
        with session(bundle, root, env, state) as call:
            decision = record(call, 'decision', 'Keep this across upgrades.', by='owner', about='owner',
                              topic='before-upgrade', door='two-way', chose='Keep this across upgrades.')
            preference = record(call, 'preference', 'Short answers.', person='owner', context='chat',
                                topic='answer-length', prefers='Short answers.')
        # An extension update replaces the whole folder; nothing in it may hold memory.
        shutil.rmtree(bundle)
        unpack(artifact, bundle)
        with session(bundle, root, env, state) as call:
            check_recall(call, 'decision', decision, 'after upgrade', topic='before-upgrade')
            check_recall(call, 'preference', preference, 'after upgrade', person='owner')
            later = record(call, 'decision', 'Record after upgrades too.', by='owner', about='owner',
                           topic='after-upgrade', door='two-way', chose='Record after upgrades too.')
        with session(bundle, root, env, state) as call:
            check_recall(call, 'decision', decision, 'after restart', topic='before-upgrade')
            check_recall(call, 'preference', preference, 'after restart', person='owner')
            check_recall(call, 'decision', later, 'after restart', topic='after-upgrade')
        print('Upgrade proof passed: old decision and preference recalled, new decision recorded, restart.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('artifact', type=Path)
    parser.add_argument('--previous', type=Path, help='older bundle to upgrade from; runs the upgrade proof instead')
    args = parser.parse_args()
    if args.previous:
        smoke_upgrade(args.artifact.resolve(), args.previous.resolve())
    else:
        smoke(args.artifact.resolve())
