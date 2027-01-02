"""External Seeds data is pinned, bounded and resolved before any installer write."""
import email.message
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys
import unittest
from unittest.mock import Mock, call, patch
import urllib.error

from rdflib_guard import requires_rdflib
import seeds_fixture

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('seed_profile', ROOT/'scripts/seed_profile.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class Source(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], env=self.env)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {k: v for k, v in m.os.environ.items() if not k.startswith('GIT_')}
        self.env['CAMAYOC_SEEDS_GIT'] = str(self.root)
        self.enterContext(patch.dict(m.os.environ, self.env))
        self.git('init', '-q', '--object-format=sha1')
        self.git('config', 'user.name', 'Example')
        self.git('config', 'user.email', 'tester@example.org')
        self.contract = json.loads(m.CONTRACT.read_text())
        self.assertIs(self.contract['automatic_load'], False)
        self.assertIs(self.contract['vendored'], False)
        self.assertRegex(self.contract['commit'], r'^[0-9a-f]{40}$')
        self.assertEqual(self.contract['repository'], 'intigraph/seeds')
        self.full = 'shapes/seeds.shapes.ttl'
        self.gate = 'shapes/quipu-gate.shapes.ttl'
        (self.root/'shapes').mkdir()
        for path, name in [(self.full, 'full'), (self.gate, 'gate')]:
            (self.root/path).write_text(f'<urn:{name}> <urn:p> <urn:o> .')
        self.git('add', 'shapes')
        self.git('commit', '-qm', 'fixture')
        self.pin = self.git('rev-parse', 'HEAD').decode().strip()
        self.contract.update(commit=self.pin,
                             raw_url_template='https://example.org/{repository}/{commit}/{path}')
        self.path = self.root/'contract.json'
        self.path.write_text(json.dumps(self.contract))
        self.enterContext(patch.object(m, 'CONTRACT', self.path))

    def test_verified_blobs_and_only_full_profile_returned(self):
        expected = {path: hashlib.sha256(self.git('show', f'{self.pin}:{path}')).digest()
                    for path in (self.full, self.gate)}
        self.assertEqual(m._checksums(self.contract, str(self.root)), expected)
        urls = {f'https://example.org/intigraph/seeds/{self.pin}/{path}':
                (self.root/path).read_bytes() for path in expected}
        fetch = Mock(side_effect=urls.__getitem__)
        self.assertEqual(m.profiles(fetch=fetch), [('seeds.shapes', (self.root/self.full).read_text())])
        self.assertEqual({call.args[0] for call in fetch.call_args_list}, set(urls))
        for url in urls:
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                m.profiles(fetch={**urls, url: b'changed'}.__getitem__)

    def test_wrong_owner_mutable_short_pin_and_path_refused_before_fetch(self):
        for changes in ({'repository': 'other/repo'}, {'commit': 'main'},
                        {'commit': self.pin[:12]}, {'commit': 'HEAD'},
                        {'profiles': [{'path': '../other'}, self.contract['profiles'][1]]}):
            self.path.write_text(json.dumps({**self.contract, **changes}))
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                m.profiles(fetch=lambda _: self.fail('unexpected fetch'))

    def test_new_head_cannot_authorize_changed_bytes(self):
        original = (self.root/self.full).read_bytes()
        (self.root/self.full).write_bytes(b'changed')
        self.git('commit', '-qam', 'move branch')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            m.profiles(source=self.root)
        (self.root/self.full).write_bytes(original)
        self.assertEqual(m.profiles(source=self.root), [('seeds.shapes', original.decode())])

    def test_bad_checksum_stops_before_credentials_or_write(self):
        for path in (self.full, self.gate):
            original = (self.root/path).read_bytes()
            (self.root/path).write_bytes(b'changed')
            auth = Mock()
            with (self.subTest(path=path),
                  patch.dict(m.os.environ, CAMAYOC_SEEDS_SOURCE=str(self.root)),
                  patch.dict(sys.modules, quipu_auth=auth),
                  patch.object(m.urllib.request, 'urlopen') as request):
                with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                    m.load('https://example.org')
                auth.write_headers.assert_not_called()
                request.assert_not_called()
            (self.root/path).write_bytes(original)

    def test_bootstrap_rejects_tampering_before_server_setup(self):
        (self.root/self.full).write_bytes(b'changed')
        # The fixture commit is absent from the real manifest. Exercise the
        # bootstrap entrypoint with a private copy of the synthetic contract.
        import shutil
        (self.root/'scripts').mkdir()
        (self.root/'shapes/aegis').mkdir()
        shutil.copy(self.path, self.root/'shapes/aegis/seeds-profile.json')
        shutil.copy(m.__file__, self.root/'scripts/seed_profile.py')
        result = subprocess.run(['bash', ROOT/'scripts/bootstrap.sh'], capture_output=True,
                                text=True, env={**self.env, 'CLAUDE_PLUGIN_ROOT': str(self.root),
                                                'CAMAYOC_SEEDS_SOURCE': str(self.root),
                                                'QUIPU_SERVER': 'invalid://example.org'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('checksum mismatch', result.stderr)

    def download(self, *outcomes):
        """Resolve both profiles; `outcomes` precede the correct responses."""
        queue = [urllib.error.HTTPError('https://example.org', o[0], o[1],
                                        email.message.Message(), io.BytesIO())
                 if isinstance(o, tuple) else o for o in outcomes]

        def respond(url, timeout):
            outcome = queue.pop(0) if queue else (self.root/url.split(self.pin+'/')[1]).read_bytes()
            if isinstance(outcome, Exception):
                raise outcome
            return io.BytesIO(outcome)

        self.request = Mock(side_effect=respond)
        self.sleep = Mock()
        with (patch.object(m.urllib.request, 'urlopen', self.request),
              # Only the resolver's binding: subprocess polls with time.sleep.
              patch.object(m, 'time', Mock(sleep=self.sleep, time=Mock(return_value=10)))):
            return m.profiles()

    def test_transient_download_status_recovers_after_a_pause(self):
        expected = [('seeds.shapes', (self.root/self.full).read_text())]
        for status in ((429, 'Too Many Requests'), (500, 'error'), (503, 'max_conn'), (599, 'edge')):
            for failures in (1, 2, 3):
                with self.subTest(status=status, failures=failures):
                    self.assertEqual(self.download(*[status]*failures), expected)
                    self.assertEqual(self.request.call_count, failures + 2)
                    self.assertEqual(self.sleep.call_args_list,
                                     [call(s) for s in m.RETRY_PAUSES[:failures]])
        self.assertEqual(self.sleep.call_args_list, [call(5), call(20), call(60)])

    def test_retry_after_seconds_date_cap_and_invalid_fallback(self):
        for value, delay in [('17', 17), ('999999', 120), ('invalid', 5), ('-1', 5),
                             ('Thu, 01 Jan 1970 00:00:45 GMT', 35),
                             ('Thu Jan  1 00:00:45 1970', 35),
                             ('Thu Jan  1 00:05:00 1970', 120),
                             ('Thu, 01 Jan 1970 00:00:45', 5)]:
            headers = email.message.Message()
            headers['Retry-After'] = value
            with self.subTest(value=value):
                self.download(urllib.error.HTTPError('https://example.org', 429, 'slow',
                                                     headers, io.BytesIO()))
                self.sleep.assert_called_once_with(delay)

    def test_fourth_transient_status_is_a_clear_final_error(self):
        with self.assertRaisesRegex(
                OSError, 'HTTP 503 at https://.* after 4 attempts: server overloaded, try again later'
        ) as caught:
            self.download((429, 'slow'), (500, 'error'), (502, 'error'), (503, 'max_conn'))
        self.assertIn(self.full, str(caught.exception))
        self.assertEqual(self.request.call_count, 4)
        self.assertEqual(self.sleep.call_args_list, [call(5), call(20), call(60)])

    def fetch_pin(self, *errors):
        run = subprocess.check_output
        failures = iter(errors)
        self.fetches = []
        self.sleep = Mock()

        def transport(command, **kwargs):
            if 'fetch' in command:
                self.assertEqual(kwargs['env']['LC_ALL'], 'C')
                self.fetches.append(command)
                message = next(failures, None)
                if message:
                    raise subprocess.CalledProcessError(128, command, stderr=message)
            return run(command, **kwargs)  # Only the local fixture repository.

        with (patch.object(subprocess, 'check_output', side_effect=transport),
              patch.object(m, 'time', Mock(sleep=self.sleep))):
            return m._checksums(self.contract, str(self.root))

    def test_git_retries_same_pin_then_verifies_blobs(self):
        errors = [b'fatal: unable to access repository: The requested URL returned error: ' + code
                  for code in (b'429', b'500', b'503')]
        expected = self.fetch_pin(*errors)
        self.assertEqual(expected[self.full], hashlib.sha256((self.root/self.full).read_bytes()).digest())
        self.assertEqual(self.fetches, [self.fetches[0]] * 4)
        self.assertEqual(self.sleep.call_args_list, [call(5), call(20), call(60)])

    @staticmethod
    def rpc_error(status):
        return (f'error: RPC failed; HTTP {status} curl 22 The requested URL returned error: {status}\n'
                'fatal: expected flush after ref listing\n').encode()

    def test_git_rpc_retries_then_verifies_pin(self):
        with patch.dict(os.environ, LC_ALL='POSIX'):
            expected = self.fetch_pin(self.rpc_error(503), self.rpc_error(429))
            self.assertEqual(os.environ['LC_ALL'], 'POSIX')
        self.assertEqual(expected[self.full], hashlib.sha256((self.root/self.full).read_bytes()).digest())
        self.assertEqual(self.fetches, [self.fetches[0]] * 3)
        self.assertEqual(self.sleep.call_args_list, [call(5), call(20)])

    def test_git_rpc_exhaustion(self):
        with self.assertRaisesRegex(OSError, 'HTTP 503 .*after 4 attempts: server overloaded, try again later') as caught:
            self.fetch_pin(*[self.rpc_error(503)] * 4)
        self.assertIn(str(self.root), str(caught.exception))
        self.assertEqual(len(self.fetches), 4)
        self.assertEqual(self.sleep.call_args_list, [call(5), call(20), call(60)])

    def test_remote_status_cannot_mask_authentication_failure(self):
        message = (b'remote: The requested URL returned error: 503\n'
                   b'fatal: Authentication failed\n')
        with patch.object(sys, 'stderr', io.StringIO()) as stderr, \
                self.assertRaises(subprocess.CalledProcessError) as caught:
            self.fetch_pin(message)
        self.assertEqual(caught.exception.stderr, message)
        self.assertEqual(stderr.getvalue(), message.decode())
        self.assertEqual(len(self.fetches), 1)
        self.sleep.assert_not_called()

    def test_git_retry_exhaustion_and_permanent_errors(self):
        with self.assertRaisesRegex(OSError, 'HTTP 503 .*server overloaded, try again later') as caught:
            error = b"fatal: unable to access 'https://example.org/': The requested URL returned error: 503"
            self.fetch_pin(*[error] * 4)
        self.assertIn(str(self.root), str(caught.exception))
        self.assertEqual(len(self.fetches), 4)
        self.assertEqual(self.sleep.call_args_list, [call(5), call(20), call(60)])
        for message in (b'The requested URL returned error: 403', b'fatal: bad object 503',
                        self.rpc_error(403), b'remote: ' + self.rpc_error(503),
                        self.rpc_error(503) + b'fatal: Authentication failed\n'):
            with self.subTest(message=message), patch.object(sys, 'stderr', io.StringIO()), \
                    self.assertRaises(subprocess.CalledProcessError):
                self.fetch_pin(message)
            self.assertEqual(len(self.fetches), 1)
            self.sleep.assert_not_called()

    def test_permanent_errors_are_raised_unchanged_without_a_retry(self):
        for error in ((400, 'Bad Request'), (403, 'Forbidden'), (404, 'Not Found'), (428, 'Precondition'),
                      urllib.error.URLError('no route'), TimeoutError('slow')):
            kind = urllib.error.HTTPError if isinstance(error, tuple) else type(error)
            with self.subTest(error=error), self.assertRaises(kind) as caught:
                self.download(error)
            self.assertIs(type(caught.exception), kind)
            if isinstance(error, tuple):
                self.assertEqual(caught.exception.code, error[0])
            self.assertEqual(self.request.call_count, 1)
            self.sleep.assert_not_called()

    def test_wrong_bytes_are_refused_without_another_download(self):
        for before in ((), ((503, 'max_conn'),)):
            with self.subTest(before=before), self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                self.download(*before, b'changed')
            self.assertEqual(self.request.call_count, len(before) + 1)
            self.assertEqual(self.sleep.call_count, len(before))

    def test_shared_fixture_follows_the_pin_and_uses_no_network(self):
        source = json.loads((seeds_fixture.FIXTURE/'source.json').read_text())
        contract = json.loads(seeds_fixture.CONTRACT.read_text())
        self.assertEqual({k: source[k] for k in ('repository', 'commit')},
                         {k: contract[k] for k in ('repository', 'commit')},
                         'refresh tests/fixtures/seeds-profile for the new pin')
        self.assertIn(source['path'], m.PROFILE_PATHS.values())
        copy = (seeds_fixture.FIXTURE/'seeds.shapes.ttl').read_bytes()
        self.assertEqual(source['commit_and_copy_sha256'],
                         seeds_fixture.binding(contract['commit'], copy),
                         'the copy was not refreshed for this pin; see its README.md')
        run = subprocess.check_output
        with (patch('socket.socket', side_effect=AssertionError('network used')),
              patch.object(subprocess, 'check_output', side_effect=run) as commands):
            rows = seeds_fixture.profiles()
        self.assertEqual(rows, [('seeds.shapes', (seeds_fixture.FIXTURE/'seeds.shapes.ttl').read_text())])
        fetches = [c.args[0] for c in commands.call_args_list if 'fetch' in c.args[0]]
        self.assertEqual(len(fetches), 1)
        self.assertTrue(Path(fetches[0][-2]).is_absolute(), fetches)

    @requires_rdflib
    def test_refresh_binds_the_copy_to_the_new_pin(self):
        fixture = self.root/'fixture'
        fixture.mkdir()
        (self.root/self.full).write_text('# note\n\n<urn:a> <urn:p> "new" .\n')
        self.git('add', self.full)
        self.git('commit', '-qm', 'new profile')
        commit = self.git('rev-parse', 'HEAD').decode().strip()
        self.path.write_text(json.dumps({**self.contract, 'commit': commit}))
        seeds_fixture.refresh(self.root, fixture, self.path)
        copy = (fixture/'seeds.shapes.ttl').read_bytes()
        source = json.loads((fixture/'source.json').read_text())
        self.assertEqual(copy.decode(), seeds_fixture.HEADER + '<urn:a> <urn:p> "new" .\n')
        self.assertEqual(source['commit'], commit)
        self.assertEqual(source['commit_and_copy_sha256'], seeds_fixture.binding(commit, copy))
        # Neither a new commit nor new bytes alone keeps the binding.
        self.assertNotEqual(source['commit_and_copy_sha256'], seeds_fixture.binding(self.pin, copy))
        self.assertNotEqual(source['commit_and_copy_sha256'], seeds_fixture.binding(commit, copy + b'\n'))


if __name__ == '__main__': unittest.main()
