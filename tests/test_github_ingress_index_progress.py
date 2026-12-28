"""The run index is built without long pauses; writing passes keep theirs."""
import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
spec = importlib.util.spec_from_file_location('index_ingress', ROOT / 'scripts/github_ingress.py')
gi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gi)


CHECK = json.loads((ROOT / 'tests/fixtures/github/deliveries/check_run.completed.json').read_text())['body']


class Stop(Exception):
    pass


def passed_check(i):
    row = copy.deepcopy(CHECK)
    row['check_run'].update(node_id=f'CR_{i}', name=f'test {i}', conclusion='success', head_sha=f'{i:040x}',
                            completed_at='2026-11-01T01:00:00Z',
                            html_url=f'https://github.com/o/r/actions/runs/{i + 1}/job/{i + 1}')
    return row


class IndexPaceTests(unittest.TestCase):
    def loop(self, passes, *, loop='480', metric=None):
        """Run the real drain loop over scripted passes; return pauses and log lines."""
        pauses, out = [], io.StringIO()

        def sleep(seconds):
            pauses.append(seconds)
            if len(pauses) == len(passes):
                raise Stop

        with tempfile.TemporaryDirectory() as tmp, patch.object(
                gi, 'drain_once', side_effect=passes), patch.object(
                gi.time, 'sleep', side_effect=sleep), contextlib.redirect_stdout(out):
            argv = ['drain', '--spool', str(Path(tmp) / 's.db'), '--actor', 'fixture', '--loop', loop]
            if metric:
                argv += ['--spool-metrics-file', str(metric)]
            with self.assertRaises(Stop):
                gi.main(argv)
        return pauses, [json.loads(line) for line in out.getvalue().splitlines()]

    def test_only_an_index_pass_shortens_the_pause(self):
        passes = [{'coalescing': 1}, {'coalescing': 1, 'superseded': 7}, {'written': 50},
                  {'coalescing': 1}, {'written': 3}, {}, {'deferred': 17, 'retry': 32, 'stopped': 1}]
        pauses, _ = self.loop(passes)
        short = gi.INDEX_PAUSE_SECONDS
        self.assertEqual([short, short, 480, short, 480, 480, 480], pauses)

    def test_writing_passes_are_never_closer_than_the_loop(self):
        passes = [{'written': 50}, {'coalescing': 1}, {'coalescing': 1}, {'written': 50}, {'written': 1}]
        pauses, _ = self.loop(passes)
        writes = [i for i, counts in enumerate(passes) if 'written' in counts]
        for first, second in zip(writes, writes[1:]):
            self.assertGreaterEqual(sum(pauses[first:second]), 480)

    def test_a_loop_shorter_than_the_index_pause_is_kept(self):
        self.assertEqual([2.0], self.loop([{'coalescing': 1}], loop='2')[0])

    def test_progress_is_logged_and_exported_only_while_building(self):
        with tempfile.TemporaryDirectory() as tmp:
            metric = Path(tmp) / 'spool.prom'
            _, lines = self.loop([{'coalescing': 1}], metric=metric)
            self.assertEqual({'step', 'read', 'total'}, set(lines[0]['index']))
            text = metric.read_text()
            self.assertIn('camayoc_github_ingress_index_building 1\n', text)
            self.assertIn('camayoc_github_ingress_index_total_rows{step="', text)
            _, lines = self.loop([{'written': 1}], metric=metric)
            self.assertEqual([{'written': 1}], lines)
            text = metric.read_text()
            self.assertIn('camayoc_github_ingress_index_building 0\n', text)
            self.assertNotIn('_rows', text)

    def test_an_unreadable_progress_never_stops_the_drain(self):
        passes = [{'coalescing': 1}, {'coalescing': 1}, {'written': 50}, {}]
        with tempfile.TemporaryDirectory() as tmp:
            metric = Path(tmp) / 'spool.prom'
            snapshots, publish = [], gi.publish_spool_metrics

            def record(*args, **kwargs):
                publish(*args, **kwargs)
                snapshots.append(metric.read_text())

            good = {'step': 'history', 'read': 3, 'total': 9}
            with patch.object(gi.Spool, 'index_progress', side_effect=[
                    good, sqlite3.OperationalError('database is locked')]), patch.object(
                    gi, 'publish_spool_metrics', side_effect=record), contextlib.redirect_stderr(io.StringIO()) as err:
                pauses, lines = self.loop(passes, metric=metric)
        # Every later pass ran, and the pass that wrote kept its full pause.
        self.assertEqual([gi.INDEX_PAUSE_SECONDS, gi.INDEX_PAUSE_SECONDS, 480, 480], pauses)
        self.assertEqual([good, 'unknown', None, None], [line.get('index') for line in lines])
        # The unknown pass published nothing: neither a zero nor a completed index.
        self.assertEqual(3, len(snapshots))
        self.assertIn('index_building 1\n', snapshots[0])
        self.assertIn('index_read_rows{step="history"} 3\n', snapshots[0])
        self.assertIn('index_building 0\n', snapshots[1])
        self.assertIn('progress unknown: OperationalError', err.getvalue())
        self.assertNotIn('database is locked', err.getvalue())

    def test_an_unreadable_progress_leaves_the_prior_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            metric = Path(tmp) / 'spool.prom'
            metric.write_text('prior snapshot\n')
            with patch.object(gi.Spool, 'index_progress', side_effect=sqlite3.OperationalError('locked')), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.loop([{'coalescing': 1}], metric=metric)
            self.assertEqual('prior snapshot\n', metric.read_text())

    def test_a_failed_pass_stays_visible(self):
        for fault, category in ((sqlite3.OperationalError('selection failed'), 'database error'),
                                (RuntimeError('write failed'), 'failure')):
            with self.subTest(fault=str(fault)), tempfile.TemporaryDirectory() as tmp, patch.object(
                    gi, 'drain_once', side_effect=fault) as drain, patch.object(gi.time, 'sleep') as sleep, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                result = gi.main(['drain', '--spool', str(Path(tmp) / 's.db'), '--actor', 'fixture', '--loop', '480'])
                self.assertEqual(1, result)
                self.assertEqual(f'github-ingress drain error {category}\n', err.getvalue())
                drain.assert_called_once()
                sleep.assert_not_called()

    def test_a_caller_that_does_not_drain_exports_no_index_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            metric = Path(tmp) / 'spool.prom'
            gi.publish_spool_metrics(gi.Spool(':memory:'), metric, now=1)
            self.assertNotIn('index', metric.read_text())


class IndexProgressTests(unittest.TestCase):
    def test_progress_follows_the_real_steps_and_never_goes_back(self):
        spool = gi.Spool(':memory:')
        for i in range(40):
            spool.add(f'{i:02d}', 'check_run', passed_check(i), now=i)
        writes, seen, clock = [], [], iter(range(10 ** 6))

        # Every pass gets time for one or two transactions, as a huge spool would.
        with patch.object(gi, 'RUN_SCAN_LIMIT', 7), patch.object(gi, 'CHECK_SCAN_LIMIT', 7), patch.object(
                gi, 'RUN_SCAN_SECONDS', 2), patch.object(gi.time, 'monotonic', side_effect=lambda: next(clock)):
            for _ in range(200):
                counts = gi.drain_once(spool, actor='t', writer=writes.append, now=100)
                if not counts.get('coalescing'):
                    break
                self.assertEqual([], writes)
                seen.append(spool.index_progress(100))
        self.assertNotIn('coalescing', counts)
        for step in ('map', 'history'):
            read = [p['read'] for p in seen if p['step'] == step]
            self.assertGreater(len(set(read)), 1, step)
            self.assertEqual(sorted(read), read)
            self.assertTrue(all(0 <= p['read'] <= p['total'] == 40 for p in seen if p['step'] == step))

    def test_a_spool_without_passes_never_reports_the_history_step(self):
        spool = gi.Spool(':memory:')
        spool.conn.execute("INSERT INTO check_scan VALUES('',NULL)")
        spool.add('push', 'push', {}, now=0)
        self.assertEqual({'step': 'settle', 'read': 0, 'total': 0}, spool.index_progress(1))

    def test_a_receiver_keeps_its_place_beside_a_drain_that_builds_the_index(self):
        """Two processes on one spool file, with the real loop and real locks."""
        wait = 3.0
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'spool.db')
            receiver = gi.Spool(path)
            self.addCleanup(receiver.conn.close)
            for i in range(600):
                receiver.add(f'{i:04d}', 'check_run', passed_check(i))
            receiver.conn.execute(f'PRAGMA busy_timeout={int(wait * 1000)}')
            code = ('import sys; sys.path.insert(0, sys.argv[1]); import github_ingress as gi; '
                    'gi.RUN_SCAN_SECONDS = 0.01; gi.INDEX_PAUSE_SECONDS = 0.05; gi.CHECK_SCAN_LIMIT = 100; '
                    'gi.main(["drain", "--spool", sys.argv[2], "--actor", "t", "--loop", "480"])')
            log = Path(tmp) / 'drain.log'
            with log.open('w') as out:
                drain = subprocess.Popen([sys.executable, '-c', code, str(ROOT / 'scripts'), path],
                                         stdout=out, stderr=subprocess.STDOUT)
                try:
                    waits, end = [], time.monotonic() + 45

                    def passes():
                        lines = log.read_text().splitlines()
                        return [line for line in lines if line.startswith('{"coalescing"')], lines

                    while not passes()[0] and time.monotonic() < end:
                        time.sleep(0.01)
                    before = len(passes()[0])
                    # A locked spool raises here after the bounded wait: the delivery would be lost.
                    for i in range(600, 640):
                        began = time.monotonic()
                        self.assertEqual('accepted', receiver.add(f'{i:04d}', 'check_run', passed_check(i)))
                        waits.append(time.monotonic() - began)
                        time.sleep(0.01)
                    during = len(passes()[0])
                    # The first pass after the index writes; then the loop pauses for 480 seconds.
                    while '"written"' not in log.read_text() and time.monotonic() < end and drain.poll() is None:
                        time.sleep(0.05)
                    self.assertIn('"written"', log.read_text())
                    self.assertIsNone(drain.poll(), log.read_text()[-2000:])
                finally:
                    drain.kill()
                    drain.wait()
            self.assertGreater(before, 0)
            self.assertGreater(during, before, 'the index was not being built beside the receiver')
            self.assertLess(max(waits), wait)
            self.assertEqual(640, receiver.conn.execute('SELECT COUNT(*) FROM deliveries').fetchone()[0])

    def test_a_long_pass_yields_the_writer_lock(self):
        spool = gi.Spool(':memory:')
        for i in range(40):
            spool.add(f'{i:02d}', 'check_run', passed_check(i), now=i)
        gaps, clock = [], iter(range(10 ** 6))

        def sleep(seconds):
            self.assertFalse(spool.conn.in_transaction)
            gaps.append(seconds)

        with patch.object(gi, 'RUN_SCAN_LIMIT', 7), patch.object(gi.time, 'sleep', side_effect=sleep), patch.object(
                gi.time, 'perf_counter', side_effect=lambda: next(clock) * 0.4):
            gi.drain_once(spool, actor='t', writer=lambda _: None, now=100)
        self.assertGreater(len(gaps), 1)
        self.assertEqual({gi.INDEX_GAP_SECONDS}, set(gaps))
        self.assertGreater(gi.INDEX_GAP_SECONDS, 0.1)

    def test_a_short_pass_does_not_sleep(self):
        spool = gi.Spool(':memory:')
        spool.add('one', 'check_run', passed_check(1), now=1)
        with patch.object(gi.time, 'sleep', side_effect=AssertionError('slept')):
            self.assertEqual({'written': 1}, gi.drain_once(spool, actor='t', writer=lambda _: None, now=100))

    def test_counting_reads_keys_and_not_bodies(self):
        spool = gi.Spool(':memory:')
        for sql in ("SELECT COUNT(*) FROM deliveries WHERE id<='x'", 'SELECT COUNT(*) FROM deliveries'):
            plan = ' '.join(row[-1] for row in spool.conn.execute('EXPLAIN QUERY PLAN ' + sql))
            self.assertIn('COVERING INDEX', plan)


if __name__ == '__main__':
    unittest.main()
