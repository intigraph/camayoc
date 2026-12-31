"""Exercise Darwin archive selection up to the smoke launcher's first Popen."""
from contextlib import redirect_stdout
import errno
import io
import json
import os
from pathlib import Path
import queue
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zipfile

from scripts import smoke_desktop_bundle as launcher


LAUNCHER = 'server/desktop server'
SUCCESS = 'Manifest proof passed'
TOOLS = [{'name': 'record_decision'}, {'name': 'recall_decision'}]
VERSIONS = 'server/Python.framework/Versions'


class LaunchReached(Exception):
    pass


class DarwinSmoke(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.artifact = root / 'desktop bundle.mcpb'
        self.bundle = root / launcher.BUNDLE_FOLDER
        directory = self.start_patch(launcher.tempfile, 'TemporaryDirectory')
        directory.return_value.__enter__.return_value = str(root)
        self.start_patch(launcher.sys, 'platform', 'darwin')
        self.run = self.start_patch(launcher.subprocess, 'run')
        self.popen = self.start_patch(launcher.subprocess, 'Popen', side_effect=LaunchReached)
        self.ditto = ['ditto', '-x', '-k', str(self.artifact), str(self.bundle)]

    def start_patch(self, *args, **kwargs):
        patcher = patch.object(*args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def write_bundle(self, *, framework):
        config = {'command': '${__dirname}/server/desktop server',
                  'args': ['--config', '${__dirname}/server/settings file.json']}
        with zipfile.ZipFile(self.artifact, 'w') as archive:
            archive.writestr('manifest.json', json.dumps({
                'server': {'mcp_config': config}, 'tools': TOOLS}))
            server = zipfile.ZipInfo(LAUNCHER)
            server.external_attr = (stat.S_IFREG | 0o755) << 16
            archive.writestr(server, b'stub')
            archive.writestr('server/settings file.json', '{}')
            if framework:
                archive.writestr(f'{VERSIONS}/3.11/Python', b'framework')
                link = zipfile.ZipInfo(f'{VERSIONS}/Current')
                link.create_system = 3
                link.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(link, '3.11')

    def extract(self, command, *, check, omit=()):
        """Stand in for a ditto run that exits 0, with or without every file."""
        with zipfile.ZipFile(command[-2]) as archive:
            for entry in archive.infolist():
                if entry.filename in omit:
                    continue
                if stat.S_ISLNK(entry.external_attr >> 16):
                    link = Path(command[-1]) / entry.filename
                    link.symlink_to(archive.read(entry).decode(), target_is_directory=True)
                else:
                    archive.extract(entry, command[-1])

    def serve(self, command, *, env, **_):
        """Stand in for Popen: refuse a missing program, else answer as a working server."""
        if not Path(command[0]).is_file():
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), command[0])
        store = Path(env['HOME']) / 'Library/Application Support/Camayoc/store.db'
        replies = queue.Queue()

        def answer(line):
            request = json.loads(line)
            name = request['params'].get('name')
            result = {}
            if request['method'] == 'tools/list':
                result = {'tools': TOOLS}
            elif name == 'record_decision':
                store.parent.mkdir(parents=True)
                store.write_text(request['params']['arguments']['chose'])
            elif name == 'recall_decision':
                result = {'content': store.read_text()}
            elif name == 'job_run':
                result = {'isError': True}
            replies.put(json.dumps({'id': request['id'], 'result': result}).encode())

        process = MagicMock()
        process.stdin.write.side_effect = answer
        process.stdin.close.side_effect = lambda: replies.put(None)
        process.stdout.__iter__.return_value = iter(replies.get, None)
        process.stderr.read.return_value = b''
        process.poll.return_value = process.wait.return_value = 0
        return process

    def assert_manifest_launch(self):
        with self.assertRaises(LaunchReached):
            launcher.smoke(self.artifact)
        self.popen.assert_called_once()
        self.assertEqual(self.popen.call_args.args[0], [
            str(self.bundle / 'server/desktop server'), '--config',
            str(self.bundle / 'server/settings file.json')])

    def test_framework_uses_ditto_and_preserves_relative_link(self):
        self.write_bundle(framework=True)
        self.run.side_effect = self.extract
        self.assert_manifest_launch()
        self.run.assert_called_once_with(self.ditto, check=True)
        current = self.bundle / VERSIONS / 'Current'
        self.assertEqual(os.readlink(current), '3.11')
        self.assertEqual((current / 'Python').read_bytes(), b'framework')

    def test_ditto_failure_prevents_launch(self):
        self.write_bundle(framework=True)
        self.run.side_effect = subprocess.CalledProcessError(1, self.ditto)
        with self.assertRaises(subprocess.CalledProcessError):
            launcher.smoke(self.artifact)
        self.run.assert_called_once_with(self.ditto, check=True)
        self.popen.assert_not_called()

    def test_complete_extraction_reports_success(self):
        self.write_bundle(framework=True)
        self.run.side_effect = self.extract
        self.popen.side_effect = self.serve
        with redirect_stdout(io.StringIO()) as output:
            launcher.smoke(self.artifact)
        self.run.assert_called_once_with(self.ditto, check=True)
        self.assertEqual(self.popen.call_count, 2)
        self.assertIn(SUCCESS, output.getvalue())

    def test_extraction_without_launcher_cannot_report_success(self):
        # Same bundle and same stand-ins as the control above; only the launcher is lost.
        self.write_bundle(framework=True)
        self.run.side_effect = lambda *args, **kwargs: self.extract(*args, **kwargs, omit=(LAUNCHER,))
        self.popen.side_effect = self.serve
        with redirect_stdout(io.StringIO()) as output, self.assertRaises(FileNotFoundError) as refused:
            launcher.smoke(self.artifact)
        self.run.assert_called_once_with(self.ditto, check=True)
        self.assertTrue((self.bundle / 'manifest.json').is_file())
        self.assertEqual(refused.exception.filename, str(self.bundle / LAUNCHER))
        self.popen.assert_called_once()
        self.assertNotIn(SUCCESS, output.getvalue())

    def test_truncated_archive_fails_before_extraction(self):
        for framework in (True, False):
            self.write_bundle(framework=framework)
            whole = self.artifact.read_bytes()
            with zipfile.ZipFile(self.artifact) as archive:
                directory = archive.start_dir
            cuts = {'first entry': 40, 'before directory': directory,
                    'inside directory': directory + 10, 'last byte': len(whole) - 1}
            for name, size in cuts.items():
                with self.subTest(framework=framework, cut=name):
                    self.artifact.write_bytes(whole[:size])
                    with self.assertRaises(zipfile.BadZipFile):
                        launcher.smoke(self.artifact)
                    self.run.assert_not_called()
                    self.popen.assert_not_called()
                    # Neither a partial bundle nor a profile folder may remain.
                    self.assertEqual(list(self.artifact.parent.iterdir()), [self.artifact])

    def test_plain_zip_uses_python_extraction(self):
        self.write_bundle(framework=False)
        self.assert_manifest_launch()
        self.run.assert_not_called()
        server = self.bundle / 'server/desktop server'
        self.assertEqual(server.read_bytes(), b'stub')
        self.assertEqual(stat.S_IMODE(server.stat().st_mode), 0o755)
