"""Quarantine evidence survives investigation; metrics do not change delivery state."""
import importlib.util
import contextlib
import errno
import io
from pathlib import Path
import tempfile
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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
        self.assertNotRegex(plan, r'SCAN (?:d|deliveries|check_passes|run_index)\b')

    def test_pass_budget_releases_lock_and_resumes_all_tables(self):
        spool = gi.Spool(':memory:')
        for i in range(105):
            spool.add(str(i), 'check_run', {}, now=0, state='written')
            spool.conn.execute('INSERT INTO check_bad VALUES (?,0)', (str(i),))
            spool.conn.execute('INSERT INTO run_created VALUES (?,0)', (i,))
        spool.add('protected', 'check_run', {}, now=0, state='superseded')
        clock = [0.0]

        def pause(seconds):
            self.assertFalse(spool.lock.locked())
            self.assertFalse(spool.conn.in_transaction)
            self.assertGreater(seconds, 0)
            clock[0] += gi.PURGE_PASS_SECONDS

        with patch.object(gi.time, 'sleep', pause), patch.object(
                gi.time, 'monotonic', lambda: clock[0]):
            self.assertEqual(50, spool.purge(14, 100 * DAY))
        self.assertEqual({'written': 55, 'superseded': 1}, spool.counts())
        with contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(55, spool.purge(14, 100 * DAY))
        self.assertRegex(log.getvalue(), r'^github-ingress purge rows=265 longest_lock_seconds=[0-9.]+$')
        self.assertEqual({'superseded': 1}, spool.counts())
        for table in ('check_bad', 'run_created'):
            self.assertEqual([], spool.conn.execute(f'SELECT * FROM {table}').fetchall())

    def add_skipped(self, spool, key, now=0):
        spool.add(key, 'check_run', {}, now=now, state='skipped')
        spool.conn.execute("INSERT INTO check_passes VALUES (?, 'key', 'stamp', 1, 1)", (key,))

    def test_trigger_cost_splits_fifty_skipped_deliveries(self):
        spool = gi.Spool(':memory:')
        for i in range(50):
            self.add_skipped(spool, str(i))
        self.assertEqual(0, spool.purge(1, 14 * DAY))
        changes = [spool.conn.total_changes]

        def pause(_):
            self.assertFalse(spool.lock.locked())
            self.assertFalse(spool.conn.in_transaction)
            changes.append(spool.conn.total_changes)

        with patch.object(gi.time, 'sleep', pause), contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(50, spool.purge(1, 14 * DAY + 1))
        self.assertEqual([50, 50], [b - a for a, b in zip(changes, changes[1:])])
        self.assertIn('purge rows=100 ', log.getvalue())
        self.assertEqual([], spool.conn.execute('SELECT * FROM check_passes').fetchall())

    def test_mixed_cost_partial_batch_resumes_and_preserves_history_boundary(self):
        spool = gi.Spool(':memory:')
        for i in range(47):
            spool.add(str(i), 'push', {}, now=0, state='written')
        self.add_skipped(spool, 'pair', 1)
        self.add_skipped(spool, 'triple', 2)
        spool.conn.execute("INSERT INTO run_index(id,next_at) VALUES ('triple',0)")
        for table in ('check_bad', 'run_created'):
            spool.conn.executemany(f'INSERT INTO {table} VALUES (?,?)', [(1, 0), (2, DAY)])
        changes = [spool.conn.total_changes]
        with patch.object(gi.time, 'sleep', lambda _: changes.append(spool.conn.total_changes)), contextlib.redirect_stderr(
                io.StringIO()) as log:
            self.assertEqual(49, spool.purge(1, 91 * DAY))
        changes.append(spool.conn.total_changes)
        self.assertEqual([49, 1, 1, 3], [b - a for a, b in zip(changes, changes[1:])])
        self.assertIn('purge rows=54 ', log.getvalue())
        for table in ('check_bad', 'run_created'):
            self.assertEqual([DAY], [r[1] for r in spool.conn.execute(f'SELECT * FROM {table}')])
        for table in ('run_index', 'check_passes'):
            self.assertEqual([], spool.conn.execute(f'SELECT * FROM {table}').fetchall())

    def test_slow_delete_is_interrupted_and_connection_restored(self):
        spool = gi.Spool(':memory:')
        for i in range(50):
            self.add_skipped(spool, str(i))
        clock = [0.0]
        spool.conn.create_function('advance', 0, lambda: clock.__setitem__(0, 1.0))
        spool.conn.execute('CREATE TEMP TRIGGER slow AFTER DELETE ON deliveries BEGIN SELECT advance(); END')
        with patch.object(gi.time, 'monotonic', lambda: clock[0]):
            self.assertEqual(0, spool.purge(14, 100 * DAY))
        self.assertEqual({'skipped': 50}, spool.counts())
        self.assertEqual(50, spool.conn.execute('SELECT COUNT(*) FROM check_passes').fetchone()[0])
        self.assertFalse(spool.conn.in_transaction)
        self.assertEqual(10000, spool.conn.execute('PRAGMA busy_timeout').fetchone()[0])
        spool.conn.execute('DROP TRIGGER slow')
        self.assertEqual(50, spool.purge(14, 100 * DAY))

    def test_two_hours_expired_while_receiver_inserts(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            path = str(Path(tmp) / 'spool.db')
            drain = gi.Spool(path)
            stack.callback(drain.conn.close)
            receiver = gi.Spool(path)
            stack.callback(receiver.conn.close)
            drain.conn.execute('BEGIN')
            drain.conn.executemany(
                "INSERT INTO deliveries(id,event,body,received_at,state) VALUES (?,'check_run',?,?,'written')",
                ((str(i), b'x' * 1024, i) for i in range(7200)))
            drain.conn.execute("UPDATE deliveries SET state='skipped'")
            drain.conn.execute("INSERT INTO check_passes SELECT id,'key','stamp',1,1 FROM deliveries")
            drain.conn.commit()
            stop = threading.Event()
            ready = threading.Event()
            waits = []

            def receive():
                while not stop.is_set():
                    start = time.monotonic()
                    receiver.add(f'new-{len(waits)}', 'check_run', {}, now=100 * DAY)
                    waits.append(time.monotonic() - start)
                    ready.set()
                    stop.wait(0.002)

            with ThreadPoolExecutor(max_workers=1) as pool:
                writer = pool.submit(receive)
                try:
                    self.assertTrue(ready.wait(2))
                    before = len(waits)
                    deleted = 0
                    for _ in range(200):
                        deleted += drain.purge(14, 100 * DAY)
                        if deleted == 7200:
                            break
                finally:
                    stop.set()
                    writer.result()
            self.assertEqual(7200, deleted)
            self.assertGreater(len(waits), before + 1)
            self.assertEqual({'pending': len(waits)}, drain.counts())
            self.assertLess(max(waits), 2.0)
            print(f'Concurrent inserts={len(waits)} max_wait_seconds={max(waits):.6f}')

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
