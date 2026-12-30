#!/usr/bin/env python3
"""Unpack and launch exactly the manifest command, with a clean HOME and PATH."""
import json
from pathlib import Path
import os
import queue
import threading
import subprocess
import stat
import sys
import tempfile
import zipfile

# Real accounts have names like this. Neither folder fits one legacy code page.
BUNDLE_FOLDER = 'extension with spaces é 拡張'
PROFILE_FOLDER = 'Zoë 記憶'


def smoke(artifact):
    with tempfile.TemporaryDirectory(prefix='camayoc-desktop-') as tmp:
        # macOS temporary paths may traverse /var -> /private/var. The
        # isolated HOME must use physical parents to satisfy desktop state checks.
        root = Path(tmp).resolve()
        bundle = root / BUNDLE_FOLDER
        with zipfile.ZipFile(artifact) as archive:
            if sys.platform == 'darwin' and any(stat.S_ISLNK(i.external_attr >> 16) for i in archive.infolist()):
                subprocess.run(['ditto', '-x', '-k', str(artifact), str(bundle)], check=True)
            else:
                archive.extractall(bundle)
                for info in archive.infolist():
                    mode = info.external_attr >> 16
                    if not info.is_dir() and mode:
                        (bundle / info.filename).chmod(mode & 0o777)
        manifest = json.loads((bundle / 'manifest.json').read_text())
        config = manifest['server']['mcp_config']
        command = [config['command'], *config.get('args', [])]
        command = [s.replace('${__dirname}', str(bundle)) for s in command]
        home = root / PROFILE_FOLDER
        home.mkdir()
        env = {'HOME': str(home), 'PATH': '/usr/bin:/bin', 'LANG': 'en_US.UTF-8'}
        if sys.platform == 'win32':
            env.update({key: os.environ[key] for key in ('SystemRoot', 'WINDIR') if key in os.environ})
            env.update(USERPROFILE=str(home), APPDATA=str(home / 'AppData/Roaming'),
                       LOCALAPPDATA=str(home / 'AppData/Local'), TEMP=str(root), TMP=str(root),
                       PATH=str(Path(os.environ['SystemRoot']) / 'System32'))
            state = home / 'AppData/Roaming/Camayoc'
        else:
            state = home / 'Library/Application Support/Camayoc'
        for attempt in range(2):  # same persisted store survives a full restart
            proc = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            replies = queue.Queue()
            def read_replies():
                for line in proc.stdout:
                    replies.put(line)
                replies.put(b'')
            reader = threading.Thread(target=read_replies, daemon=True)
            reader.start()
            def request(mid, method, params=None):
                proc.stdin.write((json.dumps({'jsonrpc': '2.0', 'id': mid, 'method': method,
                                             'params': params or {}}) + '\n').encode())
                proc.stdin.flush()
                try:
                    line = replies.get(timeout=45)
                except queue.Empty:
                    raise AssertionError('Manifest launch timed out') from None
                assert line, 'Manifest process exited before replying'
                reply = json.loads(line)
                assert reply['id'] == mid and 'error' not in reply, reply
                return reply['result']
            try:
                request(1, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                        'clientInfo': {'name': 'bundle-proof', 'version': '1'}})
                tools = request(2, 'tools/list')['tools']
                expected = {t['name'] for t in manifest['tools']}
                assert {t['name'] for t in tools} == expected
                assert all(t['name'].startswith(('record_', 'recall_')) for t in tools)
                if attempt == 0:
                    result = request(3, 'tools/call', {'name': 'record_decision', 'arguments': {
                        'by': 'owner', 'about': 'owner', 'topic': 'first-desktop-topic',
                        'door': 'two-way', 'chose': 'Keep desktop decisions locally.'}})
                    assert not result.get('isError'), result
                    assert 'queued' not in json.dumps(result).lower(), result
                result = request(4, 'tools/call', {'name': 'recall_decision', 'arguments': {
                    'topic': 'first-desktop-topic'}})
                assert not result.get('isError'), result
                assert 'Keep desktop decisions locally.' in json.dumps(result), result
                refused = request(5, 'tools/call', {'name': 'job_run', 'arguments': {}})
                assert refused['isError'], refused
                assert (state / 'store.db').is_file()
                proc.stdin.close()
                assert proc.wait(timeout=10) == 0, proc.stderr.read().decode(errors='replace')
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
        print('Manifest proof passed: first-use store, new topic, record/recall, memory-only, restart.')


if __name__ == '__main__':
    smoke(Path(sys.argv[1]).resolve())
