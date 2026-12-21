"""Offline regression checks for explicit GitHub named datasets."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

try:
    from pyoxigraph import NamedNode, Quad
except ModuleNotFoundError as exc:
    if exc.name != "pyoxigraph":
        raise
    raise unittest.SkipTest("requires the review dependency group") from exc

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import github_reader_parity as parity


class ReaderParityTests(unittest.TestCase):
    def setUp(self):
        # Resolve the same module as graph_iri's deferred import after discovery.
        self.enterContext(patch("planes.PLANE_NS", "https://example.org/plane/"))
        self.inputs = parity.evidence()
        self.manifest = parity.dataset.build(*self.inputs)
        self.graphs = parity.members(self.manifest)
        prefix, self.bodies = parity.queries()
        self.store = parity.fixture(self.manifest, prefix)

    def compare(self):
        return parity.compare(self.store, self.manifest, *self.inputs)

    def test_complete_ordered_bindings(self):
        results = self.compare()
        self.assertEqual(len(results), 4)
        for name, (before, after) in results.items():
            self.assertEqual(before, after, name)
        ci, = results["default_branch_ci"][1]
        self.assertEqual((ci["workflow"].value, ci["conclusion"].value), ("build", "success"))
        pr, = results["open_pr_states"][1]
        self.assertEqual((pr["pr"].value, pr["head"].value), ("urn:pr:a", "latest"))
        current, = results["pr_current_state_v2"][1]
        self.assertEqual(current["head"], pr["head"])
        self.assertIsNone(current["draft"])
        self.assertEqual([(row["thread"].value, row["last"].value)
                          for row in results["participating_threads"][1]],
                         [("urn:pr:a", "2025-01-04T00:00:00Z"),
                          ("urn:pr:b", "2025-01-03T00:00:00Z")])

    def test_root_would_change_answer(self):
        graphs = list(self.graphs.values()) + [NamedNode(parity.dataset.ROOT)]
        row, = parity.evaluate(self.store, self.bodies["pr_current_state_v2"], graphs)
        self.assertEqual(row["state"].value, "closed")
        row, = self.compare()["pr_current_state_v2"][1]
        self.assertEqual(row["state"].value, "open")

    def test_split_event_global_limit_and_same_graph_join(self):
        a, b = self.graphs["demo/repo0"], self.graphs["demo/repo2"]
        for quad in list(self.store.quads_for_pattern(NamedNode("urn:new"), None, None, a)):
            self.store.remove(quad)
            self.store.add(Quad(quad.subject, quad.predicate, quad.object, b))
        body = self.bodies["pr_current_state_v2"]
        self.assertEqual([len(parity.evaluate(self.store, body, [g])) for g in (a, b)], [1, 1])
        results = self.compare()
        before, after = results["pr_current_state_v2"]
        self.assertEqual(before, after)
        latest, = after
        self.assertEqual(latest["head"].value, "latest")
        before, after = results["open_pr_states"]
        self.assertEqual(before[0]["head"].value, "latest")
        self.assertEqual(after[0]["number"].value, "-1")  # Split slot is incomplete.

    def test_refuse_before_evaluation(self):
        watch, catalog, pins = self.inputs
        with patch.object(parity, "evaluate") as evaluate:
            for obj, key, value in [
                (watch["watches"][0]["authorization"], "authorized", False),
                (pins["snapshots"][0], "available", False),
                (pins["snapshots"][0], "tx", 21),
                (catalog, "revision", 8),
                (self.manifest, "owners", self.manifest["owners"][:1]),
                (self.manifest["owners"][0]["members"][0], "graph", parity.dataset.ROOT),
            ]:
                with self.subTest(key=key), patch.dict(obj, {key: value}):
                    with self.assertRaises(ValueError):
                        self.compare()
            self.store.remove_graph(self.graphs["demo/repo1"])
            with self.assertRaisesRegex(ValueError, "missing graph"):
                self.compare()
            evaluate.assert_not_called()
