"""One blocked item's request floor stays well under chaski's 40-request cap.

chaski measures the cost of a one-item call and refuses to call an adapter
whose one-item cost exceeds its burst (cost_exceeds_cap). Every bound read
fans out to each graph in graphs(), so the floor is rounds x graphs: a native
seed read lazily needed seven rounds. These tests count requests at the
adapter's real choke point with the production graph set (default, observed,
declared, one seeds board) and hold the floor at <= 10, with verdicts equal to
the unbatched evaluator's.
"""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import change_adapter as ca  # noqa: E402
from test_blocked_by import Store, item  # noqa: E402
from test_seed_blocked_by import BOARD, D, W, BoardStore  # noqa: E402

# Other suites re-execute planes into sys.modules; count through the exact
# modules the adapter uses.
bb, planes = ca.bb, ca.planes

NOW = 1791417600
FLOOR = 10
CHANGE = {"entity": D, "attribute": bb.SEED_STATUS, "graph": BOARD}


def cost(store, request):
    sent = []

    def post(endpoint, body):
        planes._charge(endpoint)  # the cap and cost choke point planes._post uses
        sent.append(body)
        return store.post(endpoint, body)
    out = ca.run("blocked", request, post)
    planes.start_request_budget(None)
    assert out["cost"]["quipu_requests"] == len(sent)
    return len(sent), out


class SeedFloor(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"CAMAYOC_BOARD_GRAPHS": BOARD})
        env.start()
        self.addCleanup(env.stop)
        self.assertEqual(len(bb.graphs()), 4)

    def test_one_item_fits_the_floor_with_unchanged_verdicts(self):
        for status, verdict in (("closed", "UNBLOCKED"), ("open", "BLOCKED"), (None, "UNKNOWN")):
            for request in ({"items": [W], "changes": []}, {"items": [], "changes": [CHANGE]}):
                with self.subTest(status=status, request=request):
                    store = BoardStore(status)
                    n, out = cost(store, {"now": NOW, "budget": {"max_requests": FLOOR}, **request})
                    self.assertLessEqual(n, FLOOR)
                    oracle = bb.evaluate(store.post, item=W)
                    self.assertEqual([r for r in out["records"] if r["item"] == W], oracle)
                    self.assertEqual(oracle[0]["verdict"], verdict)

    def test_route_reads_dependents_in_one_round(self):
        n, out = cost(BoardStore("closed"), {"now": NOW, "route": [CHANGE]})
        self.assertEqual(n, len(bb.graphs()))
        self.assertEqual(out["items"], sorted([W, D]))

    def test_floor_fails_without_the_seed_prefetch(self):
        # The gate can fail: reading each seed fact lazily is over the floor.
        with patch.object(bb.BatchReads, "seed_reads", staticmethod(lambda subject: [])):
            n, _ = cost(BoardStore("closed"), {"now": NOW, "items": [W], "changes": []})
        self.assertGreater(n, FLOOR)


def sequential_dependents(post, changes):
    """The routing as it was, one reverse read at a time: the parity oracle."""
    subjects, out = set(), set()
    for change in changes:
        entity = ca.local(change["entity"])
        if entity is None:
            continue
        prop = change.get("attribute", "").rsplit("#", 1)[-1].rsplit("/", 1)[-1]
        if prop in ca.OBS:
            subjects.update(ca.values(post, entity, "observes", reverse=True))
        else:
            subjects.add(entity)
    out.update(subjects)
    for subject in sorted(subjects):
        out.update(ca.values(post, subject, "blockedOn", reverse=True))
        for obs in ca.values(post, subject, "observedBlockedOn", reverse=True):
            out.update(ca.values(post, obs, "observes", reverse=True))
    return sorted(out)


class RouteParity(unittest.TestCase):
    def test_batched_routing_equals_sequential_reads(self):
        triples = item("d", "closed", obs="o-d") + item("e", "open", obs="o-e")
        triples += item("w1", "open") + [("w1", "blockedOn", "d")]
        triples += item("w2", "open", obs="o-w2") + [("o-w2", "observedBlockedOn", "d"),
                                                     ("o-w2", "observedBlockedOn", "e")]
        triples += item("w3", "open") + [("w3", "blockedOn", "e")]
        store = Store(triples)
        changes = [{"entity": bb.A + "o-d", "attribute": bb.A + "observedStatus"},
                   {"entity": bb.A + "e", "attribute": bb.A + "closedAt"},
                   {"entity": bb.A + "o-w2", "attribute": bb.A + "observedAt"},
                   {"entity": "urn:elsewhere", "attribute": bb.A + "closedAt"}]
        expected = sequential_dependents(store.post, changes)
        self.assertEqual(expected, ["d", "e", "w1", "w2", "w3"])
        for subset in (changes, changes[:1], changes[1:2], []):
            with self.subTest(subset=subset):
                self.assertEqual(ca.targets(store.post, "blocked", subset, []),
                                 sequential_dependents(store.post, subset))


if __name__ == "__main__":
    unittest.main()
