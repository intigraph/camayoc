"""Only an explicit not-started safe read may be replayed (y4mc row 10)."""
import io
import json
import unittest
from unittest import mock
from urllib.error import HTTPError
from email.message import Message

from camayoc_cli import quipu


BODY = {'code': 'read_not_started', 'read_started': False, 'error': 'read did not run'}


def shed(body=None, retry='1', code=429):
    headers = Message()
    if retry is not None:
        headers['Retry-After'] = retry
    return HTTPError('http://fixture/query', code, 'fixture refusal', headers,
                     io.BytesIO(json.dumps(BODY if body is None else body).encode()))


def success():
    response = mock.MagicMock()
    response.__enter__.return_value.read.return_value = b'{"rows":[{"fixture":"present"}]}'
    return response


class SafeReadRetryTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(quipu, 'token', return_value='')
        patch.start(); self.addCleanup(patch.stop)
        self.now = 100.0
        clock = mock.patch.object(quipu.time, 'monotonic', side_effect=lambda: self.now)
        clock.start(); self.addCleanup(clock.stop)
        sleep = mock.patch.object(quipu.time, 'sleep', side_effect=self.advance)
        self.sleep = sleep.start(); self.addCleanup(sleep.stop)

    def advance(self, seconds):
        self.now += seconds

    def test_transient_shed_read_waits_then_returns_exact_rows(self):
        for path in ('/query', '/ask', '/resolve', '/health'):
            with self.subTest(path=path), mock.patch.object(
                    quipu.urllib.request, 'urlopen', side_effect=[shed(), success()]) as send:
                self.assertEqual(quipu.Client('http://fixture')._request(path, {}),
                                 {'rows': [{'fixture': 'present'}]})
                self.assertEqual(send.call_count, 2)
                self.assertEqual(send.call_args_list[0].args[0].data,
                                 send.call_args_list[1].args[0].data)
                self.sleep.assert_called_with(1.0)

    def test_forever_shed_has_three_attempt_cap(self):
        with mock.patch.object(quipu.urllib.request, 'urlopen', side_effect=lambda *a, **k: (_ for _ in ()).throw(shed())) as send:
            with self.assertRaisesRegex(quipu.QuipuError, 'retry limit reached'):
                quipu.Client('http://fixture').query('ASK {}')
            self.assertEqual(send.call_count, 3)
            self.assertEqual(self.sleep.call_count, 2)

    def test_one_deadline_covers_sleep_and_network(self):
        with mock.patch.object(quipu.urllib.request, 'urlopen', side_effect=[shed(), success()]) as send:
            quipu.Client('http://fixture', timeout=2).query('ASK {}')
            self.assertEqual([c.kwargs['timeout'] for c in send.call_args_list], [2, 1])

    def test_existing_replay_deadline_is_not_extended(self):
        with mock.patch.object(quipu.urllib.request, 'urlopen', side_effect=shed()) as send:
            with self.assertRaisesRegex(quipu.TimedOut, 'remaining safe-read deadline'):
                quipu.Client('http://fixture', deadline=100.5).query('ASK {}')
            self.assertEqual(send.call_count, 1)
            self.sleep.assert_not_called()

    def test_no_unsafe_or_unexplained_retry(self):
        cases = [('/knot', BODY, '1', 429), ('/update', BODY, '1', 429),
                 ('/query', {'code': 'read_not_started', 'read_started': True}, '1', 429),
                 ('/query', {'code': 'read_not_started'}, '1', 429),
                 ('/query', {'error': 'rate limited'}, '1', 429),
                 ('/query', BODY, None, 429), ('/query', BODY, 'garbage', 429),
                 ('/query', BODY, '60', 429), ('/query', BODY, '1', 503)]
        for path, body, retry, code in cases:
            with self.subTest(path=path, body=body, retry=retry, code=code), mock.patch.object(
                    quipu.urllib.request, 'urlopen', side_effect=shed(body, retry, code)) as send:
                with self.assertRaises(quipu.QuipuError):
                    quipu.Client('http://fixture')._request(path, {})
                self.assertEqual(send.call_count, 1)
        self.sleep.assert_not_called()

    def test_retry_after_http_date(self):
        with mock.patch.object(quipu.time, 'time', return_value=0):
            self.assertEqual(quipu._retry_after('Thu, 01 Jan 1970 00:00:02 GMT'), 2)
        for value in (None, '', '-1', 'NaN', 'inf', '31'):
            self.assertIsNone(quipu._retry_after(value))
