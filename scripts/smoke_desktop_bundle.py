#!/usr/bin/env python3
"""Unpack and launch exactly the manifest command, with a clean HOME and PATH."""
import json
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import zipfile


def smoke(artifact):
    with tempfile.TemporaryDirectory(prefix='camayoc-desktop-') as tmp:
        # macOS temporary paths may traverse /var -> /private/var. The
        # isolated HOME must use physical parents to satisfy desktop state checks.
        root = Path(tmp).resolve()
        bundle = root / 'extension with spaces'
        with zipfile.ZipFile(artifact) as archive:
            archive.extractall(bundle)
            for info in archive.infolist():
                mode = info.external_attr >> 16
                if not info.is_dir() and mode:
                    (bundle / info.filename).chmod(mode & 0o777)
        manifest = json.loads((bundle / 'manifest.json').read_text())
        config = manifest['server']['mcp_config']
        command = [config['command'], *config.get('args', [])]
        command = [s.replace('${__dirname}', str(bundle)) for s in command]
        home = root / 'home'
        home.mkdir()
        env = {'HOME': str(home), 'PATH': '/usr/bin:/bin', 'LANG': 'en_US.UTF-8'}
        for attempt in range(2):  # same persisted store survives a full restart
            proc = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            def request(mid, method, params=None):
                proc.stdin.write((json.dumps({'jsonrpc': '2.0', 'id': mid, 'method': method,
                                             'params': params or {}}) + '\n').encode())
                proc.stdin.flush()
                if not select.select([proc.stdout], [], [], 45)[0]:
                    raise AssertionError('Manifest launch timed out')
                line = proc.stdout.readline()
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
                        'chose': 'Keep desktop decisions locally.'}})
                    assert not result.get('isError'), result
                    assert 'queued' not in json.dumps(result).lower(), result
                result = request(4, 'tools/call', {'name': 'recall_decision', 'arguments': {
                    'topic': 'first-desktop-topic'}})
                assert not result.get('isError'), result
                assert 'Keep desktop decisions locally.' in json.dumps(result), result
                refused = request(5, 'tools/call', {'name': 'job_run', 'arguments': {}})
                assert refused['isError'], refused
                assert (home / 'Library/Application Support/Camayoc/store.db').is_file()
                proc.stdin.close()
                assert proc.wait(timeout=10) == 0, proc.stderr.read().decode()
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                diagnostics = proc.stderr.read().decode()
                if diagnostics:
                    print(diagnostics, file=sys.stderr)
        print('Manifest proof passed: first-use store, new topic, record/recall, memory-only, restart.')


if __name__ == '__main__':
    smoke(Path(sys.argv[1]).resolve())
