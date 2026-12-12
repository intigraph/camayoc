"""Dependency-free interface refusal and memory availability on Python 3.10."""
import io
import unittest
from unittest.mock import patch

from camayoc_cli import cli, interfaces, mcp
from camayoc_cli import local_graph as adapter
import tempfile
from pathlib import Path
import interface_fixture


class InterfaceRuntime(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = patch.object(interfaces, 'DATA', interface_fixture.generate(Path(tmp.name)) / 'camayoc_cli/data')
        data.start()
        self.addCleanup(data.stop)

    def test_python310_refuses_interface_without_breaking_memory_cli(self):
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
