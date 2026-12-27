"""Offline checks for portable command implementations and admission."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rdflib import Graph, Namespace, RDF
from pyshacl import validate

from camayoc_cli import external_cli, memory, quipu, recipes
from scripts import interface_tools

Q = Namespace(recipes.Q)


class RecipeTests(unittest.TestCase):
    def test_no_shell_or_local_program_in_plan(self):
        command = {'runsVia': 'external-cli'}
        for kind, body in [('shell', 'echo'), ('justfile', 'run'), ('argv', ['bash', '-c']),
                           ('argv', ['/bin/tool']), ('steps', [['tool'], ['just']]),
                           ('steps', [['tool'], ['other', '{missing}']])]:
            with self.subTest(body=body), self.assertRaises(ValueError):
                recipes.validate(command, kind, body)
        recipes.validate(command, 'steps', [['first'], ['second', '--verify']])
        with self.assertRaises(ValueError):
            recipes.bind([['tool']], {'tool': '/bin/sh'})

    def test_graph_calls_follow_reach(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(quipu, 'Client') as client, \
                patch.object(memory, 'record', return_value=memory.Outcome(0)) as record:
            config = Path(folder) / 'demo.toml'
            config.touch()
            client.return_value.ask.return_value = {'rows': []}
            for reach, body in [('read', {'query': 'list_events'}), ('write', {'record': 'event'})]:
                command = {'name': 'demo.events', 'runsVia': 'quipu', 'reach': reach}
                command['recipe'] = recipes.pin(command, 'sparql', body)
                client.return_value.query.return_value = [{
                    'kind': 'sparql', 'body': recipes.canonical(body),
                    'sha': command['recipe']['sha256'], 'command': 'urn:camayoc:command:demo.events',
                    'reach': reach, 'via': 'quipu', 'source': 'urn:camayoc:interfaces:demo.toml'}]
                outcome = external_cli.call({'name': 'demo'}, command, {}, config, ('demo-reaction', 'event-1'))
                self.assertEqual(0, outcome.code, outcome.lines)
                with self.assertRaises(ValueError):
                    recipes.validate(dict(command, reach='read' if reach == 'write' else 'write'), 'sparql', body)
            client.return_value.ask.assert_called_once_with('list_events', {})
            record.assert_called_once_with('event', {}, derived_from=command['recipe']['iri'])
            receipts = Graph().parse(config.with_suffix('.receipts.nt'), format='nt')
            self.assertEqual(2, len(list(receipts.subjects(RDF.type, Q.Receipt))))
            self.assertEqual(2, len(list(receipts.objects(None, Q.recipeSha256))))
            self.assertEqual(['event-1'] * 2, [str(o) for o in receipts.objects(None, Q.eventId)])

    def test_install_submits_command_and_recipe_together(self):
        with patch('sys.argv', ['interface_tools', '--install', 'brief', '--actor', 'tester']), \
                patch.object(quipu.Client, 'knot', return_value={'conforms': True}) as knot:
            self.assertEqual(0, interface_tools.main())
        turtle, graph, actor, source = knot.call_args.args
        self.assertEqual(('urn:camayoc:interfaces:brief', 'tester', 'interfaces/brief.toml'),
                         (graph, actor, source))
        bundle = Graph().parse(data=turtle, format='nt')
        plan = next(bundle.subjects(RDF.type, Q.Recipe))
        command = bundle.value(plan, Q.implementsCommand)
        self.assertEqual(bundle.value(command, Q.reach), bundle.value(plan, Q.reach))
        self.assertEqual(['rikuy-pin', '{tag}'], json.loads(bundle.value(plan, Q.recipeBody)))
        bundle.remove((plan, Q.governedAt, None))
        shapes = Graph().parse(interface_tools.ROOT / 'camayoc_cli/data/recipes.shapes.ttl')
        self.assertFalse(validate(bundle, shacl_graph=shapes)[0])
