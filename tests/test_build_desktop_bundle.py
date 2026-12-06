"""Platform manifests select the native binaries and artifact names."""
import json
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import build_desktop_bundle as build


class BundleManifest(unittest.TestCase):
    def test_native_layouts(self):
        for platform, executable, server, label in (
                ('darwin', 'cy', 'quipu-server', 'macos'),
                ('win32', 'cy.exe', 'quipu-server.exe', 'windows')):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cy = root / 'cy'
                cy.mkdir()
                (cy / executable).write_bytes(b'native')
                native = root / 'native'
                native.mkdir()
                (native / server).write_bytes(b'store')
                (native / 'LICENSE').write_text('license')
                output = root / 'output'
                with patch.object(sys, 'argv', ['build', '--cy-dir', str(cy), '--quipu-server',
                        str(native / server), '--arch', 'x64', '--platform', platform,
                        '--output', str(output), '--quipu-version', 'test-release',
                        '--quipu-sha256', hashlib.sha256(b'store').hexdigest()]), patch.object(build.subprocess, 'run') as run:
                    build.main()
                stage = output / f'desktop-{platform}-x64'
                manifest = json.loads((stage / 'manifest.json').read_text())
                self.assertEqual(manifest['compatibility']['platforms'], [platform])
                self.assertEqual(manifest['server']['entry_point'], 'server/' + executable)
                self.assertEqual(manifest['server']['mcp_config']['command'],
                                 '${__dirname}/server/' + executable)
                self.assertEqual((stage / 'server' / server).read_bytes(), b'store')
                source = json.loads((stage / 'quipu-source.json').read_text())
                self.assertEqual(source['version'], 'test-release')
                self.assertEqual(source['sha256'], hashlib.sha256(b'store').hexdigest())
                artifact = Path(run.call_args.args[0][-1])
                self.assertEqual(artifact.name, f'camayoc-{manifest["version"]}-{label}-x64.mcpb')

    def test_windows_requires_version_and_matching_checksum(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'cy.exe').touch()
            server = root / 'quipu-server.exe'
            server.write_bytes(b'store')
            base = ['build', '--cy-dir', tmp, '--quipu-server', str(server),
                    '--arch', 'x64', '--platform', 'win32', '--output', str(root / 'out')]
            for extra in ([], ['--quipu-version', 'test-release'],
                          ['--quipu-version', 'test-release', '--quipu-sha256', '0' * 64]):
                with self.subTest(extra=extra), patch.object(sys, 'argv', base + extra), \
                        patch.object(build.subprocess, 'run') as run:
                    with self.assertRaises(SystemExit) as error:
                        build.main()
                    self.assertEqual(error.exception.code, 2)
                    run.assert_not_called()
            self.assertFalse((root / 'out').exists())
