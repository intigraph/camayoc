"""Bounded quarantine recovery through the production spool and CLI."""
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import github_ingress as gi


class RequeueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / 'queue.sqlite')
        self.spool = gi.Spool(self.path)
        self.addCleanup(self.spool.conn.close)
        for ident, state, reason, stamp in [
                ('new', 'quarantined', 'refusal %_ budget', 30),
                ('old', 'quarantined', 'refusal %_ budget', 10),
                ('tie', 'quarantined', 'refusal %_ budget', 10),
                ('other', 'quarantined', 'refusal XX budget', 1),
                ('pending', 'pending', 'refusal %_ budget', 0),
                ('written', 'written', 'refusal %_ budget', 0)]:
            self.spool.add(ident, 'issues', {}, now=stamp, state=state, reason=reason)
        self.spool.conn.execute('UPDATE deliveries SET attempts=8, next_at=9999999999')

    def rows(self):
        return self.spool.conn.execute('SELECT * FROM deliveries ORDER BY id').fetchall()

    def cli(self, *args):
        return subprocess.run([sys.executable, gi.__file__, 'requeue', '--spool', self.path,
                               *args], capture_output=True, text=True)

    def test_preview_is_read_only_and_literal(self):
        before = self.rows()
        connection = gi.Spool(self.path, read_only=True)
        self.addCleanup(connection.conn.close)
        with self.assertRaises(sqlite3.OperationalError):
            connection.conn.execute("UPDATE deliveries SET attempts=0")
        for flag in ([], ['--dry-run']):
            result = self.cli('--reason-like', '%_', '--limit', '2', *flag)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), dict(matched=3, selected=2, moved=0,
                             remaining_matched=3, oldest=10, newest=10))
            self.assertEqual(self.rows(), before)

    def test_apply_oldest_and_preserve_other_rows(self):
        before = {r[0]: r for r in self.rows()}
        result = self.cli('--reason-like', '%_', '--limit', '1', '--apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), dict(matched=3, selected=1, moved=1,
                         remaining_matched=2, oldest=10, newest=10))
        after = {r[0]: r for r in self.rows()}
        for ident in before.keys() - {'old'}:
            self.assertEqual(before[ident], after[ident])
        row = self.spool.conn.execute(
            "SELECT state, attempts, next_at, reason FROM deliveries WHERE id='old'").fetchone()
        self.assertEqual(row, ('pending', 0, 0, 'refusal %_ budget'))
        self.assertIn('old', [r[0] for r in self.spool.due(1)])
        self.assertEqual(self.spool.requeue('absent', 1, apply=True),
                         dict(matched=0, selected=0, moved=0, remaining_matched=0,
                              oldest=None, newest=None))

    def test_abbreviated_apply_cannot_release_deliveries(self):
        before = self.rows()
        result = self.cli("--reason-like", "budget", "--limit", "1", "--app")
        self.assertEqual(self.rows(), before)
        self.assertEqual(result.returncode, 2)

    def test_invalid_arguments(self):
        for reason in ('', '  \t'):
            self.assertNotEqual(self.cli('--reason-like', reason, '--limit', '1').returncode, 0)
        for limit in ('0', '5001', '-1'):
            self.assertNotEqual(self.cli('--reason-like', 'budget', '--limit', limit).returncode, 0)
        self.assertNotEqual(self.cli('--reason-like', 'budget').returncode, 0)
        self.assertNotEqual(self.cli('--reason-like', 'budget', '--limit', '1',
                                     '--apply', '--dry-run').returncode, 0)

    def test_concurrent_writer_and_shared_connection_lock(self):
        peer = gi.Spool(self.path)
        self.addCleanup(peer.conn.close)
        peer.conn.execute('BEGIN IMMEDIATE')
        peer.conn.execute("UPDATE deliveries SET state='written' WHERE id='old'")
        started, done = threading.Event(), threading.Event()
        results, errors = [], []

        def run():
            started.set()
            try:
                results.append(self.spool.requeue('%_', 1, apply=True))
            except BaseException as exc:
                errors.append(exc)
            finally:
                done.set()

        with self.spool.lock:
            thread = threading.Thread(target=run)
            thread.start()
            self.assertTrue(started.wait(2))
            self.assertFalse(done.wait(0.05))
        try:
            self.assertFalse(done.wait(0.05))
        finally:
            peer.conn.execute('COMMIT')
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results[0]['moved'], 1)
        states = dict(self.spool.conn.execute('SELECT id, state FROM deliveries'))
        self.assertEqual(states['old'], 'written')
        self.assertEqual(states['tie'], 'pending')

    def cohort(self):
        ids = [f'aaaaaaaa-bbbb-4ccc-8ddd-{i:012x}' for i in range(27)]
        for i, ident in enumerate(ids):
            self.spool.add(ident, 'push' if i < 12 else 'pull_request', {'ref': 'private-body'},
                           now=100+i, state='quarantined', reason='private %_ refusal')
        self.spool.conn.execute('UPDATE deliveries SET attempts=7, next_at=999')
        return ids

    def refused(self, *args):
        before = self.rows()
        result = self.cli(*args)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        for secret in ('aaaaaaaa', 'private', '%_'):
            self.assertNotIn(secret, result.stderr)
        self.assertEqual(self.rows(), before)

    def test_exact_preview_apply_and_repeat(self):
        ids = self.cohort()
        args = ['--reason-like', '%_', '--ids', *ids]
        before = self.rows()
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         dict(matched=27, selected=27, moved=0, remaining_matched=27))
        self.assertEqual(self.rows(), before)
        result = self.cli(*args, '--apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         dict(matched=27, selected=27, moved=27, remaining_matched=0))
        self.assertEqual(self.rows(), [
            row[:5] + ('pending', 0, 0) + row[8:] if row[0] in ids else row
            for row in before])
        self.refused(*args, '--apply')

    def test_exact_invalid_selectors(self):
        ids = self.cohort()
        for values in ([], [''], ['private'], [ids[0], ids[0]], [ids[0], ids[0].upper()],
                       [*ids, '--limit', '1'], [*ids, '--private']):
            with self.subTest(values=values):
                self.refused('--apply', '--reason-like', '%_', '--ids', *values)
        self.refused('--apply', '--reason-like', ' ', '--ids', *ids)
        for values in ([], [f'aaaaaaaa-bbbb-4ccc-8ddd-{i:012x}'
                            for i in range(gi.MAX_REQUEUE_IDS + 1)]):
            with self.assertRaises(ValueError):
                self.spool.requeue('%_', ids=values, apply=True)

    def test_exact_drift_refuses_even_with_same_number_of_matches(self):
        ids = self.cohort()
        args = ['--reason-like', 'private %_', '--ids', *ids]
        self.assertEqual(self.cli(*args).returncode, 0)
        self.spool.conn.execute("UPDATE deliveries SET id=? WHERE id=?", (ids[-1].upper(), ids[-1]))
        self.refused(*args)
        self.refused(*args, '--apply')
        self.spool.conn.execute("UPDATE deliveries SET id=?, reason='private XX' WHERE id=?",
                                (ids[-1], ids[-1].upper()))
        self.refused(*args, '--apply')

    def test_exact_partial_update_rolls_back(self):
        ids = self.cohort()
        for failure in ("IGNORE", "FAIL, 'private-body'"):
            self.spool.conn.execute(f"""
                CREATE TRIGGER skip_one BEFORE UPDATE ON deliveries
                WHEN OLD.received_at=110 BEGIN SELECT RAISE({failure}); END""")
            self.refused('--reason-like', '%_', '--ids', *ids, '--apply')
            self.spool.conn.execute("DROP TRIGGER skip_one")

    def test_exact_rechecks_after_competing_writer(self):
        ids = self.cohort()
        self.assertEqual(self.spool.requeue('%_', ids=ids)['selected'], 27)
        peer = gi.Spool(self.path)
        self.addCleanup(peer.conn.close)
        peer.conn.execute('BEGIN IMMEDIATE')
        peer.conn.execute("UPDATE deliveries SET state='written' WHERE id=?", (ids[-1],))
        expected = peer.conn.execute('SELECT * FROM deliveries ORDER BY id').fetchall()
        started = threading.Event()
        self.spool.conn.set_trace_callback(
            lambda sql: started.set() if sql == 'BEGIN IMMEDIATE' else None)
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.spool.requeue, '%_', ids=ids, apply=True)
            try:
                self.assertTrue(started.wait(2))
            finally:
                peer.conn.execute('COMMIT')
            with self.assertRaises(ValueError):
                future.result(timeout=5)
        self.assertEqual(self.rows(), expected)

    def test_exact_selection_never_reads_body(self):
        ids = self.cohort()

        def metadata_only(action, table, column, database, source):
            if action == sqlite3.SQLITE_READ and table == 'deliveries' and column == 'body':
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        self.spool.conn.set_authorizer(metadata_only)
        self.assertEqual(self.spool.requeue('%_', ids=ids)['moved'], 0)
        self.assertEqual(self.spool.requeue('%_', ids=ids, apply=True)['moved'], 27)
