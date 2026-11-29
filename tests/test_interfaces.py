"""Executable declaration questions, local-store isolation and surface drift."""
import copy
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import interface_tools
from camayoc_cli import interfaces, mcp, cli
from camayoc_cli import local_graph as adapter
from rdflib import Graph


class InterfaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {'HOME': str(self.home)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.repo = self.home / 'repo'
        self.repo.mkdir()
        self.data = self.repo / 'export.nt'
        self.reset()
        folder = self.home / '.config/camayoc/interfaces'
        folder.mkdir(parents=True)
        self.config = folder / 'job.toml'
        self.config.write_text(f'repo = {json.dumps(str(self.repo))}\ndata = "export.nt"\ndb = "store.db"\n')
        self.batch = self.repo / 'batch.jsonl'
        self.batch.write_text('{"id":"batch", "label":"Synthetic Batch"}\n')
        self.duplicate_batch = self.repo / 'duplicate.jsonl'
        self.duplicate_batch.write_text('{"id":"fixture", "label":"Duplicate"}\n')

    def reset(self):
        shutil.copyfile(ROOT / 'tests/fixtures/interfaces/job.nt', self.data)

    def test_generated_surfaces_and_profile(self):
        for path, expected in interface_tools.generate().items():
            self.assertEqual(expected, path.read_text(), str(path))
        base = json.loads((ROOT / 'camayoc_cli/data/mcp-tools.json').read_text())['tools']
        self.assertEqual(base, mcp.tools()[:len(base)])
        for command in interfaces.definitions()['job']['commands']:
            with self.assertRaises(SystemExit) as exit_info:
                cli.build_parser().parse_args(['job', command['name'].split('.')[1], '--help'])
            self.assertEqual(0, exit_info.exception.code)

    def test_missing_question_refused_by_shape(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(ROOT / 'vendor', root / 'vendor')
            shutil.copytree(ROOT / 'interfaces', root / 'interfaces')
            import tomllib
            text = (root / 'interfaces/job.toml').read_text()
            # Remove all question tables from the first command only.
            before, rest = text.split('[[commands]]', 1)
            first, tail = rest.split('[[commands]]', 1)
            first = first.split('[[commands.questions]]')[0]
            (root / 'interfaces/job.toml').write_text(before+'[[commands]]'+first+'[[commands]]'+tail)
            with self.assertRaisesRegex(ValueError, 'competencyQuestion') as got:
                interface_tools.generate(root)
            print('negative fixture: REFUSED: no competencyQuestion')

    def test_parameter_help_reaches_cli_and_mcp(self):
        tools = {t['name']: t for t in mcp.tools()}
        for command in interfaces.definitions()['job']['commands']:
            name = command['name'].replace('.', '_').replace('-', '_')
            with patch('sys.stdout', new_callable=io.StringIO) as out:
                with self.assertRaises(SystemExit):
                    cli.build_parser().parse_args(['job', command['name'].split('.')[1], '--help'])
            for key, spec in command.get('parameters', {}).items():
                self.assertEqual(spec['help'], tools[name]['inputSchema']['properties'][key]['description'])
                self.assertIn(spec['help'], ' '.join(out.getvalue().split()))

    def test_remote_config_refused_before_process(self):
        for text in ('repo = "https://example.invalid/store"', 'repo = "/tmp"\n[nested]\nendpoint = "HTTPS://example.invalid"'):
            self.config.write_text(text)
            with patch.object(adapter, 'run') as run:
                out = interfaces.call('job.list', {'kind':'recruiter'})
                self.assertNotEqual(0, out.code)
                self.assertIn('HTTP(S)', ' '.join(out.lines))
                run.assert_not_called()

    @unittest.skipUnless(shutil.which(adapter.QP), 'local quipu CLI unavailable; required in namespace-reports CI')
    def test_competency_questions(self):
        if not shutil.which(adapter.QP):
            self.fail('local quipu CLI required to execute interface questions')
        for command in interfaces.definitions()['job']['commands']:
            for question in command['questions']:
                with self.subTest(command=command['name'], question=question['question']):
                    if question['kind'] == 'discovery':
                        if not os.environ.get('TYPESAFE_API_KEY'):
                            print('NOT RUN discovery: '+question['question']+' (TYPESAFE_API_KEY unavailable)')
                        else:
                            import competency, jev
                            suite = [competency.Question(c['name'], n, c['summary'], 'interfaces', 'interfaces/job.toml', 1)
                                     for n, c in enumerate(interfaces.definitions()['job']['commands'], 1)]
                            verdict = competency.map_question(question['question'], suite, competency.JevScorer(jev.JevClient()))
                            print('RUN discovery: '+question['question']+' '+json.dumps(verdict))
                            self.assertEqual(question['routes'], verdict['competency_id'])
                            self.assertGreaterEqual(verdict['confidence'], 0.75)
                        continue
                    self.reset()
                    if question.get('fixture'):
                        shutil.copyfile(ROOT / 'tests/fixtures/interfaces' / question['fixture'], self.data)
                    if question.get('missing_db'):
                        (self.repo / 'store.db').unlink(missing_ok=True)
                    if not question.get('missing_db') and not question.get('fixture'):
                        rebuilt = interfaces.call('job.rebuild', {})
                        self.assertEqual(0, rebuilt.code, rebuilt.lines)
                    arguments = json.loads(question['arguments'].replace('$BATCH', str(self.batch)).replace('$DUPLICATE_BATCH', str(self.duplicate_batch)))
                    before = self.data.read_bytes()
                    out = interfaces.call(command['name'], arguments)
                    output = '\n'.join(out.lines)
                    for expected in question.get('contains', []):
                        self.assertIn(expected, output)
                    for excluded in question.get('excludes', []):
                        self.assertNotIn(excluded, output)
                    if question['kind'] == 'refusal':
                        self.assertNotEqual(0, out.code, out.lines)
                        self.assertEqual(before, self.data.read_bytes())
                    else:
                        self.assertEqual(0, out.code, out.lines)
                        self.assertTrue(bool(Graph().parse(self.data, format='nt').query(question['ask'])))

    @unittest.skipUnless(shutil.which(adapter.QP), 'local quipu CLI unavailable; required in namespace-reports CI')
    def test_cli_write_parameter_order(self):
        with patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(0, cli.main(['job', 'add', 'recruiter', '--id', 'cli', '--label', 'Synthetic CLI']))
            self.assertEqual(0, cli.main(['job', 'set', 'recruiter-cli', 'label', 'Updated']))
        graph = Graph().parse(self.data, format='nt')
        self.assertTrue(bool(graph.query('ASK { <urn:local:job#recruiter-cli> <http://www.w3.org/2000/01/rdf-schema#label> "Updated" }')))

    def test_cli_mcp_parity(self):
        with patch('sys.stdout', new_callable=io.StringIO) as out:
            code = cli.main(['job','list','recruiter','--json'])
        self.assertEqual(0, code)
        result = mcp.call('job_list', {'kind':'recruiter', 'json':True})
        self.assertEqual(out.getvalue().strip(), '\n'.join(result.lines))
        self.assertEqual(0, result.code)

    def test_failed_rebuild_preserves_record(self):
        before = self.data.read_bytes()
        with patch.object(adapter, 'QP', '/missing/quipu'):
            out = interfaces.call('job.add', {'kind':'recruiter','fields':['--label','Synthetic New']})
        self.assertNotEqual(0, out.code)
        self.assertEqual(before, self.data.read_bytes())

if __name__ == '__main__':
    unittest.main()
