"""Local spool gauges in a separate textfile; never change delivery state."""
import errno
import os
from pathlib import Path
import re
import sys
import time

#: Must equal github_ingress.STOPPED_STATE (asserted in tests; no import cycle).
STOPPED_STATE = 'drain_batches_stopped_total:'


def _index_lines(index: dict | None) -> str:
    """Gauges for the run index: None when the caller does not drain, {} when complete."""
    if index is None:
        return ''
    lines = ('# HELP camayoc_github_ingress_index_building 1 while the drain reads its run index and cannot write.\n'
             '# TYPE camayoc_github_ingress_index_building gauge\n'
             f'camayoc_github_ingress_index_building {int(bool(index))}\n')
    if index:
        if index['step'] not in ('map', 'history', 'settle'):
            raise ValueError('invalid index step')
        for name, text in (('read', 'Rows the current index step has read.'),
                           ('total', 'Rows the current index step has to read.')):
            lines += (f'# HELP camayoc_github_ingress_index_{name}_rows {text}\n'
                      f'# TYPE camayoc_github_ingress_index_{name}_rows gauge\n'
                      f'camayoc_github_ingress_index_{name}_rows{{step="{index["step"]}"}} {int(index[name])}\n')
    return lines


def publish_spool_metrics(spool, path: Path | None, *, now: float | None = None,
                          index: dict | None = None) -> None:
    """Preserve the prior snapshot on an unreadable spool; failures are nonfatal."""
    if path is None:
        return
    try:
        count = spool.counts().get('quarantined', 0)
        if type(count) is not int or count < 0:
            raise ValueError('invalid quarantine count')
        stamp = time.time() if now is None else now
        # aegis-4fl: passes stopped on an indeterminate /episode write, by reason.
        stopped = spool.state_prefix(STOPPED_STATE)
        if any(not re.fullmatch(r'[a-z_]+', reason) or value < 0 for reason, value in stopped.items()):
            raise ValueError('invalid stopped-pass counter')
        lines = ''.join(f'camayoc_github_ingress_drain_batches_stopped_total{{reason="{reason}"}} {value:.0f}\n'
                        for reason, value in sorted(stopped.items()))
        data = ('# HELP camayoc_github_ingress_quarantined_deliveries Retained quarantined spool rows.\n'
                '# TYPE camayoc_github_ingress_quarantined_deliveries gauge\n'
                f'camayoc_github_ingress_quarantined_deliveries {count}\n'
                '# HELP camayoc_github_ingress_spool_snapshot_timestamp_seconds Last successful spool snapshot.\n'
                '# TYPE camayoc_github_ingress_spool_snapshot_timestamp_seconds gauge\n'
                f'camayoc_github_ingress_spool_snapshot_timestamp_seconds {stamp:.0f}\n'
                '# HELP camayoc_github_ingress_drain_batches_stopped_total Drain passes stopped on an indeterminate write.\n'
                '# TYPE camayoc_github_ingress_drain_batches_stopped_total counter\n'
                + lines + _index_lines(index)).encode()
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
