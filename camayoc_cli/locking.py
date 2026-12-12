"""Exclusive file locks with identical blocking policy on POSIX and Windows."""
from contextlib import contextmanager
import errno
import os
import time

if os.name == 'nt':
    import msvcrt
else:
    import fcntl


@contextmanager
def exclusive(stream, *, blocking=True):
    """Lock byte zero on Windows, or the file on POSIX, until context exit.

    All cooperating callers lock the same byte. Windows permits locking past
    EOF, so no sentinel write or truncation can race with another process.
    """
    if os.name == 'nt':
        stream.seek(0)
        while True:
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                if not blocking or exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                time.sleep(0.05)
    else:
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
    try:
        yield
    finally:
        if os.name == 'nt':
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(stream, fcntl.LOCK_UN)
