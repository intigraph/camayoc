"""Host-local interface declarations: opt-in by config, never a default path.

The synthetic `sample` fixture is generated into a temporary extension
directory outside the package, the way a private repository would generate
its own domains, and loaded only when config names that directory.
"""
import contextlib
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
import interface_discovery as discovery  # noqa: E402
import interface_fixture  # noqa: E402
import interface_tools  # noqa: E402
import jev  # noqa: E402
from camayoc_cli import cli, interfaces, mcp  # noqa: E402
from camayoc_cli import local_graph as adapter  # noqa: E402


def generate_extension(folder: Path, name: str = 'sample') -> Path:
    """Generate the synthetic fixture, as domain `name`, into an out-of-package directory."""
    (folder / 'interfaces').mkdir(parents=True)
    toml = (interface_fixture.FIXTURES / 'sample.toml').read_text().replace('sample', name)
    (folder / 'interfaces' / f'{name}.toml').write_text(toml)
    for path, data in interface_tools.generate(folder, data=folder / 'declarations').items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    return folder / 'declarations'


class HostLocalDeclarations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.generated = tempfile.TemporaryDirectory()
        cls.declarations = generate_extension(Path(cls.generated.name) / 'extension')
        cls.second = generate_extension(Path(cls.generated.name) / 'second', 'second')

    @classmethod
    def tearDownClass(cls):
        cls.generated.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = {k: v for k, v in os.environ.items() if k not in (interfaces.ENV_DECLARATIONS, 'CAMAYOC_GRANT')}
        env['HOME'] = str(self.home)
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.config_dir = self.home / '.config/camayoc'
        (self.config_dir / 'interfaces').mkdir(parents=True)
        self.repo = self.home / 'repo'
        self.repo.mkdir()
        shutil.copyfile(ROOT / 'tests/fixtures/interfaces/sample.nt', self.repo / 'export.nt')
        self.store = self.config_dir / 'interfaces/sample.toml'
        self.store.write_text(f'repo = {json.dumps(str(self.repo))}\ndata = "export.nt"\ndb = "store.db"\n')

    def configure(self, path):
        value = [str(p) for p in path] if isinstance(path, list) else str(path)
        (self.config_dir / 'interfaces.toml').write_text(f'declarations = {json.dumps(value)}\n')

    def test_no_default_path(self):
        self.assertEqual([], interfaces.declarations_dirs())
        self.assertNotIn('sample', interfaces.definitions())
        self.assertNotIn('sample_list', {t['name'] for t in mcp.tools()})
        self.assertNotEqual(0, mcp.call('sample_list', {}).code)

    def test_caller_context_refused_where_no_receipt_is_written(self):
        self.configure(self.declarations)
        with patch.object(adapter, 'cmd_list') as run:
            for caller in (('reaction', 'event'), ('reaction', None)):
                result = interfaces.call('sample.list', {'kind': 'contact'}, caller)
                self.assertEqual(2, result.code)
                self.assertIn('caller context', result.lines[0])
            run.assert_not_called()
            interfaces.call('sample.list', {'kind': 'contact'})
            run.assert_called_once()

    def test_config_loads_a_local_declaration(self):
        self.configure(self.declarations)
        self.assertEqual([self.declarations], interfaces.declarations_dirs())
        domains = interfaces.definitions()
        self.assertIn('sample', domains)
        self.assertIn('brief', domains)
        self.assertEqual(self.declarations / 'sample.shapes.ttl', Path(interfaces.resolve('sample').shapes))
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as done:
            cli.build_parser().parse_args(['sample', 'list', '--help'])
        self.assertEqual(0, done.exception.code)
        self.assertIn('sample_list', {t['name'] for t in mcp.tools()})
        self.store.unlink()
        self.assertNotIn('sample_list', {t['name'] for t in mcp.tools()})

    def assert_both_loaded(self):
        (self.config_dir / 'interfaces/second.toml').write_text(self.store.read_text())
        domains = interfaces.definitions()
        self.assertLessEqual({'sample', 'second', 'brief'}, set(domains))
        self.assertEqual(self.second / 'second.shapes.ttl', Path(interfaces.resolve('second').shapes))
        self.assertEqual(self.declarations / 'sample.shapes.ttl', Path(interfaces.resolve('sample').shapes))
        for name in ('sample', 'second'):
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as done:
                cli.build_parser().parse_args([name, 'list', '--help'])
            self.assertEqual(0, done.exception.code)
        self.assertLessEqual({'sample_list', 'second_list'}, {t['name'] for t in mcp.tools()})

    def test_config_list_loads_every_folder(self):
        self.configure([self.declarations, self.second])
        self.assertEqual([self.declarations, self.second], interfaces.declarations_dirs())
        self.assert_both_loaded()

    def test_environment_list_loads_every_folder(self):
        joined = os.pathsep.join([str(self.declarations), str(self.second)])
        with patch.dict(os.environ, {interfaces.ENV_DECLARATIONS: joined}):
            self.assertEqual([self.declarations, self.second], interfaces.declarations_dirs())
            self.assert_both_loaded()

    def test_valid_startup_with_two_folders(self):
        (self.config_dir / 'interfaces/second.toml').write_text(self.store.read_text())
        joined = os.pathsep.join([str(self.declarations), str(self.second)])
        help_run = self.run_entry(joined, '--help')
        self.assertEqual(0, help_run.returncode, help_run.stderr)
        self.assertIn('sample', help_run.stdout)
        self.assertIn('second', help_run.stdout)
        server = self.run_entry(joined, 'mcp')
        self.assertEqual(0, server.returncode, server.stderr)
        tools = {t['name'] for t in json.loads(server.stdout)['result']['tools']}
        self.assertLessEqual({'sample_list', 'second_list'}, tools)

    def test_duplicate_domain_across_folders_refused_naming_both(self):
        copy = self.home / 'copy'
        shutil.copytree(self.declarations, copy)
        self.configure([self.declarations, self.second, copy])
        with self.assertRaises(interfaces.DeclarationError) as refused:
            interfaces.definitions()
        message = str(refused.exception)
        self.assertIn("'sample'", message)
        self.assertIn(str(self.declarations), message)
        self.assertIn(str(copy), message)
        run = self.run_entry(os.pathsep.join([str(self.declarations), str(copy)]), 'mcp')
        self.assertEqual(1, run.returncode, run.stderr)
        self.assertEqual('', run.stdout)
        self.assertIn(str(self.declarations), run.stderr)
        self.assertIn(str(copy), run.stderr)

    def test_same_folder_twice_refused(self):
        self.configure([self.declarations, self.declarations])
        with self.assertRaisesRegex(ValueError, 'listed twice'):
            interfaces.definitions()

    def test_environment_overrides_config(self):
        self.configure(self.home / 'missing')
        with patch.dict(os.environ, {interfaces.ENV_DECLARATIONS: str(self.declarations)}):
            self.assertIn('sample', interfaces.definitions())

    def test_cli_and_mcp_refuse_alike(self):
        self.configure(self.declarations)
        self.store.write_text('repo = "https://example.invalid/store"\n')
        with patch.object(adapter, 'run') as run:
            with contextlib.redirect_stderr(io.StringIO()) as err:
                code = cli.main(['sample', 'list', 'contact', '--json'])
            result = mcp.call('sample_list', {'kind': 'contact', 'json': True})
            run.assert_not_called()
        self.assertEqual(2, code)
        self.assertEqual((code, err.getvalue().strip()), (result.code, '\n'.join(result.lines)))
        self.assertIn('HTTP(S)', err.getvalue())

    @unittest.skipUnless(shutil.which(adapter.QP), 'local quipu CLI unavailable')
    def test_cli_mcp_parity(self):
        self.configure(self.declarations)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, cli.main(['sample', 'list', 'contact', '--json']))
        result = mcp.call('sample_list', {'kind': 'contact', 'json': True})
        self.assertEqual(0, result.code, result.lines)
        self.assertEqual(out.getvalue().strip(), '\n'.join(result.lines))

    def run_entry(self, folder, arg):
        env = {'HOME': str(self.home), interfaces.ENV_DECLARATIONS: str(folder),
               'QUIPU_SERVER': 'https://example.invalid'}
        return subprocess.run([sys.executable, '-m', 'camayoc_cli', arg], cwd=ROOT,
                              env=env, input='{"id":1,"method":"tools/list"}\n',
                              capture_output=True, text=True, timeout=15)

    def test_startup_refusals(self):
        folder = self.home / 'declarations'
        folder.mkdir()
        for name, reason in [('brief', 'duplicates'), ('mcp', 'built-in command'),
                             ('record', 'duplicates'), ('recall', 'duplicates'),
                             ('relative', 'must be absolute')]:
            (folder / 'interfaces.json').write_text(json.dumps(
                {name: {'name': name, 'commands': [{'name': name + '.decision'}]}}))
            (folder / 'interface-mcp-tools.json').write_text(json.dumps(
                {'tools': [{'name': name + '_decision'}]}))
            path = 'relative/dir\n\x1b[31m' if name == 'relative' else folder
            for arg in ('--help', 'mcp'):
                with self.subTest(name=name, arg=arg):
                    run = self.run_entry(path, arg)
                    self.assertEqual(1, run.returncode, run.stderr)
                    self.assertEqual('', run.stdout)
                    self.assertNotIn('Traceback', run.stderr)
                    self.assertNotIn('\x1b', run.stderr)
                    self.assertEqual(1, len(run.stderr.splitlines()), run.stderr)
                    self.assertIn(name, run.stderr)
                    self.assertIn(reason, run.stderr)

    def test_valid_startup(self):
        help_run = self.run_entry(self.declarations, '--help')
        self.assertEqual(0, help_run.returncode, help_run.stderr)
        self.assertIn('sample', help_run.stdout)
        server = self.run_entry(self.declarations, 'mcp')
        self.assertEqual(0, server.returncode, server.stderr)
        tools = json.loads(server.stdout)['result']['tools']
        self.assertIn('sample_list', {t['name'] for t in tools})

    def test_mcp_declaration_error_during_tools_list(self):
        output, errors = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {'QUIPU_SERVER': 'https://example.invalid',
                                     interfaces.ENV_DECLARATIONS: 'relative/dir'}, clear=True), \
                contextlib.redirect_stderr(errors):
            code = mcp.serve(io.StringIO('{"id":1,"method":"tools/list"}\n'), output)
        self.assertEqual(1, code)
        self.assertEqual('', output.getvalue())
        self.assertNotIn('Traceback', errors.getvalue())
        self.assertEqual(1, len(errors.getvalue().splitlines()))
        self.assertIn('must be absolute', errors.getvalue())

    def test_bad_configuration_refused(self):
        for value, message in (('relative/dir', 'absolute'), (str(self.home / 'missing'), 'not found')):
            with self.subTest(value=value):
                self.configure(value)
                with self.assertRaisesRegex(ValueError, message):
                    interfaces.definitions()
        for value in ('7', '[]', '[7]', '[""]', '{a = "/x"}'):
            with self.subTest(value=value):
                (self.config_dir / 'interfaces.toml').write_text(f'declarations = {value}\n')
                with self.assertRaisesRegex(ValueError, 'path string or a list of path strings'):
                    interfaces.definitions()
        self.configure([self.declarations, 'relative/dir'])
        with self.assertRaisesRegex(ValueError, 'absolute'):
            interfaces.definitions()

    def test_duplicate_or_reserved_domain_refused(self):
        self.configure(interfaces.DATA)
        with self.assertRaisesRegex(ValueError, 'duplicates'):
            interfaces.definitions()
        for name in interfaces.RESERVED:
            with self.subTest(name=name):
                folder = self.home / ('reserved-' + name)
                folder.mkdir()
                (folder / 'interfaces.json').write_text(json.dumps(
                    {name: {'name': name, 'commands': [{'name': name + '.decision'}]}}))
                (folder / 'interface-mcp-tools.json').write_text(json.dumps(
                    {'tools': [{'name': name + '_decision'}]}))
                self.configure(folder)
                with self.assertRaisesRegex(ValueError, 'duplicates'):
                    interfaces.definitions()

    def test_tools_must_match_declarations(self):
        folder = self.home / 'drifted'
        shutil.copytree(self.declarations, folder)
        tools = json.loads((folder / 'interface-mcp-tools.json').read_text())
        tools['tools'].pop()
        (folder / 'interface-mcp-tools.json').write_text(json.dumps(tools))
        self.configure(folder)
        with self.assertRaisesRegex(ValueError, 'do not match'):
            interfaces.definitions()

    def test_discovery_reads_a_local_declaration(self):
        with patch.object(jev, 'resolve_key', return_value=''), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            code = discovery.main(['--declarations', str(self.declarations),
                                   '--domain', 'sample', '--json', '--require-run'])
        results = json.loads(output.getvalue())
        self.assertTrue(results)
        self.assertEqual(2, code)
        self.assertTrue(all(r['state'] == 'not_run' for r in results))


class GeneratorExtension(unittest.TestCase):
    def test_extension_writes_outside_the_package(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'interfaces').mkdir()
            shutil.copy(interface_fixture.FIXTURES / 'sample.toml', root / 'interfaces')
            run = subprocess.run([sys.executable, str(ROOT / 'scripts/interface_tools.py'),
                                  '--extension', str(root)], capture_output=True, text=True)
            self.assertEqual(0, run.returncode, run.stderr)
            for name in ('interfaces.json', 'interface-mcp-tools.json', 'sample.shapes.ttl'):
                self.assertTrue((root / 'declarations' / name).is_file(), name)
            check = subprocess.run([sys.executable, str(ROOT / 'scripts/interface_tools.py'),
                                    '--extension', str(root), '--check'], capture_output=True, text=True)
            self.assertEqual(0, check.returncode, check.stderr)
            shutil.copy(ROOT / 'interfaces/brief.toml', root / 'interfaces')
            dup = subprocess.run([sys.executable, str(ROOT / 'scripts/interface_tools.py'),
                                  '--extension', str(root)], capture_output=True, text=True)
            self.assertEqual(1, dup.returncode)
            self.assertIn('duplicates', dup.stderr)


if __name__ == '__main__':
    unittest.main()
