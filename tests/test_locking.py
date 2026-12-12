"""Real process contention exercises the native backend on each CI platform."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from camayoc_cli.locking import exclusive


CHILD = '''
import sys
from camayoc_cli.locking import exclusive
with open(sys.argv[1], 'a+b') as stream:
    try:
        with exclusive(stream, blocking=sys.argv[2] == 'blocking'):
            print('acquired', flush=True)
    except OSError:
        print('refused', flush=True)
'''


class FileLock(unittest.TestCase):
    def test_nonblocking_contention_and_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'store.lock'
            with path.open('a+b') as stream:
                with exclusive(stream, blocking=False):
                    result = subprocess.run([sys.executable, '-c', CHILD, str(path), 'nonblocking'],
                                            capture_output=True, text=True, timeout=10, check=True)
                    self.assertEqual(result.stdout.strip(), 'refused')
                result = subprocess.run([sys.executable, '-c', CHILD, str(path), 'nonblocking'],
                                        capture_output=True, text=True, timeout=10, check=True)
                self.assertEqual(result.stdout.strip(), 'acquired')

    def test_exception_releases_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (Path(tmp) / 'store.lock').open('a+b') as stream:
                with self.assertRaisesRegex(ValueError, 'test'):
                    with exclusive(stream):
                        raise ValueError('test')
                with exclusive(stream, blocking=False):
                    pass

    def test_blocking_waiter_acquires_after_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'store.lock'
            with path.open('a+b') as stream:
                with exclusive(stream):
                    child = subprocess.Popen([sys.executable, '-c', CHILD, str(path), 'blocking'],
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    try:
                        with self.assertRaises(subprocess.TimeoutExpired):
                            child.communicate(timeout=0.3)
                    except BaseException:
                        child.kill()
                        child.wait()
                        raise
                try:
                    stdout, stderr = child.communicate(timeout=10)
                    self.assertEqual(child.returncode, 0, stderr)
                    self.assertEqual(stdout.strip(), 'acquired')
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait()
