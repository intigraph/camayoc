"""Exercise the desktop manifest with an isolated temporary home."""
import os
import shutil
import sys
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts import build_desktop_bundle, smoke_desktop_bundle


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
                self.assertEqual(home, physical / smoke_desktop_bundle.PROFILE_FOLDER)
                for folder in (home.name, smoke_desktop_bundle.BUNDLE_FOLDER):
                    self.assertIn(' ', folder)
                    self.assertFalse(folder.isascii())
                self.assertFalse(any(p.is_symlink() for p in (home, *home.parents)))
                self.assertEqual(kwargs['cwd'], physical)
                self.assertEqual(command, [str(physical / smoke_desktop_bundle.BUNDLE_FOLDER / 'server/cy')])
                raise LaunchVerified

            with patch.object(smoke_desktop_bundle.tempfile, 'TemporaryDirectory') as directory, \
                    patch.object(smoke_desktop_bundle.subprocess, 'Popen', side_effect=verify_launch):
                directory.return_value.__enter__.return_value = str(alias)
                with self.assertRaises(LaunchVerified):
                    smoke_desktop_bundle.smoke(artifact)

    @unittest.skipUnless(os.name == 'posix', 'synthetic bundle uses POSIX executables')
    def test_manifest_restart_recalls_without_rewriting(self):
        with tempfile.TemporaryDirectory(prefix='desktop test ') as tmp:
            root = Path(tmp).resolve()
            dist = root / 'dist'
            dist.mkdir()
            tests = Path(__file__).resolve().parent
            shutil.copytree(tests.parent / 'camayoc_cli', dist / 'camayoc_cli',
                            ignore=shutil.ignore_patterns('__pycache__'))
            launcher = dist / 'cy'
            fixture = (tests / 'fixtures/desktop_launcher.py').read_text(encoding='utf-8')
            launcher.write_text(f'#!{sys.executable}\n' + fixture, encoding='utf-8')
            launcher.chmod(0o755)
            server = root / 'quipu-server'
            server.write_text('#!/bin/sh\nexec sleep 120\n')
            (root / 'LICENSE').touch()

            # Use the distribution manifest and layout, replacing external packaging only.
            args = ['build', '--cy-dir', str(dist), '--quipu-server', str(server),
                    '--platform', 'darwin', '--arch', 'x64', '--output', str(root)]
            with patch.object(sys, 'argv', args), patch.object(build_desktop_bundle.subprocess, 'run'):
                build_desktop_bundle.main()
            artifact = shutil.make_archive(str(root / 'bundle'), 'zip', root / 'desktop-darwin-x64')

            with patch.dict(os.environ, QUIPU_SERVER='https://example.invalid'), \
                    patch.object(tempfile, 'TemporaryDirectory') as directory:
                directory.return_value.__enter__.return_value = str(root)
                smoke_desktop_bundle.smoke(artifact)

            state = root / smoke_desktop_bundle.PROFILE_FOLDER / 'Library/Application Support/Camayoc'
            self.assertEqual(state.stat().st_mode & 0o777, 0o700)
            self.assertEqual((root / 'events').read_text().splitlines(),
                             ['first launch', 'record', 'recall', 'restart', 'recall'])
