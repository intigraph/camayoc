"""Offline regression checks for explicit GitHub named datasets."""
from contextlib import redirect_stdout
import copy
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

try:
    from pyoxigraph import Literal, NamedNode, Quad
except ModuleNotFoundError as exc:
    if exc.name != "pyoxigraph":
        raise
    raise unittest.SkipTest("requires the review dependency group") from exc

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import github_reader_parity as parity

READERS = {"default_branch_ci", "open_pr_states", "participating_threads", "pr_current_state_v2"}
PR = "pr_current_state_v2"
LEGACY = parity.ROOT / "queries/camayoc_github_pr_current_state.json"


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
        self.assertEqual(set(results), READERS)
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

    def edited(self, reader, edit):
        """Serve one altered manifest from memory, leaving the others as shipped."""
        load = parity.dataset.load

        def altered(path, *args):
            spec = load(path, *args)
            if path.name == f"camayoc_github_{reader}.json":
                edit(spec)
            return spec
        return patch.object(parity.dataset, "load", altered)

    def run_main(self, store):
        out = io.StringIO()
        with patch.object(parity, "fixture", return_value=store), redirect_stdout(out):
            code = parity.main()
        verdicts = {line.split()[0]: line.split()[-1] for line in out.getvalue().splitlines()}
        return code, verdicts

    def replace(self, graph, subject, predicate, value):
        old, = self.store.quads_for_pattern(NamedNode(subject), self.term(predicate), None, graph)
        self.store.remove(old)
        self.store.add(Quad(old.subject, old.predicate, value, graph))

    def term(self, name):
        return NamedNode(parity.queries()[0] + name)

    def test_wrong_graph_binding_is_not_a_match(self):
        right = [NamedNode(parity.dataset.ingress.graph_iri())]
        for name, body in self.bodies.items():
            expected = parity.evaluate(self.store, body, right)
            for wrong in (NamedNode("urn:absent"), self.graphs["demo/repo1"],
                          NamedNode(parity.dataset.ROOT)):
                with self.subTest(reader=name, graph=wrong.value):
                    got = parity.evaluate(self.store, body, [wrong])
                    self.assertEqual(parity.mismatches({name: (expected, got)}), [name])
                    # As the control, the wrong graph must not pass either.
                    self.assertEqual(parity.mismatches({name: (got, expected)}), [name])
                    if wrong.value != parity.dataset.ROOT:  # ROOT holds a decoy answer.
                        self.assertEqual(parity.mismatches({name: (got, got)}), [name])

    def test_wrong_graph_contract_is_refused(self):
        def param(spec):
            return next(p for p in spec["params"] if p["name"] == "githubGraph")

        edits = {
            "inconsistent graph defaults": lambda s: param(s).update(default="urn:wrong"),
            "unexpected reader contract": lambda s: param(s).update(type="text"),
            "expected local dataset selection": lambda s: s.update(
                template=s["template"].replace("<{githubGraph}>", "<urn:wrong>", 1)),
        }
        for reader in sorted(READERS):
            for reason, edit in edits.items():
                with self.subTest(reader=reader, reason=reason), self.edited(reader, edit):
                    with self.assertRaisesRegex(ValueError, reason):
                        self.compare()

    def test_missing_pr_iri_is_refused_or_unproven(self):
        for params, reason in [({}, "unexpected reader contract"),
                               ({"pr": ""}, "empty reader parameter")]:
            with self.subTest(params=params), patch.dict(parity.READERS, {PR: params}):
                with self.assertRaisesRegex(ValueError, reason):
                    self.compare()
        with patch.dict(parity.READERS, {PR: {"pr": "urn:pr:absent"}}):
            self.assertEqual(self.compare()[PR], ([], []))
            code, verdicts = self.run_main(self.store)
        # Equal empty answers are a failure, and only for the PR reader.
        self.assertEqual(code, 1)
        self.assertEqual({k for k, v in verdicts.items() if v != "match"}, {PR})

    def test_legacy_lookup_cannot_replace_pr_iri(self):
        legacy = parity.dataset.load(LEGACY)
        params = {"repo": "demo/repo0", "number": "1"}
        body = legacy["template"]
        for key, value in params.items():
            body = body.replace("{" + key + "}", value)
        graph = [NamedNode(parity.dataset.ingress.graph_iri())]
        # The legacy lookup does answer here, so a fallback would hide a bad IRI.
        row, = parity.evaluate(self.store, body, graph)
        self.assertEqual(row["pr"].value, "urn:pr:a")

        others = {k: v for k, v in parity.READERS.items() if k != PR}
        for readers, reason in [
            ({**others, "pr_current_state": params}, "unexpected reader set"),
            ({**parity.READERS, "pr_current_state": params}, "unexpected reader set"),
            ({**others, PR: params}, "unexpected reader contract"),
            ({**others, PR: {"pr": "urn:pr:a", **params}}, "unexpected reader contract"),
        ]:
            with self.subTest(readers=list(readers), reason=reason):
                with patch.object(parity, "READERS", readers):
                    with self.assertRaisesRegex(ValueError, reason):
                        self.compare()
        for edit, reason in [
            (lambda s: s.update(copy.deepcopy(legacy)), "unexpected reader contract"),
            (lambda s: s.update(params=copy.deepcopy(legacy["params"])), "unexpected reader contract"),
            (lambda s: s.update(template=legacy["template"]), "unused reader parameter"),
            (lambda s: s.update(template=s["template"].replace(
                "WHERE {", 'WHERE { GRAPH <{githubGraph}> { ?r aegis:githubFullName "{repo}" } ', 1)),
             "unbound reader parameter"),
        ]:
            with self.subTest(reason=reason), self.edited(PR, edit):
                with self.assertRaisesRegex(ValueError, reason):
                    self.compare()

    def test_every_reader_is_required(self):
        for name in sorted(READERS):
            rest = {k: v for k, v in parity.READERS.items() if k != name}
            with self.subTest(reader=name), patch.object(parity, "READERS", rest):
                with self.assertRaisesRegex(ValueError, "unexpected reader set"):
                    self.compare()

    def test_mismatch_names_only_the_affected_reader(self):
        code, verdicts = self.run_main(self.store)
        self.assertEqual((code, verdicts), (0, dict.fromkeys(READERS, "match")))
        original = NamedNode(parity.dataset.ingress.graph_iri())
        changes = {
            "default_branch_ci": ("demo/repo0", "urn:ci2", "githubConclusion", Literal("failure")),
            "open_pr_states": ("demo/repo0", "urn:new", "githubOpenHead", Literal("stale")),
            "participating_threads": ("demo/repo2", "urn:mention", "occurredAt",
                                      Literal("2025-01-05T00:00:00Z")),
            PR: ("demo/repo0", "urn:new", "commitSha", Literal("stale")),
        }
        self.assertEqual(set(changes), READERS)
        for name, (member, subject, predicate, value) in changes.items():
            for side, graph in (("control", original), ("candidate", self.graphs[member])):
                with self.subTest(reader=name, side=side):
                    self.store = parity.fixture(self.manifest, parity.queries()[0])
                    self.replace(graph, subject, predicate, value)
                    code, verdicts = self.run_main(self.store)
                    self.assertEqual(code, 1)
                    self.assertEqual({k for k, v in verdicts.items() if v != "match"}, {name})
