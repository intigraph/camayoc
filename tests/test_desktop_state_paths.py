"""Desktop startup with a synthetic macOS profile and no bundled server."""

import io
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from camayoc_cli import desktop


@unittest.skipUnless(os.name == 'posix', 'requires POSIX symlinks and permissions')
class DesktopStatePaths(unittest.TestCase):
    def test_redirected_state(self):
        self.check_redirect('Library/Application Support/Camayoc')

    def test_redirected_ancestor(self):
        self.check_redirect('Library/Application Support')

    def test_dangling_state(self):
        self.check_dangling('Library/Application Support/Camayoc')

    def test_dangling_ancestor(self):
        self.check_dangling('Library/Application Support')

    def check_redirect(self, relative_path):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / 'home'
            state = home / 'Library/Application Support/Camayoc'
            state.mkdir(parents=True)
            state.chmod(0o750)
            (state / 'sentinel').write_bytes(b'untouched')

            link = home / relative_path
            target = root / 'redirected'
            link.rename(target)
            link.symlink_to(target, target_is_directory=True)
            redirected_state = target / state.relative_to(link)

            with patch.object(desktop.sys, 'platform', 'darwin'), \
                    patch.object(Path, 'home', return_value=home), \
                    patch.object(desktop.signal, 'signal'), \
                    patch.object(desktop.store_guard, 'Guard') as guard, \
                    patch.object(desktop, 'run', return_value=0) as run:
                with patch.object(desktop.os, 'chmod', wraps=os.chmod) as chmod, \
                        patch.object(desktop.sys, 'stderr', new_callable=io.StringIO) as errors:
                    self.assertEqual(desktop.main(), 3)
                self.assertIn('symlink', errors.getvalue())
                chmod.assert_not_called()
                guard.assert_not_called()
                run.assert_not_called()
                self.assertEqual(stat.S_IMODE(redirected_state.stat().st_mode), 0o750)
                self.assertEqual((redirected_state / 'sentinel').read_bytes(), b'untouched')

                link.unlink()
                target.rename(link)
                self.assertEqual(desktop.main(), 0)
                guard.assert_called_once_with(state, desktop.store_guard.DESKTOP_LOCK)
                run.assert_called_once_with(state, guard.return_value)
                guard.return_value.close.assert_called_once_with()
                self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)

    def check_dangling(self, relative_path):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / 'home'
            state = home / 'Library/Application Support/Camayoc'
            state.mkdir(parents=True)
            state.chmod(0o750)
            (state / 'sentinel').write_bytes(b'untouched')

            # The data sits elsewhere, so the link names a missing destination.
            link = home / relative_path
            detached = root / 'detached'
            missing = root / 'missing'
            link.rename(detached)
            link.symlink_to(missing, target_is_directory=True)
            detached_state = detached / state.relative_to(link)

            with patch.object(desktop.sys, 'platform', 'darwin'), \
                    patch.object(Path, 'home', return_value=home), \
                    patch.object(desktop.signal, 'signal'), \
                    patch.object(desktop.store_guard, 'Guard') as guard, \
                    patch.object(desktop, 'run', return_value=0) as run:
                with patch.object(desktop.os, 'chmod', wraps=os.chmod) as chmod, \
                        patch.object(desktop.sys, 'stderr', new_callable=io.StringIO) as errors:
                    self.assertEqual(desktop.main(), 3)
                # Creating the directory would also fail here. The message shows
                # that the link check refused before any attempt to create it.
                self.assertIn('symlink', errors.getvalue())
                chmod.assert_not_called()
                guard.assert_not_called()
                run.assert_not_called()
                self.assertFalse(os.path.lexists(missing))
                self.assertEqual(link.readlink(), missing)
                self.assertEqual(stat.S_IMODE(detached_state.stat().st_mode), 0o750)
                self.assertEqual((detached_state / 'sentinel').read_bytes(), b'untouched')

                link.unlink()
                detached.rename(link)
                self.assertEqual(desktop.main(), 0)
                guard.assert_called_once_with(state, desktop.store_guard.DESKTOP_LOCK)
                run.assert_called_once_with(state, guard.return_value)
                guard.return_value.close.assert_called_once_with()
                self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
                self.assertEqual((state / 'sentinel').read_bytes(), b'untouched')

    def test_missing_state_below_redirected_ancestor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / 'home'
            state = home / 'Library/Application Support/Camayoc'
            parent = state.parent
            parent.mkdir(parents=True)
            parent.chmod(0o750)

            # The redirected parent exists, but no profile was ever created in it.
            target = root / 'redirected'
            parent.rename(target)
            parent.symlink_to(target, target_is_directory=True)

            with patch.object(desktop.sys, 'platform', 'darwin'), \
                    patch.object(Path, 'home', return_value=home), \
                    patch.object(desktop.signal, 'signal'), \
                    patch.object(desktop.store_guard, 'Guard') as guard, \
                    patch.object(desktop, 'run', return_value=0) as run:
                with patch.object(desktop.os, 'chmod', wraps=os.chmod) as chmod, \
                        patch.object(desktop.sys, 'stderr', new_callable=io.StringIO) as errors:
                    self.assertEqual(desktop.main(), 3)
                self.assertIn('symlink', errors.getvalue())
                chmod.assert_not_called()
                guard.assert_not_called()
                run.assert_not_called()
                self.assertEqual(list(target.iterdir()), [])
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o750)

                parent.unlink()
                target.rename(parent)
                self.assertEqual(desktop.main(), 0)
                guard.assert_called_once_with(state, desktop.store_guard.DESKTOP_LOCK)
                run.assert_called_once_with(state, guard.return_value)
                guard.return_value.close.assert_called_once_with()
                self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
                self.assertEqual(list(state.iterdir()), [])
                self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o750)
