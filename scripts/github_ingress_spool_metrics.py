"""Local spool gauges in a separate textfile; never change delivery state."""
import errno
import os
from pathlib import Path
import sys
import time


def publish_spool_metrics(spool, path: Path | None, *, now: float | None = None) -> None:
    """Preserve the prior snapshot on an unreadable spool; failures are nonfatal."""
    if path is None:
        return
    try:
        count = spool.counts().get('quarantined', 0)
        if type(count) is not int or count < 0:
            raise ValueError('invalid quarantine count')
        stamp = time.time() if now is None else now
        data = ('# HELP camayoc_github_ingress_quarantined_deliveries Retained quarantined spool rows.\n'
                '# TYPE camayoc_github_ingress_quarantined_deliveries gauge\n'
                f'camayoc_github_ingress_quarantined_deliveries {count}\n'
                '# HELP camayoc_github_ingress_spool_snapshot_timestamp_seconds Last successful spool snapshot.\n'
                '# TYPE camayoc_github_ingress_spool_snapshot_timestamp_seconds gauge\n'
                f'camayoc_github_ingress_spool_snapshot_timestamp_seconds {stamp:.0f}\n').encode()
        tmp = path.with_name(path.name + '.tmp')
        try:
            tmp.write_bytes(data)
            os.replace(tmp, path)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise
            # Match receiver textfile support for a pre-created writable file
            # under ProtectSystem=strict. Never follow a symlink on fallback.
            fd = os.open(path, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
    except Exception as exc:  # metrics must not change drain or purge outcomes
        sys.stderr.write(f'github-ingress spool metrics failed: {type(exc).__name__}\n')
