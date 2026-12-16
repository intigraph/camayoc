"""Quarantine evidence survives investigation; metrics do not change delivery state."""
import importlib.util
import contextlib
import errno
import io
from pathlib import Path
import tempfile
import sys
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
spec = importlib.util.spec_from_file_location('retention_ingress', ROOT / 'scripts/github_ingress.py')
gi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gi)
DAY = 86400


class RetentionTests(unittest.TestCase):
    def test_old_quarantine_survives_actual_drain_loop_even_with_legacy_option(self):
        spool = gi.Spool(':memory:')
        spool.add('q', 'unknown', {}, now=0)
        spool.settle('q', 'quarantined', reason='retained refusal')
        stop = threading.Event()
        wake = threading.Event()
        with patch.object(gi.time, 'time', return_value=3 * DAY), patch.object(
                wake, 'wait', side_effect=lambda _: stop.set()):
            gi.run_drain_loop(spool, actor='fixture', writer=lambda _: self.fail('unexpected write'),
                              repos=set(), wake=wake, stop=stop, retain_days=2)
        self.assertEqual({'quarantined': 1}, spool.counts())

    def test_floor_expiry_longer_retention_and_unsettled_rows(self):
        spool = gi.Spool(':memory:')
        for state in ('written', 'ignored', 'duplicate', 'quarantined', 'pending', 'hydrate'):
            spool.add(state, 'unknown', {}, now=0)
            spool.settle(state, state)
        self.assertEqual(0, spool.purge(2, 14 * DAY - 1))
        self.assertEqual(4, spool.purge(2, 14 * DAY + 1))
        self.assertEqual({'pending': 1, 'hydrate': 1}, spool.counts())
        spool.add('long', 'unknown', {}, now=0)
        spool.settle('long', 'quarantined')
        self.assertEqual(0, spool.purge(30, 20 * DAY))
        self.assertEqual(1, spool.purge(30, 30 * DAY + 1))

    def test_purge_is_index_bounded_on_existing_spools(self):
        """An old spool without the index gains it on open; purge never scans."""
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'spool.db')
            spool = gi.Spool(path)
            spool.conn.execute('DROP INDEX deliveries_received')
            spool.conn.close()
            spool = gi.Spool(path)
            plan = ' '.join(row[-1] for row in spool.conn.execute(
                'EXPLAIN QUERY PLAN ' + gi.PURGE_SQL, (0,)).fetchall())
            spool.conn.close()
        self.assertIn('deliveries_received', plan)
        self.assertNotRegex(plan, r'SCAN deliveries(?! USING)')

    def test_spool_metric_counts_zero_and_refusal_and_records_freshness(self):
        spool = gi.Spool(':memory:')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'spool.prom'
            gi.publish_spool_metrics(spool, path, now=123)
            self.assertIn('camayoc_github_ingress_quarantined_deliveries 0\n', path.read_text())
            spool.add('q', 'unknown', {}, now=0)
            spool.settle('q', 'quarantined', reason='private diagnostic')
            gi.publish_spool_metrics(spool, path, now=124)
            text = path.read_text()
            self.assertIn('camayoc_github_ingress_quarantined_deliveries 1\n', text)
            self.assertIn('camayoc_github_ingress_spool_snapshot_timestamp_seconds 124\n', text)
            self.assertNotIn('private diagnostic', text)
            self.assertEqual({'quarantined': 1}, spool.counts())

    def test_standalone_drain_exports_retained_quarantine_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / 'spool.db'
            metric = Path(tmp) / 'spool.prom'
            spool = gi.Spool(str(database))
            spool.add('q', 'unknown', {}, now=0)
            spool.settle('q', 'quarantined')
            spool.conn.close()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, gi.main(['drain', '--spool', str(database), '--actor', 'fixture',
                                            '--spool-metrics-file', str(metric)]))
            self.assertIn('camayoc_github_ingress_quarantined_deliveries 1\n', metric.read_text())

    def test_metrics_can_rewrite_precreated_file_in_readonly_directory(self):
        spool = gi.Spool(':memory:')
        with tempfile.TemporaryDirectory() as tmp:
            metric = Path(tmp) / 'spool.prom'
            metric.write_text('prior\n')
            with patch.object(gi.os, 'replace', side_effect=OSError(errno.EROFS, 'fixture')):
                gi.publish_spool_metrics(spool, metric, now=200)
            self.assertIn('camayoc_github_ingress_quarantined_deliveries 0\n', metric.read_text())

    def test_unreadable_spool_does_not_publish_false_zero(self):
        spool = gi.Spool(':memory:')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'spool.prom'
            path.write_text('prior snapshot\n')
            with patch.object(spool, 'counts', side_effect=RuntimeError('private failure')), patch.object(
                    gi.sys.stderr, 'write') as err:
                gi.publish_spool_metrics(spool, path, now=125)
            self.assertEqual('prior snapshot\n', path.read_text())
            self.assertNotIn('private failure', ''.join(str(c) for c in err.call_args_list))


if __name__ == '__main__':
    unittest.main()
