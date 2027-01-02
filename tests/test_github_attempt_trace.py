"""Offline synthetic delivery histories. No receiver, credentials or store."""

import contextlib
import io
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import github_ingress as gi


def pushes(count=1):
    spool = gi.Spool(":memory:")
    for i in range(count):
        payload = {"repository": {"node_id": "R_fixture", "full_name": "fixture/project",
                                  "pushed_at": 1700000000},
                   "ref": f"refs/heads/example-{i}", "before": "a" * 40, "after": "b" * 40}
        spool.add(f"private-delivery-{i}", "push", payload, now=0)
    return spool


class AttemptTests(unittest.TestCase):
    def test_refused_parent_and_isolated_children(self):
        trace = gi.AttemptTrace()
        writer = Mock(batch=True, side_effect=[gi.EpisodeRefused("batch"),
                                               gi.EpisodeRefused("first"), None])
        spool = pushes(2)
        self.assertEqual({"refused": 1, "written": 1},
                         gi.drain_once(spool, actor="test", writer=writer, now=1, trace=trace))
        a, b, first, second = trace.snapshot()
        self.assertNotEqual(a.delivery, b.delivery)
        self.assertEqual([a.delivery, b.delivery], [first.delivery, second.delivery])
        self.assertEqual([(1, None, "refused", "split")] * 2 +
                         [(2, 1, "refused", "quarantined"), (3, 1, "written", "written")],
                         [row[1:] for row in trace.snapshot()])
        self.assertEqual({"quarantined": 1, "written": 1}, spool.counts())

    def test_retry_schedule_requests_and_results_match_default(self):
        def replay(**options):
            spool = pushes()
            history = []
            writer = Mock(batch=True, side_effect=[TimeoutError("private-error"), None])
            for now in (1, 5, 6):
                out = gi.drain_once(spool, actor="test", writer=writer, now=now, **options)
                history.append((out, spool.conn.execute(
                    "SELECT state, attempts, next_at FROM deliveries").fetchone()))
            return history, writer.call_args_list

        trace = gi.AttemptTrace()
        baseline = replay()
        self.assertEqual(baseline, replay(trace=trace))
        self.assertEqual([{"retry": 1}, {}, {"written": 1}], [out for out, _ in baseline[0]])
        failed, written = trace.snapshot()
        self.assertEqual(failed.delivery, written.delivery)
        self.assertEqual((1, None, "failed", "retry"), failed[1:])
        self.assertEqual((2, None, "written", "written"), written[1:])
        with patch.object(trace, "_record", side_effect=RuntimeError):
            self.assertEqual(baseline, replay(trace=trace))

    def test_uncertain_batch_reconciles_without_another_writer_call(self):
        def lost(body):
            raise gi.EpisodeUncertain("private-error", body)

        spool, trace = pushes(2), gi.AttemptTrace()
        writer = Mock(batch=True, side_effect=lost)
        writer.confirmed.return_value = True
        self.assertEqual({"retry": 2}, gi.drain_once(spool, actor="test", writer=writer,
                                                     now=1, trace=trace))
        for now in (6, 7):
            gi.drain_once(spool, actor="test", writer=writer, now=now, trace=trace)
        writer.assert_called_once()
        self.assertEqual({"written": 2}, spool.counts())
        rows = trace.snapshot()
        self.assertEqual([(1, None, "uncertain", "retry")] * 2 +
                         [(None, None, "reconcile", "written")] * 2, [r[1:] for r in rows])
        self.assertCountEqual([r.delivery for r in rows[:2]], [r.delivery for r in rows[2:]])

    def test_lost_response_then_incomplete_lookup_then_resend(self):
        import planes

        def replay(**options):
            spool = pushes()
            sends, reads = [], []

            def post(path, body, **kwargs):
                if path == "/episode":
                    sends.append(body)
                    if len(sends) == 1:
                        error = planes.PlaneError("private-error")
                        error.transport = "timeout"
                        raise error
                if path == "/query" and not body["query"].startswith("ASK"):
                    reads.append(body)
                    return {"rows": [], "truncated": len(reads) == 1}
                return {}

            with patch.object(planes, "_post", side_effect=post) as transport:
                writer = gi.Writer()
                writer.index_prs = False
                outcomes = [gi.drain_once(spool, actor="test", writer=writer, now=now, **options)
                            for now in (1, 6, 16)]
            self.assertEqual([{"retry": 1}, {"retry": 1}, {"written": 1}], outcomes)
            self.assertEqual(2, len(reads))
            self.assertEqual(2, len(sends))
            self.assertEqual(sends[0], sends[1])
            return transport.call_args_list

        trace = gi.AttemptTrace()
        self.assertEqual(replay(), replay(trace=trace))
        self.assertEqual([(1, None, "uncertain", "retry"), (None, None, "reconcile", "retry"),
                          (2, None, "written", "written")], [r[1:] for r in trace.snapshot()])
        self.assertEqual(1, len({r.delivery for r in trace.snapshot()}))

    def test_split_requests_logs_and_reasons_match_default(self):
        import planes

        class Accepted(io.BytesIO):
            status = 200

        def replay(child_timeout, **options):
            spool, sent, closed = pushes(2), [], []
            parent = urllib.error.HTTPError("http://fixture.invalid/episode", 400, "private-error",
                                            {}, io.BytesIO(b"private-error"))

            def urlopen(request, timeout=None):
                episodes = sum(url.endswith("/episode") for url, *_ in sent)
                sent.append((request.full_url, request.data, timeout))
                if request.full_url.endswith("/episode"):
                    if not episodes:
                        raise parent
                    closed.append(parent.closed)
                    if child_timeout:
                        raise TimeoutError("private-error")
                return Accepted(b"{}")

            stderr = io.StringIO()
            with patch.object(planes, "auth_token", return_value=None), \
                    patch.object(planes.urllib.request, "urlopen", urlopen), \
                    patch.object(planes.quipu_auth, "write_destination",
                                 return_value=("http://fixture.invalid", {"Authorization": "Bearer test"})), \
                    patch.object(gi.time, "perf_counter", return_value=0.0), \
                    contextlib.redirect_stderr(stderr):
                counts = gi.drain_once(spool, actor="test", writer=gi.Writer(), now=1, **options)
            self.assertTrue(closed and all(closed))
            self.assertNotIn("private-", stderr.getvalue())
            rows = spool.conn.execute(
                "SELECT id, state, attempts, next_at, reason FROM deliveries ORDER BY id").fetchall()
            return counts, sent, rows, stderr.getvalue()

        split = [(1, None, "refused", "split")] * 2
        for child_timeout, counts, children in (
                (False, {"written": 2}, [(2, 1, "written", "written"), (3, 1, "written", "written")]),
                (True, {"retry": 1, "stopped": 1, "deferred": 1}, [(2, 1, "uncertain", "retry")])):
            with self.subTest(child_timeout=child_timeout):
                baseline = replay(child_timeout)
                self.assertEqual(counts, baseline[0])
                self.assertEqual(len(children) + 1, baseline[3].count("github-ingress write"))
                trace = gi.AttemptTrace()
                self.assertEqual(baseline, replay(child_timeout, trace=trace))
                self.assertEqual(split + children, [row[1:] for row in trace.snapshot()])
                with patch.object(trace, "_record", side_effect=RuntimeError("private-error")):
                    self.assertEqual(baseline, replay(child_timeout, trace=trace))

    def test_stopped_pass_budget_exhaustion_is_still_pending(self):
        spool, trace = pushes(), gi.AttemptTrace()
        error = TimeoutError("private-error")
        error.transport = "timeout"
        writer = Mock(batch=True, side_effect=error)
        for now in (1, 6, 16):
            result = gi.drain_once(spool, actor="test", writer=writer, now=now, trace=trace)
        self.assertEqual({"retry": 1, "set_aside": 1}, result)
        self.assertEqual([1, 2, 3, None], [r.attempt for r in trace.snapshot()])
        self.assertEqual(["retry"] * 3 + ["pending"], [r.disposition for r in trace.snapshot()])
        self.assertEqual(1, len({r.delivery for r in trace.snapshot()}))
        self.assertEqual(("pending", 3, 16 + gi.SET_ASIDE_SECONDS),
                         spool.conn.execute("SELECT state, attempts, next_at FROM deliveries").fetchone())

    def test_retention_and_privacy(self):
        for invalid in (0, None, gi.MAX_PENDING + 1):
            with self.assertRaises(ValueError):
                gi.AttemptTrace(invalid)
        tokens = []
        for _ in range(2):
            trace = gi.AttemptTrace(1)
            writer = Mock(batch=False, side_effect=ValueError("private-error"))
            gi.drain_once(pushes(2), actor="test", writer=writer, now=1, trace=trace)
            row, = trace.snapshot()
            self.assertRegex(row.delivery, r"^[0-9a-f]{64}$")
            self.assertEqual((2, None, "failed", "retry"), row[1:])
            tokens.append(row.delivery)
        self.assertNotEqual(*tokens)
