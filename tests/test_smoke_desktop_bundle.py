"""Exercise the desktop manifest with an isolated temporary home."""
import os
import shutil
import subprocess
import sys
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts import build_desktop_bundle, smoke_desktop_bundle


def synthetic_bundle(root, name='bundle', at_launch='', *, events=None):
    """Pack the distribution manifest and layout, replacing external packaging only.

    `at_launch` is one statement that this bundle runs before it serves.
    """
    root = root / f'build {name}'
    dist = root / 'dist'
    dist.mkdir(parents=True)
    tests = Path(__file__).resolve().parent
    shutil.copytree(tests.parent / 'camayoc_cli', dist / 'camayoc_cli',
                    ignore=shutil.ignore_patterns('__pycache__'))
    launcher = dist / 'cy'
    fixture = (tests / 'fixtures/desktop_launcher.py').read_text(encoding='utf-8')
    ready = '    memory.recall = recall\n'
    if ready not in fixture:
        raise AssertionError('Missing launcher setup')
    if events is not None:
        fixture = fixture.replace("Path('events')", f"Path({str(events)!r})").replace(
            "print(event, file=stream)", "print(os.getpid(), event, file=stream)")
    fixture = fixture.replace(ready, f'{ready}    {at_launch}\n')
    launcher.write_text(f'#!{sys.executable}\n' + fixture, encoding='utf-8')
    launcher.chmod(0o755)
    server = root / 'quipu-server'
    server.write_text('#!/bin/sh\nexec sleep 120\n')
    (root / 'LICENSE').touch()
    args = ['build', '--cy-dir', str(dist), '--quipu-server', str(server),
            '--platform', 'darwin', '--arch', 'x64', '--output', str(root)]
    with patch.object(sys, 'argv', args), patch.object(build_desktop_bundle.subprocess, 'run'):
        build_desktop_bundle.main()
    return shutil.make_archive(str(root / 'bundle'), 'zip', root / 'desktop-darwin-x64')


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
            artifact = synthetic_bundle(root)
            with patch.dict(os.environ, QUIPU_SERVER='https://example.invalid'), \
                    patch.object(tempfile, 'TemporaryDirectory') as directory:
                directory.return_value.__enter__.return_value = str(root)
                smoke_desktop_bundle.smoke(artifact)

            state = root / smoke_desktop_bundle.PROFILE_FOLDER / 'Library/Application Support/Camayoc'
            self.assertEqual(state.stat().st_mode & 0o777, 0o700)
            self.assertEqual((root / 'events').read_text().splitlines(),
                             ['first launch', 'record', 'recall', 'restart', 'recall'])

    @unittest.skipUnless(os.name == 'posix', 'synthetic bundle uses POSIX executables')
    def test_smoke_requires_decision_after_restart(self):
        for lose_decision in (False, True):
            with tempfile.TemporaryDirectory(prefix='desktop test ') as tmp:
                root = Path(tmp).resolve()
                events = root / 'events'
                at_launch = "database.exists() and database.write_text('{}')" if lose_decision else ""
                artifact = synthetic_bundle(root, at_launch=at_launch, events=events)
                for flags in ([], ['-O']):
                    with self.subTest(flags=flags, lose_decision=lose_decision):
                        events.touch()
                        run = subprocess.run(
                            [sys.executable, *flags, smoke_desktop_bundle.__file__, artifact],
                            capture_output=True, text=True, timeout=120)
                        trace = [line.split(' ', 1) for line in events.read_text().splitlines()]
                        events.unlink()
                        self.assertEqual([event for _, event in trace],
                                         ['first launch', 'record', 'recall', 'restart', 'recall'],
                                         run.stderr)
                        pids = {int(pid) for pid, _ in trace}
                        self.assertEqual(len(pids), 2)
                        for pid in pids:
                            with self.assertRaises(ProcessLookupError):
                                os.kill(pid, 0)
                        if lose_decision:
                            self.assertNotEqual(run.returncode, 0)
                            self.assertIn('Missing decision in session 2', run.stderr)
                            self.assertNotIn('Manifest proof passed', run.stdout)
                        else:
                            self.assertEqual(run.returncode, 0, run.stderr)
                            self.assertIn('Manifest proof passed', run.stdout)


@unittest.skipUnless(os.name == 'posix', 'synthetic bundle uses POSIX executables')
class SmokeUpgrade(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='desktop upgrade ')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.previous = synthetic_bundle(self.root, 'old', "trace('old bundle')")

    def upgrade(self, artifact, folder, **options):
        profile = self.root / folder
        profile.mkdir()
        with patch.object(smoke_desktop_bundle.tempfile, 'TemporaryDirectory') as directory:
            directory.return_value.__enter__.return_value = str(profile)
            try:
                smoke_desktop_bundle.smoke_upgrade(artifact, self.previous, **options)
            finally:
                self.events = (profile / 'events').read_text().splitlines()

    def test_new_bundle_recalls_records_of_the_old_one(self):
        self.upgrade(synthetic_bundle(self.root, 'new', "trace('new bundle')"), 'kept')
        self.assertEqual(self.events, [
            'first launch', 'old bundle', 'record', 'record',
            'restart', 'new bundle', 'recall', 'recall', 'record',
            'restart', 'new bundle', 'recall', 'recall', 'recall'])

    def test_optimized_upgrade_rejects_empty_store(self):
        artifact = synthetic_bundle(self.root, 'empty', "database.write_text('{}')")
        run = subprocess.run(
            [sys.executable, '-O', smoke_desktop_bundle.__file__, artifact, '--previous', self.previous],
            capture_output=True, text=True, timeout=120)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('decision lost after upgrade', run.stderr)
        self.assertNotIn('Upgrade proof passed', run.stdout)

    def test_new_bundle_that_loses_memory_fails(self):
        for name, at_launch, failure in (
            ('empty store', "database.write_text('{}')", 'decision lost after upgrade'),
            ('no preference', "database.write_text(json.dumps({k: v for k, v in load().items() "
                              "if v['entity'] == 'decision'}))", 'preference lost after upgrade'),
            ('late loss', "'after-upgrade' in load() and database.write_text('{}')",
             'decision lost after restart'),
        ):
            with self.subTest(name):
                artifact = synthetic_bundle(self.root, name, at_launch)
                with self.assertRaisesRegex(AssertionError, failure):
                    self.upgrade(artifact, name)

    def test_memory_inside_the_bundle_folder_fails(self):
        """The old folder must really go away, as an extension update removes it."""
        inside = ("database.parent.mkdir(parents=True, exist_ok=True); database.touch(); "
                  "database = Path(__file__).with_name('inside.db')")
        self.previous = synthetic_bundle(self.root, 'inside old', inside)
        with self.assertRaisesRegex(AssertionError, 'decision lost after upgrade'):
            self.upgrade(synthetic_bundle(self.root, 'inside new', inside), 'inside')

    def test_old_store_folder_must_be_set_aside_and_kept(self):
        job = "job = database.parent / ('.owl-job-' + 'a' * 64); "
        kept = "kept = database.parent / '.previous-owl-job-1'; "
        move = job + kept + "job.exists() and job.rename(kept)"
        self.previous = synthetic_bundle(
            self.root, 'scratch old',
            job + "job.mkdir(parents=True); (job / 'snapshot.sqlite').write_text('snapshot')")
        for name, at_launch, failure in (
            ('set aside', move, None),
            ('left in place', "pass", 'not set aside'),
            ('deleted', job + "import shutil; shutil.rmtree(job, ignore_errors=True)", 'not set aside'),
            ('copied', job + kept + "import shutil; kept.exists() or shutil.copytree(job, kept)", 'not set aside'),
            ('emptied', move + "; (kept / 'snapshot.sqlite').write_text('')", 'lost its snapshot'),
            ('deleted later', "'after-upgrade' in load() and __import__('shutil').rmtree("
                              "database.parent / '.previous-owl-job-1'); "
                              + job + kept + "job.exists() and job.rename(kept)", 'changed after restart'),
        ):
            with self.subTest(name):
                artifact = synthetic_bundle(self.root, name, at_launch)
                if failure is None:
                    self.upgrade(artifact, name, retained=True)
                else:
                    with self.assertRaisesRegex(AssertionError, failure):
                        self.upgrade(artifact, name, retained=True)

    def test_retained_folder_option_needs_a_previous_bundle(self):
        run = subprocess.run(
            [sys.executable, smoke_desktop_bundle.__file__, self.previous, '--expect-retained-store-folder'],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 2)
        self.assertIn('requires --previous', run.stderr)
