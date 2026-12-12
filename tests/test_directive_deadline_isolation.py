"""One Directive's unreadable deadline is a per-item UNKNOWN, not a failed batch."""
import datetime as dt
import io
import json
import unittest
from unittest.mock import patch

from test_directive_edges import board, jev_answering, NOW, A
import change_adapter as ca
import directive_deadline as dd
import directive_edges as de


def row(when):
    return {'due': when if isinstance(when, str) else when.isoformat(), 'datatype': dd.XSD_DATETIME}


def post_with(deadlines):
    """deadlines: {entity: (root_rows, declared_rows)}; others have none."""
    base = board()
    for entity in deadlines:
        base.add(A + entity, "a", A + "Directive")
    def post(endpoint, body):
        q = body.get('query', '')
        if 'traceabilityDueAt' in q:
            for entity, (root, declared) in deadlines.items():
                if f'<{A}{entity}>' in q:
                    return {'rows': root if body.get('graph') in (None, dd.ROOT_GRAPH) else declared}
            return {'rows': []}
        return base(endpoint, body)
    return post


class Isolation(unittest.TestCase):
    def test_conflict_is_quarantined_in_both_views_and_rest_is_judged(self):
        post = post_with({'new': ([row(NOW)], [row(NOW + dt.timedelta(days=1))])})
        for kind, good in (('directive', de.TRACED), ('directive-lapse', de.NOT_LAPSED)):
            with self.subTest(kind=kind):
                out = ca._directive(kind, post, {'items': ['new', 'old']}, NOW, NOW.timestamp())
                by = {r['entity']: r for r in out['records']}
                self.assertEqual(set(by), {'new', 'old'})
                self.assertEqual(by['new']['verdict'], 'UNKNOWN')
                self.assertIsNone(by['new']['event_id'])
                self.assertEqual(by['new']['quarantine'], 'deadline-unknown')
                self.assertIn('conflicting traceability deadlines', by['new']['evidence'])
                self.assertIn('new', by['new']['evidence'])
                self.assertIn(NOW.isoformat(), by['new']['evidence'])
                self.assertIn((NOW + dt.timedelta(days=1)).isoformat(), by['new']['evidence'])
                self.assertEqual(by['old']['verdict'], good)
                self.assertEqual(out['quarantined_count'], 1)
                self.assertIsNone(out['next_checks']['new'])

    def test_mixed_batch_cli_exits_zero_and_names_quarantine(self):
        post = post_with({'new': ([row(NOW)], [row(NOW + dt.timedelta(days=1))])})
        for kind in ('directive', 'directive-lapse'):
            output = io.StringIO()
            request = {'items': ['new', 'old'], 'now': NOW.timestamp()}
            with self.subTest(kind=kind), patch('sys.stdin', io.StringIO(json.dumps(request))), \
                    patch('sys.stdout', output), patch.object(ca.planes, '_post', side_effect=lambda ep, body, **kw: post(ep, body)), \
                    patch.object(ca.time, 'sleep'):
                self.assertEqual(ca.main(kind), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result['quarantined_count'], 1)
            by = {r['entity']: r for r in result['records']}
            self.assertEqual(by['new']['verdict'], 'UNKNOWN')
            self.assertNotEqual(by['old']['verdict'], 'UNKNOWN')

    def test_real_lapse_still_lapses(self):
        post = post_with({'new': ([row(NOW - dt.timedelta(days=1))], [])})
        out = ca._directive('directive-lapse', post, {'items': ['new']}, NOW, NOW.timestamp())
        self.assertEqual(out['records'][0]['verdict'], de.LAPSED)
        self.assertTrue(out['records'][0]['event_id'])
        self.assertEqual(out['quarantined_count'], 0)

    def test_conflict_does_not_suppress_another_directives_lapse(self):
        post = post_with({
            'new': ([row(NOW)], [row(NOW + dt.timedelta(days=1))]),
            'overdue': ([row(NOW - dt.timedelta(days=1))], []),
        })
        out = ca._directive('directive-lapse', post, {'items': ['new', 'overdue']},
                            NOW, NOW.timestamp())
        by = {r['entity']: r for r in out['records']}
        self.assertEqual(out['quarantined_count'], 1)
        self.assertEqual(by['new']['verdict'], 'UNKNOWN')
        self.assertIsNone(by['new']['due_at'])
        self.assertIsNone(by['new']['event_id'])
        self.assertEqual(by['overdue']['verdict'], de.LAPSED)
        self.assertTrue(by['overdue']['event_id'])

    def test_unreadable_lapse_event_is_stable_and_distinct(self):
        post = post_with({'new': ([row(NOW)], [row(NOW + dt.timedelta(days=1))])})
        a = de.judge(post, 'new', NOW, isolate_deadline=True)
        b = de.judge(post, 'new', NOW + dt.timedelta(hours=1), isolate_deadline=True)
        self.assertEqual(a['lapse_event_id'], b['lapse_event_id'])
        self.assertNotEqual(a['lapse_event_id'], de.event_id(f"new\0{a['verdict']}\0unanchored"))

    def test_full_run_survives_a_conflicting_item(self):
        post = post_with({'new': ([row(NOW), row(NOW + dt.timedelta(days=1))], [])})
        for kind in ('directive', 'directive-lapse'):
            with self.subTest(kind=kind):
                out = ca._directive(kind, post, {'full': True}, NOW, NOW.timestamp())
                by = {r['entity']: r for r in out['records']}
                self.assertIn('new', by)
                self.assertIn('deadline UNKNOWN', by['new']['evidence'])
                self.assertEqual(by['new']['verdict'], 'UNKNOWN')
                self.assertEqual(out['quarantined_count'], 1)

    def test_one_instant_spelled_twice_is_not_a_conflict(self):
        post = post_with({'new': ([row('2026-10-08T00:00:00Z')], [row('2026-10-08T00:00:00+00:00')])})
        r = de.judge(post, 'new', NOW)
        self.assertTrue(r['explicit_deadline'])
        self.assertEqual(r['lapse'], de.NOT_LAPSED)

    def test_judge_itself_still_refuses_a_conflict(self):
        post = post_with({'new': ([row(NOW)], [row(NOW + dt.timedelta(days=1))])})
        with self.assertRaises(dd.DeadlineUnknown):
            de.judge(post, 'new', NOW)

    def test_proposer_does_not_raise_on_the_isolated_item(self):
        # A proposal queued before the conflict surfaced can still reach
        # propose(). It must finish without retrying the event forever.
        post = post_with({'new': ([row(NOW)], [row(NOW + dt.timedelta(days=1))])})
        self.assertEqual(de.judge(post, 'new', NOW, isolate_deadline=True)['verdict'], de.UNTRACED)
        client, calls = jev_answering('policy_measurement-needs-a-control', 0.9)
        writes = []
        p = de.plan(post, client, 'new', NOW)
        out = de.propose(post, lambda *a: writes.append(a), client,
                         {'item': 'new', 'event_id': de.event_id('new')}, NOW)
        for r in (p, out):
            self.assertEqual(r['outcome'], 'needs-ruling')
            self.assertEqual(r['verdict'], de.UNTRACED)
            self.assertIn('conflicting traceability deadlines', r['why'])
        self.assertEqual(calls, [], 'no Jev call for an unreadable deadline')
        self.assertEqual(writes, [], 'nothing written')

    def test_proposer_noops_a_traced_item_with_an_unreadable_deadline(self):
        post = post_with({'old': ([row(NOW)], [row(NOW + dt.timedelta(days=1))])})
        client, calls = jev_answering('policy_measurement-needs-a-control', 0.9)
        out = de.plan(post, client, 'old', NOW)
        self.assertEqual((out['outcome'], out['verdict']), ('noop', de.TRACED))
        self.assertEqual(calls, [])

    def test_failed_read_still_fails_the_batch(self):
        base = board()
        def post(endpoint, body):
            if 'traceabilityDueAt' in body.get('query', ''):
                raise ConnectionError('store unreachable')
            return base(endpoint, body)
        with self.assertRaises(ConnectionError):
            ca._directive('directive', post, {'items': ['new']}, NOW, NOW.timestamp())


if __name__ == '__main__':
    unittest.main()
