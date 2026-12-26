"""Offline controls: eligibility counts observe acknowledgements and change nothing."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

import test_moved_work_item as moved
import test_seed_work_item_backfill as backfill
import test_seed_work_item_sync as fixture
from test_seed_change_custody import page
from test_seed_work_items import GRAPH, ID, rows
import seed_change_custody as custody
import seed_eligibility as eligibility
import seed_work_item_sync as sync
import seed_work_items as nw
import sync_work_items as driver


def envelope(title='Title', body='Body', version=1):
    return {'version': version, 'description': json.dumps({'title': title, 'description': body})}


def body_of(size):
    """A body whose {title, body} state serializes to exactly `size` bytes."""
    return 'é' + 'x' * (size - 2 - len(json.dumps({'title': 'T', 'body': ''}).encode()))


class Store(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / 'eligibility'
        self.hook = eligibility.Counters(self.directory)

    def counts(self):
        """Nonzero counters only."""
        value = eligibility.read_state(self.directory / 'counters.json')
        return {k: v for k, v in value['counts'].items() if v}

    def files(self):
        return {p.name: p.read_bytes() for p in self.directory.iterdir()}


class Counting(Store):
    def test_create_edit_replay_and_status_only_change(self):
        self.hook.observe('demo-a', envelope())
        self.assertEqual(self.counts(), {'created': 1, 'eligible': 1})
        self.hook.observe('demo-a', envelope())             # replay
        self.hook.observe('demo-a', envelope(version=2))    # status-only edit
        self.assertEqual(self.counts(), {'created': 1, 'eligible': 1, 'unchanged': 2})
        self.hook.observe('demo-a', envelope(body='New', version=3))
        self.hook.observe('demo-a', envelope(title='New', version=4))
        self.assertEqual(self.counts(), {'created': 1, 'text_changed': 2, 'eligible': 3, 'unchanged': 2})
        self.hook.observe('demo-a', envelope(version=5))    # back to text already counted
        self.assertEqual(self.counts()['unchanged'], 3)

    def test_same_text_on_another_item_counts_separately(self):
        for item in ('demo-a', 'demo-b'):
            self.hook.observe(item, envelope())
        self.assertEqual(self.counts(), {'created': 2, 'eligible': 2})

    def test_first_sighting_above_version_one_is_only_a_baseline(self):
        self.hook.observe('demo-a', envelope(version=7))
        self.assertEqual(self.counts(), {'baseline': 1})
        self.hook.observe('demo-a', envelope(body='Edited', version=8))
        self.assertEqual(self.counts(), {'baseline': 1, 'text_changed': 1, 'eligible': 1})

    def test_normalized_digest(self):
        base = eligibility.text_digest('Caf\u00e9', 'one\ntwo')
        for title, body in (('Cafe\u0301', 'one\ntwo'), ('Caf\u00e9', 'one\r\ntwo'),
                            ('Caf\u00e9', 'one\rtwo'), ('Caf\u00e9 ', 'one  \ntwo\t\n')):
            self.assertEqual(eligibility.text_digest(title, body), base)
        for title, body in (('Caf\u00e9', 'one two'), ('Caf\u00e9', ' one\ntwo'), ('cafe', 'one\ntwo'),
                            ('Caf\u00e9\none', 'two')):
            self.assertNotEqual(eligibility.text_digest(title, body), base)

    def test_blank_title_is_never_eligible(self):
        self.hook.observe('demo-a', envelope(title=' \n'))
        self.hook.observe('demo-b', envelope(body=''))
        self.assertEqual(self.counts(), {'created': 2, 'blank': 1, 'eligible': 1})

    def test_text_boundary_is_2048_and_matches_the_classifier(self):
        import seed_schedule
        for size, name in ((2048, 'eligible'), (2049, 'oversized')):
            with self.subTest(size=size):
                body = body_of(size)
                self.assertEqual(len(json.dumps({'title': 'T', 'body': body}, ensure_ascii=False).encode()), size)
                self.assertEqual(eligibility.text_class('T', body), name)
                if name == 'eligible':
                    self.assertEqual(seed_schedule.request('T', body)['state']['body'], body)
                else:
                    with self.assertRaises(ValueError):
                        seed_schedule.request('T', body)
        self.assertEqual(eligibility.text_class('T', '\u00e9' * 1024), 'oversized')  # bytes, not characters

    def test_oversized_replays_skip_all_item_state(self):
        with mock.patch.object(eligibility, 'text_digest') as digest, \
                mock.patch.object(self.hook, '_item_path') as path:
            for title in ('T', 'T', ' '):
                self.hook.observe('demo-a', envelope(title, body_of(2049), version=2))
            digest.assert_not_called()
            path.assert_not_called()
        self.assertEqual(self.counts(), {'oversized': 3})
        self.assertEqual(set(self.files()), {'counters.json'})


class StateFiles(Store):
    def test_file_boundary_writes_2048_and_refuses_2049_whole(self):
        self.directory.mkdir()
        path = self.directory / 'x.json'
        frame = len(json.dumps({'v': ''}, separators=(',', ':')))
        eligibility.write_state(path, {'v': 'x' * (2048 - frame)})
        self.assertEqual(path.stat().st_size, 2048)
        before = self.files()
        with self.assertRaises(eligibility.OverLimit):
            eligibility.write_state(path, {'v': 'x' * (2049 - frame)})
        self.assertEqual(self.files(), before)  # neither truncated nor left partial

    def test_full_item_state_is_kept_and_counted_over_limit(self):
        for n in range(60):
            self.hook.observe('demo-a', envelope(body=str(n), version=n + 1))
        counts = self.counts()
        stored = eligibility.read_state(self.hook._item_path('demo-a'))['digests']
        self.assertEqual(counts['created'] + counts['text_changed'], len(stored))
        self.assertEqual(counts['over_limit'], 60 - len(stored))
        self.assertGreater(counts['over_limit'], 0)
        self.assertEqual(stored, [eligibility.text_digest('Title', str(n)) for n in range(len(stored))])

    def test_modes_sizes_and_no_text_or_item_id(self):
        previous = os.umask(0)
        self.addCleanup(os.umask, previous)
        self.hook.observe('demo-secret-id', envelope('secret-title', 'secret-body'))
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        self.assertEqual(len(self.files()), 2)
        for path in self.directory.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertLessEqual(path.stat().st_size, 2048)
            self.assertNotIn('secret', path.name + path.read_text())

    def test_errors_are_counted_and_logged_without_text(self):
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            self.hook.observe('demo-a', {'version': 1, 'description': 'secret-not-json'})
            self.hook.observe('demo-b', envelope())
            damaged = self.hook._item_path('demo-b')
            damaged.write_text('secret-damaged')
            self.hook.observe('demo-b', envelope(body='secret-new'))
        self.assertEqual(self.counts(), {'created': 1, 'eligible': 1, 'hook_error': 2})
        self.assertEqual(damaged.read_text(), 'secret-damaged')  # kept, never reset
        self.assertEqual(log.getvalue(), 'seed-eligibility: JSONDecodeError\n' * 2)

    def test_damaged_or_unwritable_counters_never_raise_or_reset(self):
        self.directory.mkdir()
        (self.directory / 'counters.json').write_text('{}')
        with contextlib.redirect_stderr(io.StringIO()) as log:
            self.hook.observe('demo-a', envelope())
            eligibility.Counters(self.directory / 'counters.json').observe('demo-a', envelope())
        self.assertEqual((self.directory / 'counters.json').read_text(), '{}')
        self.assertEqual(log.getvalue(), 'seed-eligibility: ValueError\nseed-eligibility: FileExistsError\n')


class Delivery(Store):
    """The real tick, journal and delivery against the existing offline fixture."""
    post = fixture.Tick.post

    def setUp(self):
        super().setUp()
        fixture.Tick.setUp(self)
        self.addCleanup(lambda: fixture.Tick.tearDown(self))

    def tick(self, hook=None, post=None, **changes):
        calls = []
        def recorded(endpoint, body, **kwargs):
            calls.append((endpoint, body))
            return (post or self.post)(endpoint, body, **kwargs)
        with mock.patch.object(fixture, 'rows', return_value=rows(**changes)):
            receipt = sync.tick(self.reader, self.j, recorded, changes=None, plane='urn:private:knowledge',
                                actor='fixture', clock=lambda: 0.0, acknowledged=hook)
        return receipt, calls, self.j.db.execute('SELECT id,tx,body,effect_tx FROM pending').fetchall(), \
            self.j.db.execute('SELECT * FROM verified').fetchall()

    def fresh(self):
        fixture.Tick.tearDown(self)
        fixture.Tick.setUp(self)

    def version(self, number):
        return {nw.SCHEMA + 'version': {'value': str(number), 'datatype': 'xsd:integer'}}

    def test_create_status_and_text_edits_through_the_final_ack(self):
        for tx, number, changes in ((10, 1, {}), (11, 1, {}), (12, 2, {nw.SEEDS + 'status': 'open'}),
                                    (13, 3, {nw.SCHEMA + 'description': 'Edited body'})):
            self.j.retain(page(tx))
            self.assertEqual(self.tick(self.hook.observe, **self.version(number), **changes)[0]['verified'], 1)
        self.assertEqual(self.counts(), {'created': 1, 'text_changed': 1, 'eligible': 2, 'unchanged': 2})

    def test_lost_response_counts_once_at_the_stored_readback_ack(self):
        self.j.retain(page())
        self.drop = True  # committed, response lost
        self.assertEqual(self.tick(self.hook.observe, **self.version(1))[0]['status'], 'UNKNOWN')
        self.assertFalse(self.directory.exists())  # written but not acknowledged: not counted
        receipt = self.tick(self.hook.observe, **self.version(1))[0]
        self.assertEqual((receipt['verified'], receipt['envelope_witness']['branch']), (1, 'stored-readback'))
        self.assertEqual((self.counts(), self.writes), ({'created': 1, 'eligible': 1}, 1))

    def check_ack_boundary(self, lost_response):
        for tx, size in enumerate((2049, 2048, 2049, 2048), start=10):
            self.j.retain(page(tx))
            changes = {nw.SCHEMA + 'name': 'T', nw.RDFS + 'label': 'T',
                       nw.SCHEMA + 'description': body_of(size), **self.version(1)}
            self.drop = lost_response
            if lost_response:
                self.assertEqual(self.tick(self.hook.observe, **changes)[0]['status'], 'UNKNOWN')
            receipt = self.tick(self.hook.observe, **changes)[0]
            self.assertEqual(receipt['verified'], 1)
            if lost_response:
                self.assertEqual(receipt['envelope_witness']['branch'], 'stored-readback')
            files = self.files()
            del files['counters.json']
            if tx == 10:
                self.assertEqual(files, {})
                self.assertEqual(self.counts(), {'oversized': 1})
            elif tx == 11:
                self.assertEqual(len(files), 1)
                saved = files
            else:
                self.assertEqual(files, saved)
        self.assertEqual(self.counts(), {'oversized': 2, 'created': 1, 'eligible': 1, 'unchanged': 1})

    def test_final_ack_byte_boundary(self):
        self.check_ack_boundary(False)

    def test_stored_readback_byte_boundary(self):
        self.check_ack_boundary(True)

    def test_disabled_enabled_and_failing_hooks_deliver_identically(self):
        def broken(*_):
            raise RuntimeError('secret-text')
        for lost in (False, True):
            outcomes = []
            for hook in (None, self.hook.observe, broken):
                self.fresh()
                self.j.retain(page())
                if lost:
                    self.drop = True
                    self.assertEqual(self.tick(hook)[0]['status'], 'UNKNOWN')
                outcomes.append(self.tick(hook))
            with self.subTest(lost=lost):
                self.assertEqual(outcomes[0][0]['status'], 'OK')
                self.assertEqual(outcomes[0][2:], ([], [(ID, 3)]))
                self.assertEqual(outcomes[1], outcomes[0])
                self.assertEqual(outcomes[2], outcomes[0])

    def test_hook_runs_only_after_the_ack_is_committed(self):
        self.j.retain(page())
        seen = []
        self.tick(lambda item, _: seen.append((item, self.j.next(), self.j.db.in_transaction)))
        self.assertEqual(seen, [(ID, None, False)])

    def test_unacknowledged_delivery_is_not_counted(self):
        self.j.retain(page())
        with mock.patch.object(self.j, 'acknowledge', side_effect=custody.CustodyUnknown('refused')):
            self.assertEqual(self.tick(self.hook.observe)[0]['status'], 'UNKNOWN')
        self.assertFalse(self.directory.exists())

    def test_move_is_not_counted(self):
        self.calls = []
        moved.Moved.retain(self)
        receipt = self.tick(self.hook.observe, post=moved.Moved.serve(self))[0]
        self.assertEqual((receipt['status'], receipt['moved_verified']), ('OK', 1))
        self.assertFalse(self.directory.exists())

    def archive(self, projected):
        def post(endpoint, body, **_):
            if endpoint == '/knot':
                return self.post(endpoint, body)
            query = body['query']
            if 'BIND(' in query:
                return {'rows': moved.closed_rows() if 'seeds-archive' in query else [], 'truncated': False}
            if 'seeds-archive' in query:
                return {'result': True, 'truncated': False}
            if query.startswith('ASK') and '?p ?o' in query:
                return {'result': projected, 'truncated': False}
            return self.post(endpoint, body)
        return post

    def test_archive_drop_is_not_counted_and_archive_delivery_is_a_baseline(self):
        self.j.retain(page())
        self.assertEqual(self.tick(self.hook.observe, post=self.archive(False))[0]['archived'], 1)
        self.assertFalse(self.directory.exists())
        self.fresh()
        self.j.retain(page())
        self.assertEqual(self.tick(self.hook.observe, post=self.archive(True))[0]['verified'], 1)
        self.assertEqual(self.counts(), {'baseline': 1})


class Backfill(unittest.TestCase):
    setUp = backfill.Backfill.setUp
    tearDown = backfill.Backfill.tearDown
    post = backfill.Backfill.post
    tick = backfill.Backfill.tick

    def test_backfill_never_calls_a_hook(self):
        with mock.patch.object(sync, 'notify') as notify:
            self.tick()
        self.assertTrue(self.effects)
        self.assertTrue(notify.call_args_list)
        self.assertEqual({call.args[0] for call in notify.call_args_list}, {None})


class Switch(unittest.TestCase):
    def test_off_unless_the_flag_is_given(self):
        self.assertIsNone(driver.eligibility_hook(argparse.Namespace()))
        self.assertIsNone(driver.eligibility_hook(argparse.Namespace(eligibility_state=None)))
        hook = driver.eligibility_hook(argparse.Namespace(eligibility_state=Path('/nonexistent')))
        self.assertIsInstance(hook.__self__, eligibility.Counters)

    def test_flag_reaches_both_native_modes_and_refuses_others(self):
        base = ['sync', '--state', 's.sqlite3', '--actor', 'a', '--source', 'urn:x', '--eligibility-state', 'd']
        native = base + ['--native-authority-stdin']
        with mock.patch('seed_work_item_stream.run', return_value=0) as run, \
                mock.patch.object(sys, 'argv', native + ['--native-stream', '--stream-identity', 'i']):
            driver.main()
        with mock.patch.object(driver, 'native_main', return_value=0) as finite, \
                mock.patch.object(sys, 'argv', native):
            driver.main()
        for called in (run, finite):
            self.assertEqual(called.call_args.args[0].eligibility_state, Path('d'))
        for argv in (base + ['--db', 'x'],
                     native + ['--bind-stream-source', '--stream-identity', 'i', '--expected-stream-cursor', '1']):
            with mock.patch.object(sys, 'argv', argv), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                driver.main()

    def test_module_loads_no_model_client(self):
        import subprocess
        scripts = Path(eligibility.__file__).parent
        code = 'import sys, seed_eligibility; print(sorted({"jev", "seed_schedule", "urllib.request"} & set(sys.modules)))'
        done = subprocess.run([sys.executable, '-c', code], cwd=scripts, capture_output=True, text=True, check=True)
        self.assertEqual(done.stdout.strip(), '[]')


if __name__ == '__main__':
    unittest.main()
