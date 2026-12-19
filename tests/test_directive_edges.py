"""directive_edges (aegis-q9m5mp.47) against a graph-aware fake of quipu's
/query and /knot, and a fake Jev transport. No network."""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import blocked_by as bb
import directive_edges as de
import jev

A = bb.A
PROV = de.PROV
NOW = dt.datetime(2026, 10, 7, 22, 0, tzinfo=dt.timezone.utc)
POLICY = A + "policy_measurement-needs-a-control"
OTHER = A + "policy_load-is-bounded"
TRACKER = A + "aegis-q9m5mp.10"


class FakeQuipu:
    """Triples per graph (None = ROOT). Answers single bound patterns, the
    FILTER(?t = <X>) type form, and /knot into a named graph."""

    def __init__(self):
        self.g = {None: set(), de.DECLARED: set(), de.INFERRED: set()}
        self.knots = []
        self.updates = []
        self.drop_writes = False

    def apply_update(self, text):
        """DELETE/INSERT/WHERE over one named graph, WHERE == DELETE (repair)."""
        graph = re.search(r"GRAPH <([^>]+)>", text).group(1)
        parts = re.findall(r"\{ GRAPH <[^>]+> \{ (.*?) \} \}", text)
        old, new = ([tuple(re.match(r"<([^>]+)> <([^>]+)> <([^>]+)>", t.strip()).groups())
                     for t in part.split(" .") if t.strip()] for part in parts[:2])
        if not all(t in self.g[graph] for t in old):
            return {"tx": 7, "retracted": 0, "asserted": 0}
        if not self.drop_writes:
            self.g[graph] -= set(old)
            self.g[graph] |= set(new)
        return {"tx": 7, "retracted": len(old), "asserted": len(new)}

    def add(self, s, p, o, graph=None):
        self.g[graph].add((s, p, o))

    def __call__(self, endpoint, body):
        if endpoint == "/knot":
            self.knots.append(body)
            if not self.drop_writes:
                for line in body["turtle"].strip().splitlines():
                    s, p, o = re.match(r"<([^>]+)> <([^>]+)> (.+) \.$", line).groups()
                    self.add(s, p, o[1:-1] if o.startswith("<") else o.split("^^")[0].strip('"'),
                             body["graph"])
            return {"tx_id": 1, "conforms": True}
        if endpoint == "/update":
            self.updates.append(body)
            return self.apply_update(body["update"])
        q, graph = body["query"], body.get("graph")
        if graph == de.ROOT_GRAPH:
            graph = None
        if "traceabilityDueAt" in q:
            return {"rows": []}
        triples = self.g.get(graph, set())
        if "SELECT ?principal" in q:
            subject, predicate = re.search(r"\{ <([^>]+)> <([^>]+)> \?value", q).groups()
            assert 'BIND(IF(isIRI(?value), STR(?value), "") AS ?principal)' in q
            assert q.endswith("LIMIT 2")
            return {"rows": [{"principal": o if isinstance(o, str) else ""}
                             for s, p, o in triples if (s, p) == (subject, predicate)][:2]}
        if de.WELL_FORMED in q or de.MALFORMED in q:
            good = de.WELL_FORMED in q
            match = re.search(r"\{ (\?s|<[^>]+>) <([^>]+)> \?o", q)
            subject, predicate = match.groups()
            hits = [(s, value) for s, p, value in triples
                    if p == predicate and (subject == "?s" or s == subject.strip("<>"))
                    and value.startswith(("https://", "http://", "urn:")) == good]
            if subject == "?s":
                return {"rows": [{"s": s} for s in sorted({s for s, _ in hits})]}
            return {"rows": [{"so" if "?so" in q else "o": v} for _, v in hits]}
        m = re.search(r"(\?\w+|<[^>]+>) a \?t \. FILTER\(\?t = <([^>]+)>\)", q)
        if m:
            subj, cls = m.groups()
            if subj.startswith("?"):
                return {"rows": [{subj[1:]: s} for s, p, o in triples if p == "a" and o == cls]}
            return {"rows": [{"t": o} for s, p, o in triples
                             if s == subj.strip("<>") and p == "a" and o == cls]}
        m = re.search(r"\{ (\S+) <([^>]+)> (\S+) \}", q)
        s, p, o = m.groups()
        rows = []
        for ts, tp, to in triples:
            if tp != p or (not s.startswith("?") and s.strip("<>") != ts):
                continue
            row = {}
            if s.startswith("?"):
                row[s[1:]] = ts
            if o.startswith("?"):
                row[o[1:]] = to
            rows.append(row)
        return {"rows": rows}


def jev_answering(choice, confidence):
    calls = []

    def transport(body, key):
        calls.append(body)
        return {"answers": {"q": {"choice": choice, "confidence": confidence, "probabilities": {}}}}
    return jev.JevClient(api_key="", transport=transport), calls


def board():
    q = FakeQuipu()
    q.add(POLICY, A + "claim", "A claim is evidence only after a positive control.")
    q.add(OTHER, A + "claim", "Work bounds the load it puts on shared services.")
    q.add(TRACKER, "a", A + "WorkItem")
    q.add(POLICY, "a", A + "Policy")
    q.add(OTHER, "a", A + "Policy")
    # aegis:claim is NOT Policy-specific (615 Artifacts carry it live): an
    # Artifact's claim must never become a Jev option.
    q.add(A + "artifact-x", A + "claim", "A paper claims something.")
    q.add(A + "artifact-x", "a", A + "Artifact")
    # a traced member of POLICY, in the declared plane: the tracker comes from it
    q.add(A + "old", "a", A + "Directive")
    q.add(A + "old", A + "governedBy", POLICY, de.DECLARED)
    q.add(A + "old", A + "trackedBy", TRACKER, de.DECLARED)
    # the new, untraced Directive and its capture episode
    q.add(A + "new", "a", A + "Directive")
    q.add(A + "new", "http://www.w3.org/2000/01/rdf-schema#label", "zero needs a control")
    q.add(A + "new", PROV + "wasGeneratedBy", A + "episode_new")
    q.add(A + "episode_new", PROV + "generatedAtTime", "2026-10-07T21:00:00Z")
    return q


class Judge(unittest.TestCase):
    def test_tracked_owner_uses_current_board_assignee(self):
        graph = [g for g in bb.graphs() if g and g != de.DECLARED][-1]
        for predicate in (A + "trackedBy", de.ABOUT_WORK_ITEM):
            with self.subTest(predicate=predicate):
                q = board()
                item = bb.SEED_ITEM + "example-work"
                q.g[graph] = set()
                q.add(item, "a", A + "WorkItem", graph)
                q.add(item, bb.SCHEMA + "agent", "https://seeds.local/principal/alex", graph)
                q.add(A + "new", predicate, item, de.DECLARED)
                self.assertEqual(de.judge(q, "new", NOW)["owner"], "alex")
                q.add(A + "new", A + "trackedBy", A + "example-work")
                self.assertEqual(de.judge(q, "new", NOW)["owner"], "alex")

    def test_owner_abstains_without_unique_assigned_work_item(self):
        q = board()
        self.assertIsNone(de.judge(q, "new", NOW)["owner"])
        q.add(A + "new", A + "trackedBy", TRACKER, de.INFERRED)
        self.assertIsNone(de.judge(q, "new", NOW)["owner"])
        q.add(A + "new", A + "trackedBy", TRACKER)
        self.assertIsNone(de.judge(q, "new", NOW)["owner"])
        q.add(TRACKER, A + "assignedTo", A + "alex", de.DECLARED)
        self.assertIsNone(de.judge(q, "new", NOW)["owner"])
        q.add(A + "alex", "a", A + "Principal")
        self.assertEqual(de.judge(q, "new", NOW)["owner"], "alex")
        q.add(A + "second-work", "a", A + "WorkItem")
        q.add(A + "new", A + "trackedBy", A + "second-work")
        self.assertIsNone(de.judge(q, "new", NOW)["owner"])

    def test_board_assignment_requires_matching_type_graph_and_principal(self):
        graph = bb.graphs()[-1]
        item = bb.SEED_ITEM + "example-work"
        agent = bb.SCHEMA + "agent"
        for bad in ("alex", "https://example.org/alex", bb.SEED_PRINCIPAL,
                    bb.SEED_PRINCIPAL + "alex%2Fother", ("literal", bb.SEED_PRINCIPAL + "alex")):
            with self.subTest(bad=bad):
                q = board()
                q.g[graph] = set()
                q.add(A + "new", de.ABOUT_WORK_ITEM, A + "example-work")
                q.add(item, agent, bb.SEED_PRINCIPAL + "alex", de.INFERRED)
                q.add(item, agent, bb.SEED_PRINCIPAL + "alex", de.DECLARED)
                q.add(item, agent, bad, graph)
                q.add(item, "a", bb.SCHEMA + "Action", graph)
                self.assertIsNone(de.judge(q, "new", NOW)["owner"])
                q.add(item, agent, bb.SEED_PRINCIPAL + "alex", graph)
                self.assertIsNone(de.judge(q, "new", NOW)["owner"])

    def test_failed_assignment_read_propagates(self):
        q = board()

        def post(endpoint, body):
            if "SELECT ?principal" in body["query"]:
                return {"rows": [], "truncated": True}
            return q(endpoint, body)

        with self.assertRaisesRegex(ValueError, "unproven"):
            de.judge(post, "old", NOW, isolate_deadline=True)

    def test_adapters_subscribe_to_public_tracking_changes(self):
        import change_adapter
        for kind in ("directive", "directive-lapse"):
            self.assertIn("https://w3id.org/intigraph/quechua/ns#aboutWorkItem",
                          change_adapter.description(kind)["attributes"])

    def test_public_tracker_verdicts_match_legacy(self):
        public = "https://w3id.org/intigraph/quechua/ns#aboutWorkItem"
        for graph, expected in ((None, de.TRACED), (de.DECLARED, de.TRACED),
                                (de.INFERRED, de.PROPOSED)):
            for predicate in (A + "trackedBy", public):
                with self.subTest(graph=graph, predicate=predicate):
                    q = board()
                    q.add(A + "new", predicate, TRACKER, graph)
                    self.assertEqual(de.judge(q, "new", NOW)["verdict"], expected)

    def test_public_tracker_resolves_seeds_and_rejects_dangling_targets(self):
        public = "https://w3id.org/intigraph/quechua/ns#aboutWorkItem"
        graph = [g for g in bb.graphs() if g and g != de.DECLARED][-1]
        for plane in (None, de.DECLARED):
            for target in (A + "aegis-example", bb.SEED_ITEM + "aegis-example"):
                with self.subTest(plane=plane, target=target):
                    q = board()
                    q.add(A + "new", public, target, plane)
                    self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.UNTRACED)
                    q.g[graph] = set()
                    q.add(bb.SEED_ITEM + "aegis-example", "a", bb.SCHEMA + "Action", graph)
                    self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.TRACED)

    def test_both_tracker_terms_share_one_target(self):
        q = board()
        for predicate in (A + "trackedBy", "https://w3id.org/intigraph/quechua/ns#aboutWorkItem"):
            q.add(A + "new", predicate, TRACKER)
        self.assertEqual(de._targets(q, "new", "trackedBy"), {TRACKER})
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.TRACED)

    def test_three_verdicts_by_plane(self):
        q = board()
        self.assertEqual(de.judge(q, "old", NOW)["verdict"], de.TRACED)
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.UNTRACED)
        q.add(A + "new", A + "governedBy", POLICY, de.INFERRED)
        q.add(A + "new", A + "trackedBy", TRACKER, de.INFERRED)
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.PROPOSED,
                         "inferred-only edges are a proposal, not traced")

    def test_one_edge_is_not_traced(self):
        q = board()
        q.add(A + "new", A + "governedBy", POLICY, de.DECLARED)
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.UNTRACED)

    def test_untraced_lapses_after_grace_from_capture(self):
        q = board()
        inside = de.judge(q, "new", NOW)
        self.assertEqual((inside["lapse"], inside["due_at"]), (de.NOT_LAPSED, "2026-10-09T21:00:00+00:00"))
        past = de.judge(q, "new", NOW + de.GRACE)
        self.assertEqual(past["lapse"], de.LAPSED)
        self.assertTrue(past["lapse_event_id"])

    def test_compact_episode_prefixes_preserve_capture_grace(self):
        for prefix in ("a:", "aegis:", A):
            with self.subTest(prefix=prefix):
                q = board()

                def compact(endpoint, body):
                    out = q(endpoint, body)
                    if "wasGeneratedBy" in body.get("query", ""):
                        out["rows"] = [{"e": prefix + "episode_new"}]
                    return out

                fresh = de.judge(compact, "new", NOW)
                self.assertEqual(fresh["verdict"], de.UNTRACED)
                self.assertEqual(fresh["lapse"], de.NOT_LAPSED)
                self.assertEqual(fresh["due_at"], "2026-10-09T21:00:00+00:00")
                self.assertEqual(de.judge(compact, "new", NOW + de.GRACE)["lapse"],
                                 de.LAPSED)

    def test_proposed_lapses_from_inferredAt_not_capture(self):
        q = board()
        q.add(A + "new", A + "governedBy", POLICY, de.INFERRED)
        q.add(A + "new", A + "trackedBy", TRACKER, de.INFERRED)
        q.add(A + "new", A + "inferredAt", "2026-10-08T21:00:00Z", de.INFERRED)
        self.assertEqual(de.judge(q, "new", NOW + de.GRACE)["lapse"], de.NOT_LAPSED)
        self.assertEqual(de.judge(q, "new", NOW + de.GRACE + dt.timedelta(days=1))["lapse"], de.LAPSED)

    def test_unanchored_untraced_reaches_a_person_now(self):
        # wu [wu-cm84-review] 1: 407/868 Directives have no datable episode;
        # one of those left UNTRACED must not wait forever.
        q = board()
        q.g[None] = {t for t in q.g[None] if t[1] != PROV + "wasGeneratedBy"}
        r = de.judge(q, "new", NOW)
        self.assertEqual((r["lapse"], r["due_at"]), (de.LAPSED, None))
        self.assertTrue(r["lapse_event_id"])

    def test_unanchored_traced_never_lapses(self):
        q = board()
        q.add(A + "old", "a", A + "Directive")
        self.assertEqual(de.judge(q, "old", NOW)["lapse"], de.NOT_LAPSED)

    def test_discover_is_asserted_directives_only(self):
        self.assertEqual(de.discover(board()), ["new", "old"])


class Policies(unittest.TestCase):
    def test_public_trackers_supply_member_votes_and_policy_overrides(self):
        public = "https://w3id.org/intigraph/quechua/ns#aboutWorkItem"
        for graph in (None, de.DECLARED):
            with self.subTest(graph=graph):
                q = board()
                q.g[de.DECLARED].remove((A + "old", A + "trackedBy", TRACKER))
                q.add(A + "old", public, TRACKER, graph)
                self.assertEqual(de.trackers(q)[POLICY], TRACKER)
                client, _ = jev_answering("policy_measurement-needs-a-control", 0.91)
                out = de.plan(q, client, "new", NOW)
                self.assertEqual(out["tracker"], TRACKER)
                self.assertIn(f"<{A}trackedBy>", out["turtle"])
                self.assertNotIn(public, out["turtle"])
                q.add(POLICY, public, A + "aegis-override", graph)
                self.assertEqual(de.trackers(q)[POLICY], A + "aegis-override")

    def test_duplicate_vocabulary_does_not_double_member_vote(self):
        q = board()
        public = "https://w3id.org/intigraph/quechua/ns#aboutWorkItem"
        q.add(A + "old", public, TRACKER, de.DECLARED)
        for member in ("second", "third"):
            q.add(A + member, A + "governedBy", POLICY)
            q.add(A + member, public, A + "aegis-majority")
        self.assertEqual(de.trackers(q)[POLICY], A + "aegis-majority")

    def test_inferred_public_tracker_does_not_supply_policy_vote(self):
        q = board()
        q.add(OTHER, "https://w3id.org/intigraph/quechua/ns#aboutWorkItem",
              TRACKER, de.INFERRED)
        self.assertNotIn(OTHER, de.trackers(q))

    def test_only_directly_typed_policies_are_options(self):
        self.assertEqual(set(de.policies(board())), {POLICY, OTHER})

    def test_a_promoted_policy_with_its_own_tracker_is_an_option_from_day_one(self):
        # q9m5mp.47: a NEW policy lives in crew/declared after promotion and has
        # no traced members yet; it declares its tracker on itself.
        q = board()
        new = A + "policy_design-prefers-queryable-sources"
        tracker = A + "aegis-q9m5mp.48"
        q.add(new, "a", A + "Policy", de.DECLARED)
        q.add(new, A + "claim", "Prefer a queryable entity pointing at its source.", de.DECLARED)
        q.add(new, A + "trackedBy", tracker, de.DECLARED)
        self.assertIn(new, de.policies(q))
        self.assertEqual(de.trackers(q)[new], tracker)
        client, _ = jev_answering("policy_design-prefers-queryable-sources", 0.9)
        out = de.propose(q, q, client, {"item": "new", "event_id": "e"}, NOW)
        self.assertEqual((out["outcome"], out["policy"], out["tracker"]), ("proposed", new, tracker))

    def test_a_declared_policy_tracker_beats_member_votes(self):
        q = board()
        q.add(POLICY, A + "trackedBy", A + "aegis-declared", de.DECLARED)
        self.assertEqual(de.trackers(q)[POLICY], A + "aegis-declared")

    def test_too_many_options_refuse_before_sending(self):
        q = board()
        for i in range(300):
            q.add(A + f"p{i}", A + "claim", "c")
            q.add(A + f"p{i}", "a", A + "Policy")
        client, calls = jev_answering("policy_measurement-needs-a-control", 0.9)
        with self.assertRaises(ValueError):
            de.plan(q, client, "new", NOW)
        self.assertEqual(calls, [], "nothing sent")


class Propose(unittest.TestCase):
    def event(self):
        return {"item": "new", "event_id": de.event_id("new")}

    def test_confident_pick_is_written_to_inferred_with_the_policys_tracker(self):
        q = board()
        client, calls = jev_answering("policy_measurement-needs-a-control", 0.91)
        out = de.propose(q, q, client, self.event(), NOW)
        self.assertEqual((out["outcome"], out["verdict"]), ("proposed", de.PROPOSED))
        (knot,) = q.knots
        self.assertEqual(knot["graph"], de.INFERRED)
        self.assertIn(f"<{POLICY}>", knot["turtle"])
        self.assertIn(f"<{TRACKER}>", knot["turtle"])
        self.assertNotIn((A + "new", A + "governedBy", POLICY), q.g[de.DECLARED],
                         "ingress never writes the declared plane")
        self.assertIn("none-of-these", calls[0]["questions"]["q"]["criteria"])

    def test_redelivery_is_a_noop(self):
        q = board()
        client, calls = jev_answering("policy_measurement-needs-a-control", 0.91)
        de.propose(q, q, client, self.event(), NOW)
        again = de.propose(q, q, client, self.event(), NOW)
        self.assertEqual((again["outcome"], len(q.knots), len(calls)), ("noop", 1, 1))

    def test_below_floor_none_or_trackerless_write_nothing(self):
        for choice, conf, why in (("policy_measurement-needs-a-control", 0.74, "confidence"),
                                  ("none-of-these", 0.99, "none"),
                                  ("policy_load-is-bounded", 0.95, "no tracker")):
            q = board()
            client, _ = jev_answering(choice, conf)
            out = de.propose(q, q, client, self.event(), NOW)
            self.assertEqual((out["outcome"], q.knots), ("needs-ruling", []), choice)
            self.assertIn(why, out["why"])

    def test_a_write_that_does_not_read_back_raises_for_retry(self):
        q = board()
        q.drop_writes = True
        client, _ = jev_answering("policy_measurement-needs-a-control", 0.91)
        with self.assertRaises(ConnectionError):
            de.propose(q, q, client, self.event(), NOW)

    def test_a_non_directive_event_is_a_noop_and_never_calls_jev(self):
        q = board()
        client, calls = jev_answering("policy_measurement-needs-a-control", 0.95)
        out = de.propose(q, q, client, {"item": "policy_measurement-needs-a-control", "event_id": "x"}, NOW)
        self.assertEqual((out["outcome"], out["verdict"], calls), ("noop", "NOT_A_DIRECTIVE", []))
        self.assertEqual(q.knots, [])

    def test_traced_directive_never_calls_jev(self):
        q = board()
        client, calls = jev_answering("policy_measurement-needs-a-control", 0.91)
        out = de.propose(q, q, client, {"item": "old", "event_id": "x"}, NOW)
        self.assertEqual((out["outcome"], calls), ("noop", []))


class MalformedInferredEdges(unittest.TestCase):
    """aegis-1e5: an older writer stored `<a:x>` (scheme "a"), not the full IRI."""

    def malformed_board(self):
        q = board()
        q.add(A + "new", A + "governedBy", "a:policy_measurement-needs-a-control", de.INFERRED)
        q.add(A + "new", A + "trackedBy", "a:aegis-q9m5mp.10", de.INFERRED)
        q.add(A + "new", A + "inferredAt", "2026-11-04T00:00:00Z", de.INFERRED)
        return q

    def test_a_malformed_object_is_no_edge_so_it_reads_untraced(self):
        q = self.malformed_board()
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.UNTRACED)

    def test_malformed_ones_in_root_cannot_fake_traced(self):
        q = board()
        q.add(A + "new", A + "governedBy", "a:policy_measurement-needs-a-control")
        q.add(A + "new", A + "trackedBy", "a:aegis-q9m5mp.10")
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.UNTRACED)

    def test_dry_run_writes_nothing_and_names_same_targets(self):
        q = self.malformed_board()
        self.assertEqual(de.discover_malformed(q), ["new"])
        out = de.repair(q, q, "new")
        self.assertEqual(out["outcome"], "would-repair")
        self.assertEqual(q.updates, [])
        self.assertEqual({f["to"] for f in out["fixes"]}, {POLICY, TRACKER})

    def test_repair_closes_malformed_and_asserts_full_iris_in_inferred(self):
        q = self.malformed_board()
        out = de.repair(q, q, "new", apply=True)
        self.assertEqual((out["outcome"], out["verdict"]), ("repaired", de.PROPOSED))
        inferred = q.g[de.INFERRED]
        self.assertIn((A + "new", A + "governedBy", POLICY), inferred)
        self.assertIn((A + "new", A + "trackedBy", TRACKER), inferred)
        self.assertFalse(any(o.startswith("a:") for _, _, o in inferred))
        # Same plane only: ingress never promotes its own output.
        self.assertEqual(q.g[de.DECLARED], board().g[de.DECLARED])
        self.assertIn(f"GRAPH <{de.INFERRED}>", q.updates[0]["update"])
        self.assertEqual(de.discover_malformed(q), [])

    def test_rerun_is_a_noop(self):
        q = self.malformed_board()
        de.repair(q, q, "new", apply=True)
        self.assertEqual(de.repair(q, q, "new", apply=True)["outcome"], "noop")
        self.assertEqual(len(q.updates), 1)

    def test_unconfirmed_or_unread_repair_raises(self):
        q = self.malformed_board()
        q.drop_writes = True
        with self.assertRaises(ConnectionError):
            de.repair(q, q, "new", apply=True)
        q = self.malformed_board()
        with self.assertRaises(ConnectionError):
            de.repair(q, lambda *_: {"tx": 1, "retracted": 0, "asserted": 0}, "new", apply=True)

    def test_unexpandable_object_needs_a_ruling(self):
        q = board()
        q.add(A + "new", A + "trackedBy", "mailto:someone", de.INFERRED)
        with self.assertRaises(ValueError):
            de.repair(q, q, "new", apply=True)
        self.assertEqual(q.updates, [])


if __name__ == "__main__":
    unittest.main()


class AdapterProtocol(unittest.TestCase):
    """The two views as chaski's change-driven emitter sees them."""

    def setUp(self):
        import change_adapter as ca
        self.ca = ca
        self.now = NOW.timestamp()

    def test_subscription_covers_three_planes_and_the_directive_type(self):
        d = self.ca.description("directive")
        self.assertEqual(d["types"], [A + "Directive"])
        self.assertEqual(set(d["graphs"]), {"ROOT", de.DECLARED, de.INFERRED})
        self.assertIn(A + "governedBy", d["attributes"])

    def test_a_new_directive_routes_to_itself(self):
        out = self.ca.evaluate("directive", board(), {"now": self.now, "route": [
            {"entity": A + "new", "attribute": "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"}]})
        self.assertEqual(out["items"], ["new"])

    def test_a_routed_policy_is_not_judged(self):
        # 2026-10-08: a new Policy's trackedBy change routed it here, it was
        # judged UNTRACED and paged DirectiveUntraced. Only Directives are judged.
        q = board()
        pol = "policy_design-prefers-queryable-sources"
        q.add(A + pol, "a", A + "Policy", de.INFERRED)
        q.add(A + pol, A + "trackedBy", A + "aegis-q9m5mp.48", de.INFERRED)
        for kind in ("directive", "directive-lapse"):
            out = self.ca.evaluate(kind, q, {"now": self.now, "items": [pol]})
            self.assertEqual(out["records"], [], kind)

    def test_owner_in_both_views_and_lapse_fallback(self):
        graph = bb.graphs()[-1]
        item = bb.SEED_ITEM + "example-work"
        q = board()
        q.g[graph] = set()
        q.add(item, bb.SCHEMA + "agent", bb.SEED_PRINCIPAL + "alex", graph)
        q.add(A + "new", A + "trackedBy", item, de.INFERRED)
        request = {"now": self.now, "items": ["new"]}
        for kind, traced in (("directive", de.TRACED), ("directive-lapse", de.NOT_LAPSED)):
            def record():
                return self.ca.evaluate(kind, q, request)["records"][0]

            self.assertIsNone(record()["owner"])
            q.add(A + "new", A + "trackedBy", item)
            row = record()
            self.assertIsNone(row["owner"])
            self.assertIsNotNone(row["event_id"])
            q.add(item, "a", bb.SCHEMA + "Action", graph)
            for expected in ("alex", None):
                row = record()
                self.assertEqual((row["verdict"], row["owner"], row["event_id"]),
                                 (traced, expected, None))
                self.assertIsNone(row["lapse_event_id"])
                q.add(item, bb.SCHEMA + "agent", bb.SEED_PRINCIPAL + "sam", graph)
            q.g[graph].remove((item, bb.SCHEMA + "agent", bb.SEED_PRINCIPAL + "sam"))
            q.g[graph].remove((item, "a", bb.SCHEMA + "Action"))
            q.g[None].remove((A + "new", A + "trackedBy", item))

    def test_untraced_view_carries_the_untraced_event(self):
        out = self.ca.evaluate("directive", board(), {"now": self.now, "items": ["new", "old"]})
        verdicts = {r["entity"]: (r["verdict"], r["event_id"]) for r in out["records"]}
        self.assertEqual(verdicts["new"], (de.UNTRACED, de.event_id("new")))
        self.assertEqual(verdicts["old"], (de.TRACED, None))

    def test_untraced_view_reports_a_proposal_as_untraced(self):
        # aegis-df7h: chaski admits only TRACED/UNTRACED/UNKNOWN for this view.
        q = board()
        q.add(A + "new", A + "governedBy", POLICY, de.INFERRED)
        q.add(A + "new", A + "trackedBy", TRACKER, de.INFERRED)
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.PROPOSED)
        out = self.ca.evaluate("directive", q, {"now": self.now, "items": ["new", "old"]})
        verdicts = {r["entity"]: r["verdict"] for r in out["records"]}
        self.assertEqual(verdicts, {"new": de.UNTRACED, "old": de.TRACED})
        # wu review: chaski refuses UNTRACED without an event_id; it must equal the
        # identity a plain UNTRACED record carries, so emitter state stays keyed alike.
        events = {r["entity"]: r["event_id"] for r in out["records"]}
        self.assertEqual(events["new"], de.event_id("new"))
        self.assertIsNone(events["old"])
        for r in out["records"]:
            if r["verdict"] == de.UNTRACED:
                self.assertTrue(r["event_id"], "UNTRACED without event_id")
        self.assertTrue(set(verdicts.values()) <= {de.TRACED, de.UNTRACED, "UNKNOWN"})

    def test_lapse_view_stores_the_grace_deadline_then_lapses(self):
        out = self.ca.evaluate("directive-lapse", board(), {"now": self.now, "items": ["new"]})
        (r,) = out["records"]
        self.assertEqual(r["verdict"], de.NOT_LAPSED)
        due = dt.datetime(2026, 10, 9, 21, 0, tzinfo=dt.timezone.utc).timestamp()
        self.assertEqual(out["next_checks"]["new"], due)
        later = self.ca.evaluate("directive-lapse", board(), {"now": due + 1, "items": ["new"]})
        (r,) = later["records"]
        self.assertEqual(r["verdict"], de.LAPSED)
        self.assertTrue(r["event_id"])
        self.assertIsNone(later["next_checks"]["new"])


class Cli(unittest.TestCase):
    def test_chaski_invocation_shape(self):
        """chaski appends --describe / --changes to the configured command."""
        import subprocess
        script = Path(__file__).resolve().parents[1] / "scripts" / "directive_edges.py"
        for view, kind in (("adapter", "directive"), ("lapse-adapter", "directive-lapse")):
            out = subprocess.run([sys.executable, str(script), view, "--describe"],
                                 capture_output=True, text=True, check=False, timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(json.loads(out.stdout)["types"], [A + "Directive"], kind)

    def test_propose_reads_credentials_from_files(self):
        import io
        import os
        import tempfile
        from unittest import mock

        planes = de.planes  # the module object directive_edges writes to
        d = Path(tempfile.mkdtemp())
        (d / "tok").write_text("bearer-from-file\n")
        (d / "jev").write_text("k" * 24)
        seen = {}

        def fake_propose(post, write, client, event):
            seen["auth"], seen["keyfile"] = planes.AUTH, os.environ.get(jev.KEY_FILE_ENV)
            return {"outcome": "noop"}

        with mock.patch.object(de, "propose", fake_propose), \
             mock.patch.object(jev, "JevClient", lambda: object()), \
             mock.patch.object(planes, "AUTH", None), \
             mock.patch.dict(os.environ, {}, clear=False), \
             mock.patch("sys.stdin", io.StringIO('{"item": "new", "event_id": "x"}')), \
             mock.patch("sys.stdout", io.StringIO()):
            de.main(["propose", "--token-file", str(d / "tok"), "--jev-key-file", str(d / "jev")])
        self.assertEqual(seen, {"auth": "bearer-from-file", "keyfile": str(d / "jev")})


class TracedRuling2hj(unittest.TestCase):
    """aegis-2hj (sattler 2026-12-02): TRACED is trackedBy to a work item in any
    state, or a recorded fate. governedBy is no longer required."""

    def test_tracked_by_a_work_item_alone_is_traced(self):
        q = board()
        q.add(A + "new", A + "trackedBy", TRACKER, de.DECLARED)
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.TRACED)

    def test_a_seeds_board_item_by_alias_is_traced(self):
        q = board()
        boards = [g for g in bb.graphs() if g and g not in (de.DECLARED,)]
        q.g.setdefault(boards[-1], set())
        q.add(bb.SEED_ITEM + "aegis-0zz3", "a", bb.SCHEMA + "Action", boards[-1])
        q.add(A + "new", A + "trackedBy", A + "aegis-0zz3")
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.TRACED)

    def test_a_work_item_typed_only_in_records_is_traced_without_owner(self):
        q = board()
        records = bb.planes.plane_for("observed")
        q.g.setdefault(records, set())
        q.add(A + "sample-n3w", "a", A + "WorkItem", records)
        q.add(A + "new", A + "trackedBy", A + "sample-n3w", de.DECLARED)
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.TRACED)

    def test_a_dangling_tracker_is_not_traced(self):
        q = board()
        q.add(A + "new", A + "trackedBy", A + "aegis-nosuch", de.DECLARED)
        q.add(A + "new", A + "trackedBy", A + "artifact-x", de.DECLARED)
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.UNTRACED)

    def test_a_recorded_supersession_is_traced(self):
        q = board()
        q.add(A + "new", A + "supersededBy", A + "old", de.DECLARED)
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.TRACED)

    def test_inferred_tracker_alone_is_a_proposal(self):
        q = board()
        q.add(A + "new", A + "trackedBy", TRACKER, de.INFERRED)
        self.assertEqual(de.judge(q, "new", NOW)["verdict"], de.PROPOSED)
