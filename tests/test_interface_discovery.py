"""Discovery execution cannot silently skip a domain or mistake failure for absence."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import interface_discovery as discovery
import jev


DOMAIN = {'name': 'synthetic', 'commands': [
    {'name': 'synthetic.show', 'summary': 'Read one synthetic record', 'questions': [
        {'kind': 'discovery', 'question': 'How can I read one synthetic record?',
         'routes': 'synthetic.show'}]},
    {'name': 'synthetic.list', 'summary': 'List synthetic records', 'questions': [
        {'kind': 'discovery', 'question': 'How can I list synthetic records?',
         'routes': 'synthetic.list'}]},
]}


class DiscoveryControls(unittest.TestCase):
    def test_routing_description_uses_declared_parameter_help(self):
        command = {'summary': 'List records', 'parameters': {
            'json': {'help': 'Return JSON'}, 'where': {'help': 'Filter field=value'}}}
        text = discovery.description(command)
        self.assertIn('Return JSON', text)
        self.assertIn('Filter field=value', text)

    def test_scorer_poses_command_routing_not_graph_question_selection(self):
        client = unittest.mock.Mock()
        scorer = discovery.CommandScorer(client)
        suite = [discovery.competency.Question('synthetic.show', 1, 'Read one record',
                                              'interfaces', 'synthetic.toml', 1)]
        scorer._run_flat('Show one record', suite)
        args, kwargs = client.choice.call_args
        self.assertIn('user request to an interface', args[1])
        self.assertEqual({'synthetic.show': 'Read one record'}, args[2])
        self.assertIn('None of these declared commands', kwargs['none_text'])

    def evaluate(self, key='', verdict=None, error=None, domain=None):
        output = []
        with patch.object(jev, 'resolve_key', return_value=key), \
                patch.object(jev, 'JevClient') as client, \
                patch.object(discovery.competency, 'map_question') as mapper:
            mapper.side_effect = error
            mapper.return_value = verdict
            results = discovery.evaluate(domain or DOMAIN, output.append)
        return results, output, client, mapper

    def test_missing_key_reports_every_question_without_network(self):
        results, output, client, mapper = self.evaluate()
        self.assertEqual(['not_run', 'not_run'], [r['state'] for r in results])
        for command in DOMAIN['commands']:
            self.assertTrue(any('NOT RUN discovery ' + command['name'] in s for s in output))
        client.assert_not_called()
        mapper.assert_not_called()

    def test_secure_file_credential_uses_normal_resolver(self):
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder) / 'key'
            key.write_text('synthetic-key-for-offline-test')
            key.chmod(0o600)
            with patch.dict(os.environ, {'HOME': folder,
                                       'TYPESAFE_API_KEY_FILE': str(key)}, clear=True), \
                    patch.object(jev, 'JevClient') as client, \
                    patch.object(discovery.competency, 'map_question', return_value={
                        'outcome': 'mapped', 'competency_id': 'synthetic.show',
                        'confidence': 0.9}):
                result = discovery.evaluate({'name': 'synthetic',
                                             'commands': DOMAIN['commands'][:1]}, lambda _: None)
            client.assert_called_once_with(api_key='synthetic-key-for-offline-test')
            self.assertEqual('passed', result[0]['state'])

    def test_wrong_route_low_confidence_and_abstention_fail(self):
        for outcome, route, confidence in [
            ('mapped', 'synthetic.list', 0.99),
            ('human_reads', None, 0.74),
            ('abstained', None, 0.99),
            ('mapped', 'synthetic.show', None),
        ]:
            with self.subTest(outcome=outcome, route=route, confidence=confidence):
                results, output, _, _ = self.evaluate('synthetic-key', {
                    'outcome': outcome, 'competency_id': route, 'confidence': confidence},
                    domain={'name': 'synthetic', 'commands': DOMAIN['commands'][:1]})
                self.assertEqual('failed', results[0]['state'])
                self.assertTrue(output[0].startswith('FAIL discovery'))

    def test_threshold_accepts_only_the_declared_route(self):
        results, _, _, _ = self.evaluate('synthetic-key', {
            'outcome': 'mapped', 'competency_id': 'synthetic.show', 'confidence': 0.75},
            domain={'name': 'synthetic', 'commands': DOMAIN['commands'][:1]})
        self.assertEqual('passed', results[0]['state'])

    def test_provider_failure_is_not_missing_key_and_does_not_echo_error(self):
        results, output, _, _ = self.evaluate('synthetic-key',
                                            error=jev.JevUnavailable('synthetic-secret'))
        self.assertEqual(['failed', 'failed'], [r['state'] for r in results])
        self.assertNotIn('synthetic-secret', json.dumps(results) + str(output))

    def test_malformed_credential_is_a_failure_without_network(self):
        with patch.object(jev, 'resolve_key', side_effect=jev.JevUnavailable('synthetic-secret')), \
                patch.object(jev, 'JevClient') as client:
            results = discovery.evaluate(DOMAIN, lambda _: None)
        self.assertTrue(all(r['state'] == 'failed' for r in results))
        self.assertNotIn('synthetic-secret', json.dumps(results))
        client.assert_not_called()

    def test_invalid_declared_route_is_not_scored(self):
        domain = copy.deepcopy(DOMAIN)
        domain['commands'][0]['questions'][0]['routes'] = 'synthetic.list'
        results, _, _, mapper = self.evaluate(domain=domain)
        self.assertEqual('failed', results[0]['state'])
        mapper.assert_not_called()

    def test_require_run_refuses_missing_evidence(self):
        import interface_fixture
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(discovery, 'ROOT', interface_fixture.generate(Path(folder))), \
                patch.object(jev, 'resolve_key', return_value=''), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            code = discovery.main(['--domain', 'sample', '--json', '--require-run'])
        self.assertEqual(2, code)
        self.assertTrue(all(r['state'] == 'not_run' for r in json.loads(output.getvalue())))


class DeclaredDiscovery(unittest.TestCase):
    def test_every_declared_discovery_question_has_a_named_result(self):
        import interface_fixture
        with tempfile.TemporaryDirectory() as folder:
            generated = interface_fixture.generate(Path(folder))
            domains = json.loads((generated / 'camayoc_cli/data/interfaces.json').read_text())
        for name, domain in domains.items():
            with self.subTest(domain=name):
                results = discovery.evaluate(domain)
                expected = [(c['name'], q['question']) for c in domain['commands']
                            for q in c['questions'] if q['kind'] == 'discovery']
                self.assertEqual(expected, [(r['command'], r['question']) for r in results])
                failures = [{k: r[k] for k in ('command', 'question', 'reason')}
                            for r in results if r['state'] == 'failed']
                self.assertFalse(failures, failures)


if __name__ == '__main__':
    unittest.main()
