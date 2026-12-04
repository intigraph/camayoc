"""Exercise manifest launch beneath a symlinked temporary directory (macOS)."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts import smoke_desktop_bundle


class SmokeTemporaryHome(unittest.TestCase):
    def test_launch_home_has_physical_parents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            physical = root / 'physical'
            physical.mkdir()
            alias = root / 'alias'
            alias.symlink_to(physical, target_is_directory=True)
            artifact = root / 'bundle.mcpb'
            with zipfile.ZipFile(artifact, 'w') as archive:
                archive.writestr('manifest.json', json.dumps({
                    'server': {'mcp_config': {'command': '${__dirname}/server/cy'}}}))

            class LaunchVerified(Exception):
                pass

            def verify_launch(command, **kwargs):
                home = Path(kwargs['env']['HOME'])
                self.assertTrue(home.is_dir())
                self.assertFalse(any(p.is_symlink() for p in (home, *home.parents)))
                self.assertEqual(kwargs['cwd'], physical)
                self.assertEqual(command, [str(physical / 'extension with spaces/server/cy')])
                raise LaunchVerified

            with patch.object(smoke_desktop_bundle.tempfile, 'TemporaryDirectory') as directory, \
                    patch.object(smoke_desktop_bundle.subprocess, 'Popen', side_effect=verify_launch):
                directory.return_value.__enter__.return_value = str(alias)
                with self.assertRaises(LaunchVerified):
                    smoke_desktop_bundle.smoke(artifact)
