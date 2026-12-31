"""Platform manifests select the native binaries and artifact names."""
import contextlib
import io
import json
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from camayoc_cli import desktop, mcp
from scripts import build_desktop_bundle as build


def pack_offline(command, check):
    """Stand in for the MCPB packer: archive the stage without npx or network."""
    if 'pack' in command:
        stage, artifact = map(Path, command[-2:])
        with zipfile.ZipFile(artifact, 'w') as archive:
            for path in sorted(stage.rglob('*')):
                archive.write(path, path.relative_to(stage))


class BundleManifest(unittest.TestCase):
    def install(self, root, platform, executable, server,
                digest=hashlib.sha256(b'store').hexdigest()):
        """Build, pack and extract a fixture bundle with every path under root."""
        cy = root / 'cy'
        cy.mkdir(parents=True)
        (cy / executable).write_bytes(b'native')
        native = root / 'native'
        native.mkdir()
        (native / server).write_bytes(b'store')
        (native / 'LICENSE').write_text('license')
        with patch.object(sys, 'argv', ['build', '--cy-dir', str(cy), '--quipu-server',
                str(native / server), '--arch', 'x64', '--platform', platform,
                '--output', str(root / 'output'), '--quipu-version', 'test-release',
                '--quipu-sha256', digest]), \
                patch.object(build.subprocess, 'run', side_effect=pack_offline), \
                contextlib.redirect_stdout(io.StringIO()):
            # The printed artifact path may not fit a legacy console encoding.
            build.main()
        artifact, = (root / 'output').glob('*.mcpb')
        installed = root / 'installed'
        with zipfile.ZipFile(artifact) as archive:
            archive.extractall(installed)
        return artifact.name, installed

    def test_metadata_survives_installation_under_unicode_path(self):
        for platform, executable, server in (
                ('darwin', 'cy', 'quipu-server'),
                ('win32', 'cy.exe', 'quipu-server.exe')):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as tmp:
                control_name, control = self.install(
                    Path(tmp) / 'ascii', platform, executable, server)
                name, installed = self.install(
                    Path(tmp) / 'Café 記憶 🪢', platform, executable, server)

                manifest = json.loads((installed / 'manifest.json').read_bytes())
                entry = installed / manifest['server']['entry_point']
                command = Path(manifest['server']['mcp_config']['command'].replace(
                    '${__dirname}', str(installed)))
                self.assertEqual(command, entry)
                self.assertTrue(entry.resolve().is_relative_to(installed.resolve()))
                self.assertEqual(entry.read_bytes(), b'native')
                source = json.loads((installed / 'quipu-source.json').read_bytes())
                self.assertEqual(
                    hashlib.sha256((installed / source['executable']).read_bytes()).hexdigest(),
                    source['sha256'])

                self.assertEqual(name, control_name)
                for metadata in ('manifest.json', 'quipu-source.json'):
                    self.assertEqual((installed / metadata).read_bytes(),
                                     (control / metadata).read_bytes(), metadata)
                self.assertEqual(*(sorted(path.relative_to(base).as_posix()
                                          for path in base.rglob('*'))
                                   for base in (installed, control)))

    def test_packaged_memory_tools_and_native_layouts(self):
        version = json.loads((build.ROOT / '.claude-plugin/plugin.json').read_bytes())['version']
        response = desktop.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        expected = [{'name': tool['name'], 'description': tool['description']}
                    for tool in response['result']['tools']]
        # Discovery and packaging share a catalog. Dispatch independently defines
        # which memory tools should appear exactly once.
        self.assertCountEqual([tool['name'] for tool in expected], mcp._routes().keys())

        for platform, executable, server, label in (
                ('darwin', 'cy', 'quipu-server', 'macos'),
                ('win32', 'cy.exe', 'quipu-server.exe', 'windows')):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as tmp:
                artifact, installed = self.install(Path(tmp), platform, executable, server)
                manifest = json.loads((installed / 'manifest.json').read_bytes())
                self.assertCountEqual(manifest['tools'], expected)
                self.assertEqual(manifest['version'], version)
                self.assertEqual(artifact, f'camayoc-{version}-{label}-x64.mcpb')
                self.assertEqual(manifest['compatibility']['platforms'], [platform])
                self.assertEqual(manifest['server']['entry_point'], 'server/' + executable)
                config = manifest['server']['mcp_config']
                self.assertEqual(config['command'], '${__dirname}/server/' + executable)
                self.assertEqual(config['args'], ['desktop-mcp'])
                self.assertEqual((installed / 'server' / server).read_bytes(), b'store')
                source = json.loads((installed / 'quipu-source.json').read_bytes())
                self.assertEqual(source['version'], 'test-release')
                self.assertEqual(source['sha256'], hashlib.sha256(b'store').hexdigest())

    def test_windows_uppercase_checksum_is_recorded_as_the_packaged_digest(self):
        supplied = hashlib.sha256(b'store').hexdigest().upper()
        self.assertNotEqual(supplied, supplied.lower())
        with tempfile.TemporaryDirectory() as tmp:
            _, installed = self.install(
                Path(tmp), 'win32', 'cy.exe', 'quipu-server.exe', digest=supplied)
            source = json.loads((installed / 'quipu-source.json').read_bytes())
            packaged = (installed / 'server/quipu-server.exe').read_bytes()
            self.assertEqual(packaged, b'store')
            self.assertEqual(source, {
                'version': 'test-release',
                'executable': 'server/quipu-server.exe',
                'sha256': hashlib.sha256(packaged).hexdigest(),
            })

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

    def test_refused_store_change_keeps_the_existing_windows_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            name, _ = self.install(root, 'win32', 'cy.exe', 'quipu-server.exe')
            output = root / 'output'

            def contents():
                return {path.relative_to(output).as_posix():
                        path.read_bytes() if path.is_file() else None
                        for path in output.rglob('*')}

            before = contents()
            self.assertTrue(before[name])
            server = root / 'native/quipu-server.exe'
            server.write_bytes(b'changed store')
            stderr = io.StringIO()
            with patch.object(sys, 'argv', ['build', '--cy-dir', str(root / 'cy'),
                    '--quipu-server', str(server), '--arch', 'x64', '--platform', 'win32',
                    '--output', str(output), '--quipu-version', 'test-release',
                    '--quipu-sha256', hashlib.sha256(b'store').hexdigest()]), \
                    patch.object(build.subprocess, 'run') as run, \
                    contextlib.redirect_stderr(stderr):
                with self.assertRaises(SystemExit) as error:
                    build.main()
            self.assertEqual(error.exception.code, 2)
            self.assertIn('store executable SHA256 mismatch', stderr.getvalue())
            run.assert_not_called()
            # The staged tree is compared too: a refusal must not half-replace it.
            self.assertEqual(contents(), before)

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
