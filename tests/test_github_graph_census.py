import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import github_ingress as ingress
from scripts import github_graph_census as tool


def quad(s, p, o, graph="urn:g"):
    return f"{s} <{p}> {o} <{graph}> .\n"


MEMBER = "urn:inGitHubRepository"
BASE = quad("<urn:s>", MEMBER, "<urn:r>")
REF = quad("<urn:s>", "urn:ref", "<urn:o>")
FORK = quad("<urn:o>", MEMBER, "<urn:t>")


class CensusTests(unittest.TestCase):
    def run_tool(self, data, expected, status=0):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.nq"
            path.write_bytes(data.encode() if isinstance(data, str) else data)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = tool.main([str(path), "--graph", "urn:g", "--namespace", "urn:",
                                  "--expected", str(expected)])
            self.assertEqual(code, status)
            if status == 2:
                self.assertEqual(out.getvalue(), "")
                return
            return json.loads(out.getvalue())

    def test_foreign_reference_counted_once_at_source(self):
        result = self.run_tool(BASE + REF + FORK + REF, 3)
        self.assertEqual(result["memberships"], 2)
        self.assertEqual(result["assigned"], 3)
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(result["repositories"], {
            "urn:r": {"quads": 2, "foreign_references": 1},
            "urn:t": {"quads": 1, "foreign_references": 0},
        })

    def test_shared_subject_and_unknown_block_even_when_reconciled(self):
        data = BASE + REF + quad("<urn:s>", MEMBER, "<urn:t>")
        data += quad("<urn:o>", MEMBER, "<urn:r>", "urn:other")
        data += quad("<urn:o>", "urn:name", '"unknown"') + quad("<urn:r>", "urn:name", '"repo"')
        result = self.run_tool(data, 5, 1)
        self.assertTrue(result["reconciled"])
        self.assertEqual((result["assigned"], result["ambiguous"], result["unassigned"]), (1, 3, 1))

    def test_episode_activity_and_blank_node_chain(self):
        data = quad("_:b", "urn:label", '"one"') + quad("_:b", "urn:label", '"two"')
        data += quad("_:b", tool.DERIVED.value, "_:episode")
        data += quad("_:episode", "urn:name", '"event"')
        data += quad("<urn:s>", tool.GENERATED.value, "_:episode")
        data += quad("<urn:s>", tool.TYPE.value, "<urn:GitHubActivity>") + BASE
        data += quad("_:b", MEMBER, "<urn:t>", "urn:other")
        data += quad("<urn:t>", tool.TYPE.value, "<urn:GitHubRepository>")
        result = self.run_tool(data, 8)
        self.assertEqual(result["repositories"]["urn:r"]["quads"], 7)
        self.assertEqual(result["repositories"]["urn:t"]["quads"], 1)

    def test_conflicting_provenance_and_cycle(self):
        data = BASE + FORK + quad("<urn:s>", tool.GENERATED.value, "<urn:o>")
        data += quad("_:a", tool.DERIVED.value, "_:b") + quad("_:b", tool.DERIVED.value, "_:a")
        result = self.run_tool(data, 5, 1)
        self.assertEqual((result["ambiguous"], result["unassigned"]), (2, 2))

    def test_rdf_identity(self):
        integer = "^^<http://www.w3.org/2001/XMLSchema#integer>"
        data = BASE + "".join(quad("<urn:s>", "urn:n", value + integer)
                              for value in ('"01"', '"1"', r'"\u0031"'))
        self.assertEqual(self.run_tool(data, 3)["duplicates"], 1)

    def test_partial_or_empty(self):
        self.assertFalse(self.run_tool(BASE, 2, 1)["reconciled"])
        self.assertFalse(self.run_tool("", 0, 1)["qualified"])

    def test_malformed_tail_never_emits_totals(self):
        for tail in (b"<urn:broken>", b"#\xff", b"\xff", quad("<urn:o>", MEMBER, '"bad"').encode(),
                     b'<urn:s> <urn:p> "bad\\q" <urn:other> .'):
            with self.subTest(tail=tail):
                self.run_tool(BASE.encode() + tail, 1, 2)


WHEN = "2026-01-02T03:04:05Z"
BASE_ID, FORK_ID, OTHER_ID = "R_base", "R_fork", "R_other"
NAMES = {BASE_ID: "example/widget", FORK_ID: "other/widget", OTHER_ID: "example/gadget"}


def repo(node_id):
    return dict(node_id=node_id, full_name=NAMES[node_id])


def pull_request(base=BASE_ID, head=None, node="PR_test"):
    payload = dict(repository=repo(base), action="opened", pull_request=dict(
        number=7, node_id=node, created_at=WHEN, state="open",
        base=dict(ref="main", repo=repo(base)),
        head=dict(ref="topic", sha="a" * 40, repo=repo(head or base))))
    return payload, ingress.episode_for("pull_request", payload, actor="example")[0]


def push(node_id):
    payload = dict(repository=repo(node_id), ref="refs/heads/topic",
                   before="b" * 40, after="a" * 40)
    return payload, ingress.episode_for("push", payload, actor="example", occurred_at=WHEN)[0]


def entity(name):
    return f"<urn:{name}>"


def stored(*bodies):
    """Quads for one /episode write: four generic facts per node, three for the episode."""
    body = bodies[0] if len(bodies) == 1 else ingress.merge_episodes(list(bodies))
    episode = entity("episode:" + body["name"])
    rows = [(episode, p, json.dumps(o)) for p, o in
            (("urn:label", body["name"]), ("urn:source", body["source"]))]
    rows.append((episode, tool.TYPE.value, "<urn:Episode>"))
    for node in body["nodes"]:
        s = entity(node["name"])
        rows += [(s, tool.TYPE.value, entity(node["type"])), (s, "urn:label", json.dumps(node["name"])),
                 (s, "urn:comment", json.dumps(node["description"])),
                 (s, tool.GENERATED.value, episode)]
        rows += [(s, "urn:" + k, json.dumps(str(v))) for k, v in node["properties"].items()]
    rows += [(entity(e["source"]), "urn:" + e["relation"], entity(e["target"])) for e in body["edges"]]
    return {quad(*row, graph=ingress.graph_iri()) for row in rows}


FORK_BRANCH = push(FORK_ID)[1]["nodes"][-1]["name"]
FORK_TYPES = [["github." + FORK_ID, "GitHubRepository"], [FORK_BRANCH, "GitHubBranch"]]


class DeliveryAttributionTests(unittest.TestCase):
    def census(self, quads, deliveries=None, status=1, watches=(BASE_ID, FORK_ID, OTHER_ID),
               types=FORK_TYPES, graph=None, expected=None, overrides=None):
        with tempfile.TemporaryDirectory() as directory:
            snapshot, evidence = Path(directory) / "s.nq", Path(directory) / "e.json"
            snapshot.write_text("".join(sorted(quads)))
            args = [str(snapshot), "--graph", graph or ingress.graph_iri(), "--namespace", "urn:",
                    "--expected", str(len(set(quads)) if expected is None else expected)]
            if deliveries is not None:
                raw_deliveries = [dict(authenticated_id=p["repository"]["node_id"], payload=p, body=b)
                                  for p, b in deliveries]
                fields = dict(watches=[repo(w) for w in watches], admitted_types=types,
                              deliveries=raw_deliveries)
                fields.update(overrides or {})
                evidence.write_text(json.dumps(fields))
                args += ["--deliveries", str(evidence)]
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = tool.main(args)
            self.assertEqual(code, status, out.getvalue())
            if status == 2:
                self.assertEqual(out.getvalue(), "")
                return
            result = json.loads(out.getvalue())
            self.assertEqual(result["reconciled"], result["expected"] == len(set(quads)))
            self.assertEqual(result["assigned"], sum(r["quads"] for r in result["repositories"].values()))
            self.assertEqual(result["assigned"] + result.get("foreign", 0) + result.get("shared", 0)
                             + result["ambiguous"] + result["unassigned"], len(set(quads)))
            self.assertEqual(result["qualified"], status == 0)
            return result

    def counts(self, result):
        owned = {k.removeprefix("urn:github."): v["quads"] for k, v in result["repositories"].items()}
        return owned, result.get("foreign"), result["ambiguous"], result["unassigned"]

    def test_mixed_batch_is_attributed_per_delivery(self):
        batch = [pull_request(), pull_request(OTHER_ID, node="PR_other")]
        quads = stored(*(b for _, b in batch))
        self.assertEqual(len(quads), 83)
        self.assertEqual(self.counts(self.census(quads)), ({}, None, 83, 0))
        # The merged episode's own three quads have no single owner.
        result = self.census(quads, batch)
        self.assertEqual(self.counts(result), ({BASE_ID: 40, OTHER_ID: 40}, 0, 0, 0))
        self.assertEqual(result["shared"], 3)
        self.assertEqual(result["deliveries"]["mixed_episodes"], 1)
        self.assertFalse(result["qualified"])

    def test_shared_duplicates_do_not_inflate_the_source(self):
        batch = [pull_request(), pull_request(OTHER_ID, node="PR_other")]
        quads = stored(*(b for _, b in batch))
        repeated = list(quads) + [q for q in quads if q.startswith("<urn:episode:")]
        result = self.census(repeated, batch, expected=len(repeated))
        self.assertEqual((result["source"], result["duplicates"], result["shared"]), (83, 3, 3))
        self.assertFalse(result["reconciled"])

    def test_only_proven_batch_metadata_is_shared(self):
        batch = [pull_request(), pull_request(OTHER_ID, node="PR_other")]
        quads = stored(*(b for _, b in batch))
        body = ingress.merge_episodes([b for _, b in batch])
        episode = entity("episode:" + body["name"])
        extra = quad(episode, "urn:source", '"unknown"', ingress.graph_iri())
        result = self.census(quads | {extra}, batch)
        self.assertEqual((result["shared"], result["ambiguous"]), (3, 1))
        source = quad(episode, "urn:source", json.dumps(body["source"]), ingress.graph_iri())
        result = self.census(quads - {source} | {extra}, batch)
        self.assertEqual((result["shared"], result["ambiguous"]), (0, 3))
        # Even with no episode rows, mixed delivery plans cannot qualify.
        result = self.census({q for q in quads if not q.startswith(episode)}, batch)
        self.assertEqual((result["shared"], result["ambiguous"]), (0, 0))

    def test_conflicting_activity_membership_prevents_sharing(self):
        batch = [pull_request(), pull_request(OTHER_ID, node="PR_other")]
        activity = entity(batch[0][1]["nodes"][0]["name"])
        extra = quad(activity, MEMBER, entity("github." + OTHER_ID), ingress.graph_iri())
        result = self.census(stored(*(b for _, b in batch)) | {extra}, batch)
        self.assertEqual((result["shared"], result["ambiguous"]), (0, 84))

    def test_fork_descriptions_are_foreign(self):
        fork = pull_request(head=FORK_ID)
        quads = stored(fork[1])
        self.assertEqual(self.counts(self.census(quads)), ({BASE_ID: 37}, None, 12, 0))
        for watches in ([BASE_ID], [BASE_ID, FORK_ID]):
            result = self.census(quads, [fork], 0, watches)
            self.assertEqual(self.counts(result), ({BASE_ID: 37}, 12, 0, 0))

    def test_fork_derivation_survives_generation_discount(self):
        fork = pull_request(head=FORK_ID)
        episode = entity("episode:" + fork[1]["name"])
        generated = quad(entity(FORK_BRANCH), tool.GENERATED.value, episode, ingress.graph_iri())
        derived = quad(entity(FORK_BRANCH), tool.DERIVED.value, episode, ingress.graph_iri())
        quads = stored(fork[1]) | {derived}
        for snapshot, count, ambiguous in ((quads - {generated}, 49, 6), (quads, 50, 7)):
            with self.subTest(count=count):
                self.assertEqual(len(snapshot), count)
                result = self.census(snapshot, [fork], status=1, expected=count)
                self.assertEqual(self.counts(result), ({BASE_ID: 37}, 6, ambiguous, 0))

    def test_malformed_evidence_emits_no_totals(self):
        same = pull_request()
        quads = stored(same[1])
        result = self.census(quads, [same], 0, types=[])
        self.assertEqual(self.counts(result), ({BASE_ID: 43}, 0, 0, 0))

        for field in ("deliveries", "watches", "admitted_types"):
            for value in ({}, "", False, 0, None):
                with self.subTest(field=field, value=value):
                    self.census(quads, [same], 2, overrides={field: value})

        invalid_entries = {
            "watches": [None, "ab", [], {}, {"node_id": BASE_ID}, {"full_name": "a/b"},
                        {"node_id": 1, "full_name": "a/b"}, {"node_id": BASE_ID, "full_name": None}],
            "admitted_types": [None, "ab", {"a": 1, "b": 2}, [], ["a"], ["a", "b", "c"],
                               [1, "b"], ["a", False]],
            "deliveries": [None, "ab", [], {}],
        }
        for field, entries in invalid_entries.items():
            for entry in entries:
                with self.subTest(field=field, entry=entry):
                    self.census(quads, [same], 2, overrides={field: [entry]})

    def test_wrong_delivery_field_types_emit_no_totals(self):
        same = pull_request()
        payload, body = same
        quads = stored(body)
        valid = dict(payload=payload, body=body, authenticated_id=BASE_ID)
        for field in valid:
            for value in (None, False, 0, [], {} if field == "authenticated_id" else ""):
                with self.subTest(field=field, value=value):
                    invalid = {**valid, field: value}
                    self.census(quads, [same], 2, overrides={"deliveries": [invalid]})

    def test_malformed_mapper_envelope_emits_no_totals(self):
        payload, body = pull_request()
        other = pull_request(OTHER_ID, node="PR_other")
        for batch in ([], [other]):
            quads = stored(body, *(b for _, b in batch))
            for field, original in body.items():
                missing = body.copy()
                del missing[field]
                with self.subTest(mixed=bool(batch), missing=field):
                    self.census(quads, [(payload, missing), *batch], 2)
                for value in (None, False, 0, "", [], {}):
                    if isinstance(value, type(original)):
                        continue
                    with self.subTest(mixed=bool(batch), field=field, value=value):
                        invalid = {**body, field: value}
                        self.census(quads, [(payload, invalid), *batch], 2)

    def test_refused_deliveries_still_count_for_activity_uniqueness(self):
        same = pull_request()
        payload, body = same
        quads = stored(body)
        accepted = dict(payload=payload, body=body, authenticated_id=BASE_ID)
        refused = dict(accepted, authenticated_id=OTHER_ID)
        result = self.census(quads, [same], 1, overrides={"deliveries": [refused]})
        self.assertEqual(result["deliveries"]["refused"], 1)
        for pair in ([accepted, refused], [refused, accepted], [refused, refused]):
            with self.subTest(ids=[d["authenticated_id"] for d in pair]):
                self.census(quads, [same], 2, overrides={"deliveries": pair})

    def test_distinct_activities_for_one_repository(self):
        batch = [pull_request(), pull_request(node="PR_second")]
        result = self.census(stored(*(body for _, body in batch)), batch, 0)
        self.assertEqual(result["deliveries"]["reconciled"], 2)

    def test_fork_with_its_own_delivery_keeps_one_owner(self):
        deliveries = [pull_request(head=FORK_ID), push(FORK_ID)]
        separate = set().union(*(stored(b) for _, b in deliveries))
        result = self.census(separate, deliveries, 0)
        self.assertEqual(self.counts(result), ({BASE_ID: 37, FORK_ID: 34}, 2, 0, 0))
        merged = self.census(stored(*(b for _, b in deliveries)), deliveries)
        self.assertEqual(self.counts(merged), ({BASE_ID: 34, FORK_ID: 31}, 0, 0, 0))
        self.assertEqual(merged["shared"], 3)
        # A second, unplanned description is not proven foreign.
        result = self.census(separate, deliveries[:1])
        self.assertEqual(result["deliveries"]["unplanned_episodes"], 1)
        self.assertFalse(result["qualified"])

    def test_missing_proof_stays_ambiguous(self):
        fork = pull_request(head=FORK_ID)
        quads = stored(fork[1])
        for change in (dict(types=[]), dict(types=FORK_TYPES[:1]), dict(watches=[]),
                       dict(watches=[FORK_ID]), dict(watches=[BASE_ID, BASE_ID])):
            with self.subTest(change=change):
                result = self.census(quads, [fork], **change)
                self.assertEqual(self.counts(result), ({BASE_ID: 37}, 0, 12, 0))
                self.assertEqual(result["deliveries"],
                                 dict(supplied=1, reconciled=0, refused=1, unplanned_episodes=1, mixed_episodes=0))
        batch = [pull_request(), pull_request(OTHER_ID, node="PR_other")]
        quads = stored(*(b for _, b in batch))
        for supplied, watches in ((batch[:1], (BASE_ID, OTHER_ID)), ([], (BASE_ID, OTHER_ID)),
                                  (batch, (BASE_ID,))):
            with self.subTest(supplied=len(supplied), watches=watches):
                self.assertEqual(self.counts(self.census(quads, supplied, watches=watches)),
                                 ({}, 0, 83, 0))

    def test_plan_needs_membership_in_the_snapshot(self):
        fork = pull_request(head=FORK_ID)
        link = quad(entity(FORK_BRANCH), MEMBER, entity("github." + FORK_ID), ingress.graph_iri())
        result = self.census(stored(fork[1]) - {link}, [fork])
        self.assertEqual(self.counts(result), ({BASE_ID: 37}, 6, 5, 0))
        generated = quad(entity(FORK_BRANCH), tool.GENERATED.value,
                         entity("episode:" + fork[1]["name"]), ingress.graph_iri())
        orphaned = stored(fork[1]) - {link, generated}
        self.assertEqual(len(orphaned), 47)
        result = self.census(orphaned, [fork], status=1, expected=47)
        self.assertEqual(self.counts(result), ({BASE_ID: 37}, 6, 0, 4))

        batch = [pull_request(), pull_request(OTHER_ID, node="PR_other")]
        quads = stored(*(b for _, b in batch))
        link = quad(entity("github.PR_test"), MEMBER, entity("github." + BASE_ID), ingress.graph_iri())
        self.assertIn(link, quads)
        result = self.census(quads - {link}, batch)
        self.assertEqual(self.counts(result), ({BASE_ID: 32, OTHER_ID: 40}, 0, 7, 0))

    def test_unknown_subject_in_a_mixed_batch_stays_ambiguous(self):
        batch = [pull_request(), pull_request(OTHER_ID, node="PR_other")]
        body = ingress.merge_episodes([b for _, b in batch])
        extra = quad("<urn:stray>", tool.GENERATED.value, entity("episode:" + body["name"]),
                     ingress.graph_iri())
        result = self.census(stored(*(b for _, b in batch)) | {extra}, batch)
        self.assertEqual(self.counts(result), ({BASE_ID: 40, OTHER_ID: 40}, 0, 1, 0))

    def test_invalid_evidence_is_refused_without_totals(self):
        same = pull_request()
        quads = stored(same[1])
        self.assertEqual(self.counts(self.census(quads, [same], 0)), ({BASE_ID: 43}, 0, 0, 0))
        self.census(quads, [same, same], 2)
        self.census(quads, [(same[0], {})], 2)
        self.census(quads, [same], 2, graph="urn:g")
