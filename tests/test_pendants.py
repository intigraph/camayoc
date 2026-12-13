"""Synthetic public recipes and the boundary around local data."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from camayoc_cli import cli, interfaces, mcp, memory, pendants, quipu

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import interface_tools


SOURCE = """
name = "catalog"
private = false
[[commands]]
name = "catalog.lookup"
reach = "read"
records = "none"
summary = "Look up a public entry by label"
runsVia = "stored-query"
query = "entries"
[commands.parameters.label]
positional = true
pattern = "^[a-z]+$"
help = "Entry label"
[[commands.questions]]
kind = "answer"
question = "Which entry matches the label?"
[[commands.questions]]
kind = "discovery"
question = "How do I find an entry?"
routes = "catalog.lookup"
[[commands.questions]]
kind = "refusal"
question = "Does an invalid label refuse before the query?"
"""


class PendantTests(unittest.TestCase):
    def test_export_and_routes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp, CAMAYOC_INTERFACE_ROOT=tmp):
            root = Path(tmp)
            export = root / 'export.json'
            result = {'rows': [{'domain': 'catalog', 'toml': SOURCE}]}
            export.write_text(json.dumps(result))
            for path, data in interface_tools.generate(root, export=export).items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data)
            config = root / '.config/camayoc/interfaces/catalog.toml'
            config.parent.mkdir(parents=True)
            config.write_text('[commands.lookup]\nenabled = false')
            with patch.object(quipu.Client, 'ask', return_value={'rows': [{'label': 'one'}]}) as ask:
                self.assertNotEqual(0, mcp.call('catalog_lookup', {'label': 'one'}).code)
                config.write_text('[commands.lookup]\nenabled = true')
                self.assertNotEqual(0, mcp.call('catalog_lookup', {'label': '1'}).code)
                ask.assert_not_called()
                out = mcp.call('catalog_lookup', {'label': 'one'})
                self.assertEqual(0, out.code, out.lines)
                ask.assert_called_once_with('entries', {'label': 'one'})
                with patch('sys.stdout', new_callable=io.StringIO) as stdout:
                    self.assertEqual(0, cli.main(['catalog', 'lookup', 'one']))
                self.assertEqual(stdout.getvalue().strip(), out.lines[0])
            export.write_text(json.dumps(dict(result, truncated=True)))
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                interface_tools.generate(root, export=export)

    def test_private_refusal(self):
        for via in ('http', 'mcp', 'stored-query', 'pendant'):
            command = {'name': 'sample.lookup', 'runsVia': via, 'reach': 'read', 'records': 'none'}
            domain = {'private': True, 'commands': [command]}
            with self.assertRaisesRegex(ValueError, 'public'):
                interface_tools.validate_adapter(domain, command)
            with patch.object(interfaces, 'definitions', return_value={'sample': domain}), patch.object(pendants, 'call') as run:
                self.assertNotEqual(0, interfaces.call('sample.lookup', {}).code)
                run.assert_not_called()

    def recipe(self, kind, args=None, **fields):
        command = {'runsVia': 'pendant', 'recipe': dict(fields, kind=kind),
                   'reach': 'read', 'records': 'none', 'parameters': dict.fromkeys(args or {}, {})}
        interface_tools.validate_adapter({'private': False}, command)
        return pendants.call(command, args or {}, {'enabled': True, 'url': 'https://example.invalid'})

    def test_recipes(self):
        with patch.object(quipu.Client, '_request', return_value={'triples': []}) as request:
            query = 'CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }'
            self.assertEqual(0, self.recipe('construct', sparql=query).code)
            request.assert_called_once_with('/query', {'query': query, 'verbose': True})
            request.return_value = {'truncated': True, 'triples': []}
            self.assertNotEqual(0, self.recipe('construct', sparql=query).code)
        with patch.object(quipu.Client, 'ask', return_value={'rows': []}) as ask:
            self.assertEqual(0, self.recipe('stored-query', {'label': 'one'}, query='entries').code)
            ask.assert_called_once_with('entries', {'label': 'one'})
        with patch.object(memory, 'recall', return_value=memory.Outcome(0)) as recall:
            self.assertEqual(0, self.recipe('memory-recall', {'topic': 'foo'}, entity='ruling').code)
            recall.assert_called_once_with('ruling', {'topic': 'foo'})

    def test_neighbours(self):
        hits = {'results': [{'entity': 'urn:seed'}]}
        rows = [{'s': 'urn:a', 'o': 'urn:seed'}, {'s': 'urn:seed', 'o': 'urn:z'}]
        with patch.object(quipu.Client, 'search', return_value=hits), patch.object(quipu.Client, 'query', return_value=rows) as query:
            result = self.recipe('search-neighbours', {'query': 'term'})
            self.assertEqual(['urn:z', 'urn:a'], [r['entity'] for r in result.data['result']['neighbours']])
            self.assertIn('<urn:seed>', query.call_args.args[0])
            hits['results'][0]['entity'] = 'urn:seed> }'
            self.assertNotEqual(0, self.recipe('search-neighbours', {'query': 'term'}).code)
            query.assert_called_once()

    def test_http_and_mcp(self):
        config = {'enabled': True, 'url': 'https://example.invalid'}
        with patch.object(pendants, '_post', return_value=({'ok': True}, None)) as post:
            self.assertEqual(0, pendants.call({'runsVia': 'http'}, {'a': 'b'}, config).code)
            post.assert_called_once_with(config['url'], {'a': 'b'}, {})
        for via in ('mcp', 'bobbin-bundle'):
            init = {'protocolVersion': mcp.PROTOCOL, 'capabilities': {'tools': {}}}
            replies = [({'jsonrpc': '2.0', 'id': 1, 'result': init}, 'session'), (None, None),
                       ({'jsonrpc': '2.0', 'id': 2, 'result': {'content': []}}, None)]
            with patch.object(pendants, '_post', side_effect=replies) as post:
                if via == 'mcp':
                    out = pendants.call({'runsVia': via, 'tool': 'context'}, {}, config)
                else:
                    out = self.recipe(via, tool='context')
                self.assertEqual(0, out.code)
                self.assertEqual(post.call_args.args[1]['params'], {'name': 'context', 'arguments': {}})
                self.assertEqual(post.call_args.args[2]['Mcp-Session-Id'], 'session')
