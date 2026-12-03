"""Free-text recall and visible partial-result contracts, without a live store."""
import contextlib
import io
import unittest
from unittest.mock import patch

from camayoc_cli import cli, memory, planes, quipu


class RecallSearchTests(unittest.TestCase):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['recall', *args])
        return code, out.getvalue(), err.getvalue()

    def test_typed_positional_and_query_flag(self):
        hit = {'entity': 'urn:memory:dinosaur', 'text': '2026-11-30 dinosaur names', 'score': 1}
        for args in [('directive', 'dinosaur names'), ('directive', '--query', 'dinosaur names')]:
            with self.subTest(args=args), patch.object(quipu.Client, 'search', return_value={'results': [hit]}) as search:
                code, out, err = self.run_cli(*args)
                self.assertEqual(0, code, err)
                self.assertIn('2026-11-30 dinosaur names', out)
                self.assertEqual('', err)
                self.assertEqual('dinosaur names', search.call_args.args[0])
                self.assertEqual([[quipu.ROOT_GRAPH], list(planes.iris().values())],
                                 [c.kwargs["graphs"] for c in search.call_args_list])
                self.assertTrue(search.call_args.kwargs['entity_type'].endswith('/Directive'))

    def test_entityless_search_only_queries_memory_types(self):
        for args in [('dinosaur names',), ('--query', 'dinosaur names')]:
            with patch.object(quipu.Client, 'search', return_value={'results': []}) as search:
                self.assertEqual(0, self.run_cli(*args)[0])
                self.assertEqual(10, search.call_count)
                self.assertEqual(5, len({c.kwargs['entity_type'] for c in search.call_args_list}))

    def test_search_request_uses_hybrid(self):
        client = quipu.Client()
        with patch.object(client, '_request', return_value={'results': []}) as request:
            client.search('dinosaur names', graphs=['urn:memory'], limit=51)
        request.assert_called_once_with('/search', {'query': 'dinosaur names', 'mode': 'hybrid',
                                                  'graphs': ['urn:memory'], 'limit': 51})

    def test_overflow_warns_even_in_json_and_limit_acknowledges_it(self):
        hits = [{'entity': f'urn:memory:{i}', 'text': 'match', 'score': 1} for i in range(51)]
        for args, expected in [(('directive', 'match'), 1), (('directive', 'match', '--json'), 1),
                               (('directive', 'match', '--limit', '10'), 0)]:
            with patch.object(quipu.Client, 'search', return_value={'results': hits}):
                code, out, err = self.run_cli(*args)
            self.assertEqual(expected, code)
            self.assertIn('51 matches', err)
            self.assertIn('Recall truncated', err)
            self.assertTrue(out)

    def test_server_truncation_and_malformed_response(self):
        with patch.object(quipu.Client, 'search', return_value={'results': [], 'truncated': True}):
            self.assertEqual(1, self.run_cli('directive', 'match')[0])
        with patch.object(quipu.Client, 'search', return_value={}):
            self.assertEqual(3, self.run_cli('directive', 'match')[0])

    def test_unfiltered_recall_overflow_is_nonzero(self):
        rows = [{'iri': f'urn:memory:{i}', 'body': 'directive'} for i in range(51)]
        with patch.object(quipu.Client, 'ask', return_value={'rows': rows}):
            code, out, err = self.run_cli('directive', '--json')
        self.assertEqual(1, code)
        self.assertIn('51 matches', err)
        self.assertIn('"overflow": true', out)

    def test_explicit_limit_changes_structured_query_cap(self):
        with patch.object(quipu.Client, 'query', return_value=[]) as query:
            self.assertEqual(0, self.run_cli('directive', '--limit', '100')[0])
        self.assertIn('LIMIT 101', query.call_args.args[0])

    def test_search_filter_combination_refuses_without_network(self):
        with patch.object(quipu.Client, 'search') as search:
            self.assertEqual(2, self.run_cli('directive', 'match', '--applies-to', 'crew')[0])
            search.assert_not_called()


if __name__ == '__main__':
    unittest.main()
