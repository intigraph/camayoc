"""st-grant/v0 contract checks: observations never become authorization."""
import contextlib
import copy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from camayoc_cli import cli, grant, interfaces, mcp, memory
import interface_fixture


class GrantTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        data = patch.object(interfaces, 'DATA', interface_fixture.generate(Path(self.tmp.name)) / 'camayoc_cli/data')
        data.start()
        self.addCleanup(data.stop)
        self.path = Path(self.tmp.name) / 'grant.json'
        folder = Path(self.tmp.name) / '.config/camayoc/interfaces'
        folder.mkdir(parents=True)
        for name in ('brief', 'sample'):
            (folder / (name + '.toml')).write_text('')
        self.record = dict(schema='st-grant/v0', mode='observe', signed=False,
                           item='fixture', job='worker', principal='worker',
                           resolved_at=datetime.now(timezone.utc).isoformat(),
                           expires=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                           rule=2, rule_name='template', template='fixture', assigned_by=None,
                           commands=[dict(name='brief.rikuy-pin', bound={'tag': 'private-tag'}, limits={}),
                                     dict(name='sample.show', bound={'id': 'contact-fixture'}, limits={}),
                                     dict(name='brief.level', bound={}, limits={'level': {'max': '50'}})],
                           removed=[dict(name='brief.stop', reason='ambiguous-bind')], knowledge=[])
        self.env = patch.dict(os.environ, {'CAMAYOC_GRANT': str(self.path), 'HOME': self.tmp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.write()

    def write(self):
        self.record.pop('digest', None)
        self.record['digest'] = grant.digest(self.record)
        self.path.write_text(json.dumps(self.record))

    def verdict(self, command, args, reason):
        event, values = grant.evaluate(command, args, self.path)
        self.assertEqual(reason, event['reason'])
        self.assertEqual('allowed' if reason is None else 'would-refuse', event['verdict'])
        return values

    def test_binding_fill_and_explicit_mismatch(self):
        self.assertEqual({'tag': 'private-tag'}, self.verdict('brief.rikuy-pin', {}, None))
        self.assertEqual({'tag': 'other'}, self.verdict('brief.rikuy-pin', {'tag': 'other'}, 'bound-mismatch:tag'))
        self.verdict('brief.rikuy-pin', {'tag': 'private-tag'}, None)

    def test_bound_parameter_leaves_mcp_schema_without_changing_disk(self):
        before = (interfaces.DATA / 'interface-mcp-tools.json').read_bytes()
        tool = next(t for t in mcp.tools() if t['name'] == 'sample_show')
        self.assertNotIn('id', tool['inputSchema']['properties'])
        self.assertNotIn('id', tool['inputSchema']['required'])
        self.assertEqual(before, (interfaces.DATA / 'interface-mcp-tools.json').read_bytes())

    def test_invalid_grant_preserves_mcp_schema(self):
        self.path.write_text('bad')
        tool = next(t for t in mcp.tools() if t['name'] == 'sample_show')
        self.assertIn('id', tool['inputSchema']['required'])

    def test_removed_not_granted_and_limits(self):
        self.verdict('brief.stop', {}, 'removed:ambiguous-bind')
        self.verdict('brief.unknown', {}, 'not-granted')
        for value in ('51', 'NaN', 'Infinity', 'bad'):
            self.verdict('brief.level', {'level': value}, 'limit:level')
        self.verdict('brief.level', {}, 'limit:level')
        self.verdict('brief.level', {'level': '50'}, None)

    def test_invalid_and_expired_do_not_fill(self):
        for payload in ('bad', '[]', '{}'):
            self.path.write_text(payload)
            self.assertEqual({}, self.verdict('brief.rikuy-pin', {}, 'grant-invalid'))
        self.write()
        self.record['digest'] = 'wrong'
        self.path.write_text(json.dumps(self.record))
        self.verdict('brief.rikuy-pin', {}, 'grant-invalid')
        self.record['expires'] = '2000-01-01T00:00:00Z'
        self.write()
        self.assertEqual({}, self.verdict('brief.rikuy-pin', {}, 'expired'))
        self.record['expires'] = 'tomorrow'
        self.write()
        self.verdict('brief.rikuy-pin', {}, 'grant-invalid')

    def test_schema_validation(self):
        original = copy.deepcopy(self.record)
        for key, value in [('mode', 'enforce'), ('signed', True), ('commands', {}),
                           ('removed', [None]), ('rule', 7), ('expires', '2099-01-01')]:
            self.record = dict(original, **{key: value})
            self.write()
            self.verdict('brief.rikuy-pin', {}, 'grant-invalid')

    def test_log_private_digest_only_and_both_clocks(self):
        grant.observe('brief.rikuy-pin', {})
        log = Path(str(self.path) + '.observe.jsonl')
        self.assertEqual(0o600, log.stat().st_mode & 0o777)
        event = json.loads(log.read_text())
        self.assertNotIn('private-tag', log.read_text())
        self.assertEqual(grant.digest({'tag': 'private-tag'}), event['arguments_digest'])
        self.assertEqual(self.record['digest'], event['grant_digest'])
        self.assertIsInstance(event['monotonic_ns'], int)
        self.assertIsNotNone(datetime.fromisoformat(event['wall_time']).utcoffset())
        log.chmod(0o644)
        grant.observe('brief.rikuy-pin', {})
        self.assertEqual(2, len(log.read_text().splitlines()))
        self.assertEqual(0o600, log.stat().st_mode & 0o777)

    def test_cli_and_mcp_external_dispatch_continue_on_mismatch(self):
        outcome = memory.Outcome(0, ['adapter ran'])
        with patch('camayoc_cli.external_cli.call', return_value=outcome) as adapter:
            self.assertEqual(outcome, interfaces.call('brief.rikuy-pin', {'tag': 'other'}))
            self.assertEqual('other', adapter.call_args.args[2]['tag'])
            self.assertEqual(outcome, mcp.call('brief_rikuy_pin', {}))
            self.assertEqual('private-tag', adapter.call_args.args[2]['tag'])
        events = [json.loads(line) for line in Path(str(self.path) + '.observe.jsonl').read_text().splitlines()]
        self.assertEqual(['would-refuse', 'allowed'], [e['verdict'] for e in events])

    def test_local_adapter_cli_omitted_positional_is_filled(self):
        with patch('camayoc_cli.interfaces.resolve') as resolve, patch('camayoc_cli.local_graph.cmd_show') as adapter:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, cli.main(['sample', 'show']))
            self.assertEqual('contact-fixture', adapter.call_args.args[1].id)
            resolve.assert_called_once_with('sample')

    def test_unset_is_identical_and_does_no_io(self):
        os.environ.pop('CAMAYOC_GRANT')
        arguments = {'tag': 'same'}
        with patch('camayoc_cli.grant.load', side_effect=AssertionError('unexpected read')):
            self.assertIs(arguments, grant.observe('brief.rikuy-pin', arguments))
            outcome = memory.Outcome(0, ['unchanged output'])
            with patch('camayoc_cli.external_cli.call', return_value=outcome) as adapter:
                self.assertIs(outcome, interfaces.call('brief.rikuy-pin', arguments))
                self.assertEqual(arguments, adapter.call_args.args[2])
        self.assertFalse(Path(str(self.path) + '.observe.jsonl').exists())

    def test_invalid_grant_and_log_failure_never_block_adapter(self):
        self.path.write_text('bad')
        outcome = memory.Outcome(0, ['ran'])
        with patch('camayoc_cli.external_cli.call', return_value=outcome):
            self.assertIs(outcome, interfaces.call('brief.rikuy-pin', {'tag': 'other'}))
            with patch('camayoc_cli.grant.os.open', side_effect=OSError), contextlib.redirect_stderr(io.StringIO()):
                self.assertIs(outcome, interfaces.call('brief.rikuy-pin', {'tag': 'other'}))
        event = json.loads(Path(str(self.path) + '.observe.jsonl').read_text())
        self.assertEqual('grant-invalid', event['reason'])

    def test_dry_check_runs_nothing_and_writes_nothing(self):
        stdout = io.StringIO()
        with patch('camayoc_cli.external_cli.call', side_effect=AssertionError), contextlib.redirect_stdout(stdout):
            self.assertEqual(0, cli.main(['grant', 'check', 'brief.rikuy-pin', '--arg', 'tag=other']))
        self.assertEqual('bound-mismatch:tag', json.loads(stdout.getvalue())['reason'])
        self.assertFalse(Path(str(self.path) + '.observe.jsonl').exists())


if __name__ == '__main__':
    unittest.main()
