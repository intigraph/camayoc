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

    def test_signed_macos_preserves_framework_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            versions = root / 'dist' / 'Python.framework' / 'Versions'
            (versions / '3.11').mkdir(parents=True)
            (versions / 'Current').symlink_to('3.11', target_is_directory=True)
            (root / 'dist/cy').touch()
            (root / 'quipu-server').touch()
            (root / 'LICENSE').touch()
            with patch.object(sys, 'argv', ['build', '--cy-dir', str(root / 'dist'), '--quipu-server',
                    str(root / 'quipu-server'), '--platform', 'darwin', '--signed-macos', '--arch',
                    'arm64', '--output', str(root / 'out')]), patch.object(build.subprocess, 'run') as run:
                build.main()
            pack = run.call_args.args[0]
            self.assertEqual(pack[:4], ['ditto', '-c', '-k', '--norsrc'])
            link = Path(pack[-2]) / 'server/Python.framework/Versions/Current'
            self.assertEqual(link.readlink(), Path('3.11'))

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

    def test_finished_build_survives_a_console_that_cannot_show_its_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('cy', 'quipu-server', 'LICENSE'):
                (root / name).touch()
            (root / 'dist').mkdir()
            (root / 'cy').rename(root / 'dist/cy')
            console = root / 'console.txt'
            with open(console, 'w', encoding='cp1252') as stdout, \
                    patch.object(sys, 'stdout', stdout), \
                    patch.object(sys, 'argv', ['build', '--cy-dir', str(root / 'dist'), '--quipu-server',
                        str(root / 'quipu-server'), '--platform', 'darwin', '--arch', 'x64',
                        '--output', str(root / 'Zoë 記憶')]), patch.object(build.subprocess, 'run'):
                build.main()
            shown = console.read_text(encoding='cp1252')
            self.assertIn('Zoë \\u8a18\\u61b6', shown)
            self.assertTrue(shown.endswith('-macos-x64.mcpb\n'), shown)
