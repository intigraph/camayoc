"""Initial source adoption must retain every native ingress custody record."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import seed_change_custody as custody
import seed_source_epoch_migration as migration
import seed_work_items as native
from source_epoch_proof import OWNERSHIP_SCHEMA, canonical, identity_hash
from test_seed_change_custody import page
from test_seed_work_items import GRAPH, ID

OLD = {'store_id': 'fixture-lineage', 'log_epoch': 'old'}
NEW = {'store_id': 'fixture-lineage', 'log_epoch': 'new'}


def backup(source, target):
    a, b = sqlite3.connect(source), sqlite3.connect(target)
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()
    target.chmod(0o600)


def contents(path):
    conn = sqlite3.connect(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def retained(path):
    conn = sqlite3.connect(path)
    try:
        tables = conn.execute("SELECT name FROM sqlite_schema WHERE type='table' "
                              "AND name NOT IN ('stream_source','stream_epoch_migration') ORDER BY name").fetchall()
        return {name: conn.execute('SELECT * FROM "' + name.replace('"', '""') + '"').fetchall()
                for (name,) in tables}
    finally:
        conn.close()


class InitialAdoption(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'native.sqlite3'
        self.lock = self.path.with_suffix('.lock')
        self.lock.write_bytes(b'')
        self.lock.chmod(0o600)
        self.journal = custody.Journal(self.path, native.Board(GRAPH, 'demo'),
                                       server='https://peer-one.example.test', initial_tx=9)
        self.addCleanup(self.journal.db.close)
        self.journal.retain(page())
        self.journal.prepare(ID, 10, {'exact': 'frozen body', 'version': 1})
        self.journal.record_send_ended(ID, 'a' * 64, 1000)
        self.journal.db.execute('INSERT INTO verified VALUES(?,?)', ('demo-prior', 2))
        self.journal.db.execute('CREATE TABLE future_custody(id TEXT PRIMARY KEY,body TEXT)')
        self.journal.db.execute('INSERT INTO future_custody VALUES(?,?)', ('retained', 'opaque debt'))
        self.journal.bind_stream_source(OLD, 10)
        self.path.chmod(0o600)
        self.before, self.after = self.root / 'before.db', self.root / 'after.db'
        conn = sqlite3.connect(self.before)
        try:
            conn.executescript("""
            CREATE TABLE store_identity(id INTEGER PRIMARY KEY CHECK(id=1),store_id TEXT NOT NULL);
            INSERT INTO store_identity VALUES(1,'fixture-lineage');
            CREATE TABLE log_epoch(id INTEGER PRIMARY KEY CHECK(id=1),epoch TEXT NOT NULL,
                                   minted_at TEXT NOT NULL,reason TEXT NOT NULL);
            INSERT INTO log_epoch VALUES(1,'old','2026-01-01T00:00:00Z','initial creation');
            CREATE TABLE transactions(id INTEGER PRIMARY KEY,source TEXT);
            INSERT INTO transactions VALUES(17,'fixture');
            CREATE TABLE facts(id INTEGER PRIMARY KEY,object TEXT);
            INSERT INTO facts VALUES(1,'retained history');
            """)
            conn.commit()
        finally:
            conn.close()
        self.before.chmod(0o600)
        backup(self.before, self.after)
        conn = sqlite3.connect(self.after)
        try:
            conn.execute(OWNERSHIP_SCHEMA)
            conn.execute("INSERT INTO ownership_enforcement VALUES(1,1,'ready','new')")
            conn.execute("UPDATE log_epoch SET epoch='new',minted_at='2026-01-02T00:00:00Z',"
                         "reason='explicit store adopt'")
            conn.commit()
        finally:
            conn.close()

    def plan(self, path=None, origin=None):
        return migration.prepare(path or self.path, self.before, self.after, expected_cursor=10,
                                 operation='fixture-adoption', origin=origin)

    def apply(self, plan, path=None):
        path = path or self.path
        return migration.apply(path, path, plan, self.before, self.after,
                               expected_sha256=identity_hash(plan))

    def stage(self):
        path = self.root / 'staged.sqlite3'
        backup(self.path, path)
        path.with_suffix('.lock').write_bytes(b'')
        path.with_suffix('.lock').chmod(0o600)
        info = self.path.stat()
        plan = self.plan(path, origin={'db': str(self.path), 'inode': [info.st_dev, info.st_ino]})
        self.apply(plan, path)
        return path, plan, hashlib.sha256(path.read_bytes()).hexdigest()

    def promote(self, staged, plan, digest):
        return migration.promote(self.path, self.path, staged, plan,
                                 expected_sha256=identity_hash(plan), expected_staged_sha256=digest)

    def test_direct_transition_keeps_pending_verified_send_and_opaque_records(self):
        plan = self.plan()
        before = retained(self.path)
        info = self.path.stat()
        self.assertEqual('MIGRATED', self.apply(plan)['status'])
        self.assertEqual(before, retained(self.path))
        self.assertEqual((info.st_dev, info.st_ino), (self.path.stat().st_dev, self.path.stat().st_ino))
        self.journal.verify_stream_source(NEW)
        with self.assertRaises(custody.CustodyUnknown):
            self.journal.verify_stream_source(OLD)
        after = contents(self.path)
        self.assertEqual('ALREADY_APPLIED', self.apply(plan)['status'])
        self.assertEqual(after, contents(self.path))

    def test_normal_bind_still_refuses_replacement(self):
        before = contents(self.path)
        with self.assertRaises(custody.CustodyUnknown):
            self.journal.bind_stream_source(NEW, 10)
        self.assertEqual(before, contents(self.path))

    def test_active_native_tick_or_stream_lock_refuses_without_writes(self):
        plan = self.plan()
        before = contents(self.path)
        with self.lock.open('a') as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.apply(plan)
        self.assertEqual(before, contents(self.path))

    def test_missing_or_aliased_lock_does_not_bootstrap_a_new_custody_scope(self):
        plan = self.plan()
        self.lock.rename(self.root / 'retained-old-lock')
        before = contents(self.path)
        with self.assertRaises(FileNotFoundError):
            self.apply(plan)
        self.assertFalse(self.lock.exists())
        self.lock.symlink_to(self.root / 'retained-old-lock')
        with self.assertRaises(OSError):
            self.apply(plan)
        self.assertEqual(before, contents(self.path))

    def test_changed_receiving_authority_or_pending_body_refuses_atomically(self):
        for sql in ("UPDATE authority SET server='https://other.example.test'",
                    "UPDATE pending SET body='changed after review'",
                    'UPDATE authority SET cursor=11'):
            with self.subTest(sql=sql):
                plan = self.plan()
                self.journal.db.execute('SAVEPOINT fixture_change')
                self.journal.db.execute(sql)
                self.journal.db.execute('RELEASE fixture_change')
                before = contents(self.path)
                with self.assertRaises(ValueError):
                    self.apply(plan)
                self.assertEqual(before, contents(self.path))
                # Each case starts from its own actual reviewed state; restore
                # fixture values only, never a production database or cursor.
                self.journal.db.execute('UPDATE authority SET server=?,cursor=10',
                                        ('https://peer-one.example.test',))
                self.journal.db.execute('UPDATE pending SET body=?',
                                        (json.dumps({'exact': 'frozen body', 'version': 1},
                                                    sort_keys=True, separators=(',', ':')),))

    def test_changed_source_history_cannot_authorize_a_binding(self):
        plan = self.plan()
        conn = sqlite3.connect(self.after)
        try:
            conn.execute("UPDATE facts SET object='different history'")
            conn.commit()
        finally:
            conn.close()
        before = contents(self.path)
        with self.assertRaises(ValueError):
            self.apply(plan)
        self.assertEqual(before, contents(self.path))

    def test_staging_promotes_only_binding_and_receipt_to_original(self):
        before = retained(self.path)
        staged, plan, digest = self.stage()
        self.assertEqual('MIGRATED', self.promote(staged, plan, digest)['status'])
        self.assertEqual(before, retained(self.path))
        self.journal.verify_stream_source(NEW)
        self.journal.db.execute('UPDATE authority SET cursor=11')
        self.journal.db.execute("INSERT INTO future_custody VALUES('later','retain too')")
        progressed = contents(self.path)
        self.assertEqual('ALREADY_APPLIED', self.promote(staged, plan, digest)['status'])
        self.assertEqual(progressed, contents(self.path))

    def test_staged_mutation_or_hash_mismatch_refuses_original_writes(self):
        staged, plan, digest = self.stage()
        before = contents(self.path)
        with self.assertRaises(ValueError):
            self.promote(staged, plan, '0' * 64)
        conn = sqlite3.connect(staged)
        try:
            conn.execute("UPDATE pending SET body='tampered result'")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(ValueError):
            self.promote(staged, plan, hashlib.sha256(staged.read_bytes()).hexdigest())
        self.assertEqual(before, contents(self.path))

    def test_real_promote_cli_uses_no_source_images_or_network(self):
        staged, plan, digest = self.stage()
        path = self.root / 'plan.json'
        path.write_bytes(canonical(plan))
        path.chmod(0o600)
        self.before.unlink()
        self.after.unlink()
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/seed_source_epoch_migration.py'),
                                 'promote', '--db', str(self.path), '--plan', str(path),
                                 '--expected-plan-sha256', identity_hash(plan), '--staged', str(staged),
                                 '--expected-staged-sha256', digest],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual('MIGRATED', json.loads(result.stdout)['status'])
