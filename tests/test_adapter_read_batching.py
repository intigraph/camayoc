"""Offline request counting with the real adapter cap and unchanged verdict oracle."""
import unittest
import contextlib
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from unittest.mock import patch

import blocked_by as bb
import change_adapter as ca
import planes
from test_blocked_by import Store, item
from test_review_due import Store as ReviewStore
from test_change_adapter import NOW
from test_seed_blocked_by import BoardStore, D, W


class CountingStore:
    def __init__(self, store):
        self.store, self.calls = store, []

    def post(self, endpoint, body):
        planes._charge(endpoint)
        self.calls.append(body)
        return self.store.post(endpoint, body)


def sequential(post, jobs):
    """Independent pre-batching implementation, sharing only the existing cache."""
    return [job(post) for job in jobs]


class ReadBatching(unittest.TestCase):
    def fixture(self, kind, count=32):
        names = [f"work-{i}" for i in range(count)]
        triples = []
        for i, name in enumerate(names):
            if kind == "review":
                triples += [(name, "reviewAfter", '"2026-09-01"'),
                            (name, "ownedBy", "owner")]
            else:
                dep = f"dependency-{i}"
                triples += item(name, "open") + item(dep, "closed")
                triples += [(name, "blockedOn", dep)]
        return names, (ReviewStore(triples) if kind == "review" else Store(triples))

    def test_same_batch_exhausts_cap_before_and_has_identical_verdicts_after(self):
        for kind in ("review", "blocked"):
            with self.subTest(kind=kind):
                names, store = self.fixture(kind)
                request = {"now": NOW, "items": names, "budget": {"max_requests": 40}}
                before = CountingStore(store)
                with patch.object(bb, "batched", sequential):
                    with self.assertRaises(planes.RequestBudgetExceeded):
                        ca.run(kind, request, before.post)
                    self.assertEqual(len(before.calls), 40)
                    oracle = ca.run(kind, {"now": NOW, "items": names}, before.post)
                after = CountingStore(store)
                result = ca.run(kind, request, after.post)
                self.assertEqual(result["records"], oracle["records"])
                self.assertEqual(result["next_checks"], oracle["next_checks"])
                self.assertEqual(len(result["records"]), len(names))
                self.assertEqual(result["cost"]["quipu_requests"], len(after.calls))
                self.assertLessEqual(len(after.calls), 40)
                self.assertTrue(all(r["verdict"] != "UNKNOWN" for r in result["records"]))
                print(f"{kind}: sequential={oracle['cost']['quipu_requests']}; "
                      f"batched={len(after.calls)}; cap=40; items={len(names)}")

    def seed_fanout(self, count):
        store = BoardStore("closed")
        for i in range(1, count):
            target = f"{D}-{i:03}"
            store.triples.update([
                (W, "q:blockedOn", target),
                (target, "a", bb.SCHEMA + "Action"),
                (target, bb.SEED_STATUS, "closed"),
                (target, bb.SCHEMA + "dateModified", f"2026-10-08T00:{i // 60:02}:{i % 60:02}Z"),
            ])
        return store

    def test_seed_fanout_matches_all_sequential_evidence(self):
        for count, status, verdict in ((9, "closed", "UNBLOCKED"), (10, "closed", "UNBLOCKED"),
                                       (64, "closed", "UNBLOCKED"), (32, "open", "BLOCKED"),
                                       (32, None, "UNKNOWN")):
            with self.subTest(count=count, status=status):
                store = self.seed_fanout(count)
                last = f"{D}-{count - 1:03}"
                store.triples.remove((last, bb.SEED_STATUS, "closed"))
                if status:
                    store.triples.add((last, bb.SEED_STATUS, status))
                request = {"now": NOW, "items": [W]}
                with patch.object(bb, "batched", sequential):
                    oracle = ca.run("blocked", request, store.post)
                counting = CountingStore(store)
                result = ca.run("blocked", {**request, "budget": {"max_requests": 40}}, counting.post)
                self.assertEqual(result["records"], oracle["records"])
                self.assertEqual(result["next_checks"], oracle["next_checks"])
                record, = result["records"]
                self.assertEqual(record["verdict"], verdict)
                self.assertEqual(len(record["blockers"]), count)
                self.assertEqual(result["cost"]["quipu_requests"], len(counting.calls))
                self.assertLess(len(counting.calls), 40)
                for body in counting.calls:
                    self.assertLessEqual(len(bb.BatchReads.parts(body)[1]), bb.BatchReads.MAX_BRANCHES)

    def test_seed_fanout_refuses_incomplete_late_batch_and_over_budget(self):
        request = {"now": NOW, "items": [W], "budget": {"max_requests": 40}}
        store = self.seed_fanout(32)

        def partial(endpoint, body):
            result = store.post(endpoint, body)
            if body.get("graph") == store.graph and f"<{D}-031>" in body["query"]:
                result["truncated"] = True
            return result

        with self.assertRaises(ValueError):
            ca.run("blocked", request, partial)
        counting = CountingStore(self.seed_fanout(150))
        with self.assertRaises(planes.RequestBudgetExceeded):
            ca.run("blocked", request, counting.post)
        self.assertEqual(len(counting.calls), 40)

    def test_mixed_review_ages_and_histories_fit_the_cap(self):
        names, store = self.fixture("review")
        for i, name in enumerate(names):
            store.t.extend([(name, "maxAge", "P1D"), (f"verification-{i}", "verifies", name),
                            (f"verification-{i}", "verifiedAt", '"2026-09-01"'),
                            (name, "idleLimit", "P1D"), (name, "observes", f"activity-{i}"),
                            (f"activity-{i}", "observedAt", '"2026-09-02"'),
                            (f"activity-{i}", "observedStatus", '"open"')])
        with patch.object(bb, "batched", sequential):
            oracle = ca.run("review", {"now": NOW, "items": names}, CountingStore(store).post)
        result = ca.run("review", {"now": NOW, "items": names,
                                  "budget": {"max_requests": 40}}, CountingStore(store).post)
        self.assertEqual(result["records"], oracle["records"])
        self.assertLessEqual(result["cost"]["quipu_requests"], 40)

    def test_command_protocol_exits_three_on_exhaustion_and_zero_after_batching(self):
        for kind in ("review", "blocked"):
            names, store = self.fixture(kind)
            request = {"now": NOW, "items": names, "budget": {"max_requests": 40}}
            for legacy in (True, False):
                counting, stdout, stderr = CountingStore(store), io.StringIO(), io.StringIO()
                batcher = sequential if legacy else bb.batched
                with patch.object(bb, "batched", batcher), patch.object(planes, "_post", side_effect=lambda e, b, **kw: counting.post(e, b)), patch.object(ca.time, "sleep"), patch.object(ca.sys, "stdin", io.StringIO(json.dumps(request))), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = ca.main(kind)
                self.assertEqual(code, 3 if legacy else 0)
                if legacy:
                    self.assertEqual(stdout.getvalue(), "")
                    self.assertIn("request budget exhausted", stderr.getvalue())
                else:
                    self.assertEqual(len(json.loads(stdout.getvalue())["records"]), 32)

    def test_truncated_or_missing_rows_never_become_negative_evidence(self):
        for response in ({"rows": [], "truncated": True}, {"error": "unavailable"}):
            with self.subTest(response=response):
                with self.assertRaises(ValueError):
                    bb.batched(lambda *args: response,
                               [lambda reads: bb.select(reads, f"SELECT ?v WHERE {{ <{bb.A}x> <{bb.A}maxAge> ?v }}")])

    def test_graphs_are_isolated_and_next_call_reads_again(self):
        query = f"SELECT ?v WHERE {{ <{bb.A}x> <{bb.A}maxAge> ?v }}"
        calls = []
        def post(endpoint, body):
            calls.append(body)
            variable = bb.BatchReads.parts(body)[0][0][1:]
            return {"rows": [{variable: body.get("graph", "default")}], "truncated": False}
        for _ in range(2):
            result = bb.batched(post, [lambda reads: bb.select(reads, query)])[0]
            self.assertEqual({r["v"] for r in result}, {g or "default" for g in bb.graphs()})
        self.assertEqual(len(calls), 2 * len(bb.graphs()))

    def test_large_batch_splits_at_branch_limit(self):
        names, store = self.fixture("review", count=140)
        counting = CountingStore(store)
        result = ca.run("review", {"now": NOW, "items": names}, counting.post)
        self.assertEqual(len(result["records"]), 140)
        for body in counting.calls:
            parts = bb.BatchReads.parts(body)
            if parts:
                self.assertLessEqual(len(parts[1]), bb.BatchReads.MAX_BRANCHES)


if __name__ == "__main__":
    unittest.main()
