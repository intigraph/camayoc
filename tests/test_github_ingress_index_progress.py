"""The run index is built without long pauses; writing passes keep theirs."""
import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
spec = importlib.util.spec_from_file_location('index_ingress', ROOT / 'scripts/github_ingress.py')
gi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gi)


class Stop(Exception):
    pass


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

    def test_a_caller_that_does_not_drain_exports_no_index_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            metric = Path(tmp) / 'spool.prom'
            gi.publish_spool_metrics(gi.Spool(':memory:'), metric, now=1)
            self.assertNotIn('index', metric.read_text())


class IndexProgressTests(unittest.TestCase):
    def test_progress_follows_the_real_steps_and_never_goes_back(self):
        spool = gi.Spool(':memory:')
        body = json.loads((ROOT / 'tests/fixtures/github/deliveries/check_run.completed.json').read_text())['body']
        for i in range(40):
            row = copy.deepcopy(body)
            row['check_run'].update(node_id=f'CR_{i}', name=f'test {i}', conclusion='success', head_sha=f'{i:040x}',
                                    completed_at='2026-11-01T01:00:00Z',
                                    html_url=f'https://github.com/o/r/actions/runs/{i + 1}/job/{i + 1}')
            spool.add(f'{i:02d}', 'check_run', row, now=i)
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

    def test_counting_reads_keys_and_not_bodies(self):
        spool = gi.Spool(':memory:')
        for sql in ("SELECT COUNT(*) FROM deliveries WHERE id<='x'", 'SELECT COUNT(*) FROM deliveries'):
            plan = ' '.join(row[-1] for row in spool.conn.execute('EXPLAIN QUERY PLAN ' + sql))
            self.assertIn('COVERING INDEX', plan)


if __name__ == '__main__':
    unittest.main()
