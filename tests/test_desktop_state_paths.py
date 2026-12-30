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
