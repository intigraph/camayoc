"""Dependency-free interface refusal and memory availability on Python 3.10."""
import io
import unittest
from unittest.mock import patch

from camayoc_cli import cli, interfaces, mcp
from camayoc_cli import local_graph as adapter


# Keep the 3.10 refusal path independent of the TOML-based fixture generator.
SAMPLE_LIST = {
    'name': 'sample.list',
    'runsVia': 'local-graph',
    'summary': 'List records.',
    'parameters': {'kind': {'positional': True, 'help': 'Record kind'}},
}


class InterfaceRuntime(unittest.TestCase):
    @patch.object(interfaces, 'definitions', return_value={'sample': {'commands': [SAMPLE_LIST]}})
    def test_python310_refuses_interface_without_breaking_memory_cli(self, _definitions):
        with patch.object(interfaces, 'tomllib', None), patch.object(adapter, 'run') as run, patch.object(interfaces, 'enabled', return_value={'sample'}):
            with patch('sys.stderr', new_callable=io.StringIO) as out:
                code = cli.main(['sample', 'list', 'contact'])
            self.assertEqual(2, code)
            self.assertIn('interface commands need Python 3.11+ for the host-local TOML config', out.getvalue())
            result = mcp.call('sample_list', {'kind': 'contact'})
            self.assertEqual(2, result.code)
            self.assertIn('Python 3.11+', '\n'.join(result.lines))
            self.assertIsNotNone(cli.build_parser().parse_args(['prime', '--static']))
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
