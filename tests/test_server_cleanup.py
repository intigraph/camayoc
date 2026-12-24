"""A test server that never becomes ready is stopped when its setUpClass fails."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_cy_cli  # noqa: E402
import test_memory_capture  # noqa: E402
import test_memory_redirect  # noqa: E402
import test_metrics_slice  # noqa: E402
import test_promote_plane  # noqa: E402

MODULES = (test_cy_cli, test_memory_capture, test_memory_redirect, test_metrics_slice, test_promote_plane)


def server_classes():
    for module in MODULES:
        for cls in vars(module).values():
            if (isinstance(cls, type) and issubclass(cls, unittest.TestCase)
                    and cls.__module__ == module.__name__ and 'setUpClass' in vars(cls)):
                yield module, cls


class ServerCleanup(unittest.TestCase):
    def test_failed_start_leaves_no_server(self):
        found = list(server_classes())
        self.assertEqual(len(found), 6, found)
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / 'never-ready'
            stub.write_text('#!/bin/sh\nexec sleep 60\n')
            stub.chmod(0o755)
            for module, cls in found:
                name = 'QUIPU_SERVER_BIN' if hasattr(module, 'QUIPU_SERVER_BIN') else 'QUIPU_SERVER'
                with self.subTest(cls=cls.__name__), patch.object(module, name, str(stub)), \
                        patch.object(module.time, 'sleep'):
                    try:
                        with self.assertRaisesRegex(RuntimeError, 'did not start'):
                            cls.setUpClass()
                        cls.doClassCleanups()
                        self.assertIsNotNone(cls.proc.poll(), 'server still running')
                    finally:
                        cls.proc.kill()
                        cls.proc.wait()
                        cls.temp.cleanup()


if __name__ == '__main__':
    unittest.main()
