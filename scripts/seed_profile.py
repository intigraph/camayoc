"""Read the exact Seeds-owned profile; never vendor it or choose another store."""
from __future__ import annotations
from datetime import timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / 'shapes/aegis/seeds-profile.json'
MAX_BYTES = 256 * 1024
RETRY_PAUSES = (5, 20, 60)
MAX_RETRY_AFTER = 120


PROFILE_PATHS = {
    'full-profile': 'shapes/seeds.shapes.ttl',
    'server-admission': 'shapes/quipu-gate.shapes.ttl',
}


def _url(contract, template, **fields):
    url = contract[template].format(repository=contract['repository'],
                                    commit=contract['commit'], **fields)
    if not url.startswith('https://'):
        raise ValueError('expected HTTPS profile source')
    return url


def _checksums(contract, repository):
    """Check the pinned object chain in an isolated, shallow object store."""
    commit = contract['commit']
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(LC_ALL='C', GIT_TERMINAL_PROMPT='0', GIT_NO_REPLACE_OBJECTS='1')
    with tempfile.TemporaryDirectory() as directory:
        def git(*args, stderr=None):
            return subprocess.check_output(['git', '-C', directory, *args],
                                           env=env, timeout=60, stderr=stderr)

        git('init', '--quiet', '--bare', '--object-format=sha1')

        def fetch():
            return git('-c', 'fetch.fsckObjects=true', 'fetch', '--quiet', '--no-tags',
                       '--depth=1', repository, commit, stderr=subprocess.PIPE)

        _retry_read(repository, fetch)
        if (git('rev-parse', 'FETCH_HEAD').decode().strip() != commit
                or git('cat-file', '-t', commit) != b'commit\n'):
            raise ValueError('unexpected Seeds commit')
        expected = {}
        for path in PROFILE_PATHS.values():
            ref = f'{commit}:{path}'
            if (git('cat-file', '-t', ref) != b'blob\n'
                    or int(git('cat-file', '-s', ref)) > MAX_BYTES):
                raise ValueError('invalid Seeds profile blob')
            expected[path] = hashlib.sha256(git('cat-file', 'blob', ref)).digest()
        return expected


def _retry_delay(header, fallback):
    if not header:
        return fallback
    value = header.strip()
    if re.fullmatch(r'[0-9]+', value):
        return min(float(value), MAX_RETRY_AFTER)
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            # Only the asctime form of HTTP-date omits the UTC designator.
            if not re.fullmatch(r'(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) [A-Z][a-z]{2} '
                                r'[ 0-9][0-9] [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4}', value):
                return fallback
            when = when.replace(tzinfo=timezone.utc)
        return min(max(0, when.timestamp() - time.time()), MAX_RETRY_AFTER)
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return fallback


def _retry_read(url, read):
    """Retry only explicit HTTP 429 and 5xx responses."""
    for attempt in range(len(RETRY_PAUSES) + 1):
        header = None
        try:
            return read()
        except urllib.error.HTTPError as error:
            status = error.code
            if status != 429 and not 500 <= status <= 599:
                raise
            header = error.headers.get('Retry-After') if error.headers else None
            error.close()
            cause = error
        except subprocess.CalledProcessError as error:
            stderr = error.stderr or b''
            match = re.search(rb'^fatal: unable to access [^\r\n]+: '
                              rb'The requested URL returned error: (429|5[0-9]{2})\s*\Z',
                              stderr, re.MULTILINE)
            # After discovery, Git can report a failed POST before a protocol fatal.
            # Anchor to Git's own diagnostic so remote progress cannot request retries.
            if not match and not re.search(rb'^fatal: Authentication failed', stderr, re.MULTILINE):
                match = re.search(rb'^error: RPC failed; HTTP (429|5[0-9]{2})(?=\s|$)',
                                  stderr, re.MULTILINE)
            if not match:
                if error.stderr:
                    sys.stderr.write(error.stderr.decode(errors='replace'))
                raise
            status = int(match[1])
            cause = error
        if attempt == len(RETRY_PAUSES):
            raise OSError(f'HTTP {status} at {url} after {attempt + 1} attempts: '
                          'server overloaded, try again later') from cause
        time.sleep(_retry_delay(header, RETRY_PAUSES[attempt]))


def _download(url):
    def read():
        with urllib.request.urlopen(url, timeout=15) as response:
            return response.read(MAX_BYTES + 1)

    return _retry_read(url, read)


def profiles(*, source=None, fetch=None, repository=None):
    contract = json.loads(CONTRACT.read_text())
    if contract['repository'] != 'intigraph/seeds':
        raise ValueError('unexpected profile owner')
    if not re.fullmatch(r'[0-9a-f]{40}', contract['commit']):
        raise ValueError('profile source is not immutable')
    rows = contract['profiles']
    if (len(rows) != len(PROFILE_PATHS)
            or {r.get('role'): r.get('path') for r in rows} != PROFILE_PATHS):
        raise ValueError('unexpected Seeds profile paths or roles')
    local = repository or os.environ.get('CAMAYOC_SEEDS_GIT') or source
    origin = str(Path(local).resolve()) if local else _url(contract, 'git_url_template')
    expected = _checksums(contract, origin)
    result = []
    for row in rows:
        relative = row['path']
        if source is not None:
            root = Path(source).resolve()
            path = (root/relative).resolve()
            if not path.is_relative_to(root):
                raise ValueError('profile path escapes source')
            with path.open('rb') as stream:
                data = stream.read(MAX_BYTES + 1)
        else:
            url = _url(contract, 'raw_url_template', path=relative)
            data = (fetch or _download)(url)
        if len(data) > MAX_BYTES or hashlib.sha256(data).digest() != expected[relative]:
            raise ValueError('Seeds source profile checksum mismatch')
        if row['role'] == 'full-profile':
            result.append((Path(relative).stem, data.decode()))
    return result


def load(server):
    import quipu_auth
    # Resolve every byte before the first write. The normal installer supplies
    # authority; this module has no schedule, fallback credential or write retry.
    rows = profiles(source=os.environ.get('CAMAYOC_SEEDS_SOURCE'))
    headers = {**quipu_auth.write_headers(server), 'X-Quipu-Client': 'camayoc-bootstrap'}
    for name, turtle in rows:
        request = urllib.request.Request(server.rstrip('/')+'/shapes',
            data=json.dumps({'action': 'load', 'name': 'seeds-'+name, 'turtle': turtle}).encode(),
            headers=headers)
        with urllib.request.urlopen(request, timeout=20) as response:
            outcome = json.load(response)
        if outcome.get('error') or outcome.get('conforms') is False:
            raise ValueError('Seeds profile load unproved; no retry')
    print('Seeds-owned source profiles submitted; installation smoke still required')


if __name__ == '__main__':
    if sys.argv[1] == '--check':
        profiles(source=os.environ.get('CAMAYOC_SEEDS_SOURCE'))
    else:
        load(sys.argv[1])
