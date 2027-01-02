"""ask_signed_answers_v1 against synthetic cross-graph evidence, read by the reference reader."""
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from rdflib_guard import HAVE_RDFLIB, requires_rdflib
import ask_answer_fixture as fx
import ask_answer_reader as reader

if HAVE_RDFLIB:
    import rdflib

QUERY = json.loads((Path(__file__).resolve().parents[1] / "queries/ask_signed_answers_v1.json").read_text())


def render(asks, **graphs):
    assert len(asks) <= 50, "one call takes 50 Asks"
    values = {p["name"]: p.get("default") for p in QUERY["params"]}
    values.update(dict(project=fx.PROJECT, requests=fx.REQUESTS, answers=fx.ANSWERS), **graphs)
    values.update({f"ask{i}": ask for i, ask in enumerate(asks, 1)})
    text = QUERY["template"]
    for name, value in values.items():
        text = text.replace("{" + name + "}", value)
    return text


CONTRACT = (Path(__file__).resolve().parents[1] / "docs/design/ask-signed-answers.md").read_text()


def calls(asks):
    """The Asks in calls of 50, each with the control and one Ask that waits for an answer."""
    asks, fixed = list(asks), [fx.TRUST["control"]["ask"], fx.PREFIX + "waiting"]
    return [fixed + asks[i:i + 48] for i in range(0, len(asks), 48)]


def changed_seen(asks):
    return dict.fromkeys(asks, 3) | {fx.TRUST["control"]["ask"]: 4}


def states(got, asks):
    return {asks[a]: v["state"] for a, v in got.items() if a in asks}


def expected_states(asks):
    """Unknown, except for the changes that the contract lists with what they read as."""
    listed = {(fact, change): state for facts, change, state in
              re.findall(r"^\| ([a-z_, ]+) \| ([a-zA-Z ]+) \| (answered|unanswered) \|", CONTRACT, re.M)
              for fact in facts.split(", ")}
    assert set(listed) <= set(asks.values()), set(listed) - set(asks.values())
    return dict.fromkeys(asks.values(), "unknown") | listed


def edited(node, path, members):
    """`node` as JSON text, with the member at `path` replaced by `members`, which may repeat a key."""
    if isinstance(node, list):
        return "[" + ",".join(edited(v, path[1:], members) if i == path[0] else json.dumps(v) for i, v in enumerate(node)) + "]"
    parts = []
    for key, value in node.items():
        if key != path[0]:
            parts.append((key, json.dumps(value)))
        elif len(path) > 1:
            parts.append((key, edited(value, path[1:], members)))
        else:
            parts += [(k, json.dumps(v)) for k, v in members]
    return "{" + ",".join(f"{json.dumps(k)}:{v}" for k, v in parts) + "}"


@requires_rdflib
class AskSignedAnswers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.asks = list(fx.want)
        cls.sparql = render(cls.asks)
        cls.store = rdflib.Dataset()
        cls.store.parse(data=fx.nquads(), format="nquads")
        cls.response = cls.ask(cls.sparql)

    @classmethod
    def ask(cls, sparql, store=None):
        with patch("rdflib.plugins.sparql.SPARQL_LOAD_GRAPHS", False):
            rows = [{str(k): v.toPython() if isinstance(v, rdflib.Literal) else str(v)
                     for k, v in row.asdict().items()} for row in (store or cls.store).query(sparql)]
        return dict(query=QUERY["name"], sparql=sparql, rows=rows, count=len(rows), truncated=False)

    def read(self, response=None, sparql=None, seen=None, listing=fx.LISTING, trust=fx.TRUST):
        return reader.read(response or self.response, sparql or self.sparql, self.asks, trust,
                           seen or fx.SEEN, listing)

    def test_every_case(self):
        got = self.read()
        for ask, expected in fx.want.items():
            with self.subTest(ask=ask):
                self.assertEqual((got[ask]["state"], got[ask]["reason"]), expected)

    def test_old_choice_is_history_with_the_revision_it_was_signed_at(self):
        got = self.read()
        for name in ("edited", "closed"):
            old, = got[fx.PREFIX + name]["history"]
            self.assertEqual((old["option"], old["signed_revision"]), ("Yes", 3))
        again = got[fx.PREFIX + "asked-again"]
        self.assertEqual((again["answer"]["option"], again["answer"]["signed_revision"]), ("Yes", 4))
        self.assertEqual([h["option"] for h in again["history"]], ["No"])

    def assertAllUnknown(self, got, reason):
        self.assertEqual({(v["state"], v["reason"]) for v in got.values()}, {("unknown", reason)})

    def test_incomplete_or_unadmitted_read_is_unknown_for_every_ask(self):
        r = self.response
        self.assertAllUnknown(self.read(dict(r, sparql=r["sparql"] + " ")), "query_not_admitted")
        self.assertAllUnknown(self.read(dict(r, query="other")), "query_not_admitted")
        self.assertAllUnknown(self.read(dict(r, error="partial")), "query_not_admitted")
        self.assertAllUnknown(self.read(dict(r, truncated=True)), "incomplete")
        self.assertAllUnknown(self.read(dict(r, count=r["count"] + 1)), "incomplete")
        full = r["rows"] + [r["rows"][0]] * (reader.CAP - r["count"])
        self.assertAllUnknown(self.read(dict(r, rows=full, count=len(full))), "incomplete")

    def test_altered_evidence_in_one_row_is_unknown_for_that_ask(self):
        def expect(row, change):
            return dict(expect=json.dumps(change(json.loads(row["expect"]))))

        def version_as_text(conditions):
            return [dict(e, o=dict(e["o"], kind="str")) if e["p"] == fx.S + "version" else e for e in conditions]

        for name, reason, change in (
                ("answered", "wrong_ask", lambda r: expect(r, lambda e: e + e)),
                ("answered", "wrong_ask", lambda r: expect(r, version_as_text)),
                ("answered", "malformed", lambda r: dict(decision="urn:fixture:decision")),
                ("answered", "malformed", lambda r: dict(seed=fx.PREFIX + "waiting")),
                ("later", "undeclared_action", lambda r: dict(action="comment")),
                ("later", "undeclared_action", lambda r: dict(option="Yes"))):
            with self.subTest(name=name, reason=reason):
                ask = fx.PREFIX + name
                rows = [dict(r, **change(r)) if r["ask"] == ask else r for r in self.response["rows"]]
                got = self.read(dict(self.response, rows=rows))
                self.assertEqual((got[ask]["state"], got[ask]["reason"]), ("unknown", reason))
                self.assertEqual(got[fx.PREFIX + "retired-key"]["state"], "answered")

    def test_malformed_decision_or_control(self):
        for ask in (fx.PREFIX + "answered", fx.TRUST["control"]["ask"]):
            row = next(r for r in self.response["rows"] if r["ask"] == ask)
            manifest = json.loads(row["manifest"])
            conditions = json.loads(row["expect"])
            version = next(e["o"] for e in conditions if e["p"] == fx.S + "version")
            version["value"] = "3"

            def signed(predicate, value):
                changed = json.loads(row["expect"])
                next(e["o"] for e in changed if e["p"] == predicate)["value"] = value
                return dict(expect=json.dumps(changed))

            changes = [
                signed(fx.S + "version", 3.0), signed(fx.R + "currentRevision", True),
                dict(option="Y", manifest=json.dumps(dict(manifest, options="Yes"))),
                dict(manifest=json.dumps(dict(manifest, options=["Yes", None]))),
                dict(manifest=json.dumps(dict(manifest, actions="choose"))),
                dict(manifest=json.dumps(dict(manifest, revision=True))),
                dict(manifest=json.dumps(dict(manifest, itemRevision="3")), expect=json.dumps(conditions)),
                dict(request_revision=True), dict(ask_revision=3.0), dict(recorded_at="1"),
                dict(decision=None), dict(attestation=[]), dict(manifest="[]"), dict(expect="null"),
                dict(manifest=json.dumps(dict(manifest, options={"Yes": 1}))),
                dict(manifest=json.dumps(dict(manifest, options=[["Yes"]])), option=["Yes"]),
                dict(option="yes"), dict(option="Yes "), dict(option=["Yes"]),
                dict(signer=["x"]), dict(actor={}), dict(action=["choose"]), dict(request=1), dict(attest_graph=None),
                dict(request_revision="1"), dict(ask_revision="3"), dict(ask_revision=True), dict(recorded_at=True),
                dict(manifest="{"), dict(manifest="[" * 100000), dict(expect="[1]"), dict(expect="{}"), dict(expect=1),
            ]
            invalid = [dict(row, **change) for change in changes]
            invalid += [{k: v for k, v in row.items() if k != key} for key in row]
            for i, bad in enumerate(invalid):
                with self.subTest(ask=ask, case=i):
                    rows = [bad if r is row else r for r in self.response["rows"]]
                    got = self.read(dict(self.response, rows=rows))
                    self.assertEqual(got[ask]["state"], "unknown")
                    if ask == fx.TRUST["control"]["ask"]:
                        self.assertEqual({v["state"] for v in got.values()}, {"unknown"})

    def load(self, quads, asks):
        store = rdflib.Dataset()
        store.parse(data=fx.nquads(source=quads), format="nquads")
        sparql = render(asks)
        return self.ask(sparql, store), sparql

    def test_second_attestation_without_one_fact_is_unknown(self):
        quads = fx.second_link_without_one_fact("part")
        control = fx.TRUST["control"]["ask"]
        asks = sorted({s for g, s, p, o in quads if g == fx.PROJECT})
        self.assertEqual(len(asks), 6)
        response, sparql = self.load(fx.quads + quads, [control] + asks)
        got = reader.read(response, sparql, [control] + asks, fx.TRUST, dict.fromkeys(asks, 3) | {control: 4}, fx.LISTING)
        self.assertEqual(got.pop(control)["state"], "unanswered")
        self.assertEqual({a: v["state"] for a, v in got.items()}, dict.fromkeys(asks, "unknown"))

    def test_every_fact_missing_twice_of_the_wrong_type_or_from_elsewhere(self):
        """Each line reads unknown, or the contract lists it among the changes that the reader cannot see."""
        quads, asks = fx.changed_facts()
        self.assertEqual(len(asks), 4 * len(fx.FACTS) + 5)
        self.assertEqual(set(fx.FACTS) | {"ask", "decision"}, set(re.findall(r"[?](\w+)", QUERY["template"].split("WHERE")[0])))
        store = rdflib.Dataset()
        store.parse(data=fx.nquads(source=fx.quads + quads), format="nquads")
        got = {}
        for call in calls(asks):
            sparql = render(call)
            got.update(reader.read(self.ask(sparql, store), sparql, call, fx.TRUST, changed_seen(call), fx.LISTING))
        self.assertEqual(states(got, asks), expected_states(asks))
        # A record that now points at another Ask makes that one unknown.
        self.assertEqual(got[fx.PREFIX + "waiting"]["state"], "unknown")

    def test_every_member_of_expect_and_manifest(self):
        """The same four changes inside the two JSON texts. Here each line reads unknown, without exception."""
        for ask in (fx.PREFIX + "answered", fx.TRUST["control"]["ask"]):
            row = next(r for r in self.response["rows"] if r["ask"] == ask)
            # The five conditions of a decision on another Ask.
            other = json.loads(next(r["expect"] for r in self.response["rows"] if r["ask"] == fx.PREFIX + "retired-key"))
            members = [("manifest", ("id",), 5, other[0]["s"]), ("manifest", ("revision",), "1", 2),
                       ("manifest", ("seed",), 5, fx.PREFIX + "waiting"), ("manifest", ("itemRevision",), "3", 4),
                       ("manifest", ("actions",), "choose", ["later"]), ("manifest", ("options",), "Yes", ["A", "B"]),
                       ("manifest", ("title",), None, None), ("manifest", ("expiresAt",), None, None)]
            for i, condition in enumerate(json.loads(row["expect"])):
                members += [("expect", (i, "graph"), 5, "https://example.test/other"),
                            ("expect", (i, "p"), 5, fx.R + "other"),
                            ("expect", (i, "s"), 5, other[i]["s"]),
                            ("expect", (i, "o"), "3", dict(kind="int", value=9))]
                if condition["o"]:
                    value = condition["o"]["value"]
                    members += [("expect", (i, "o", "kind"), 5, "str"),
                                ("expect", (i, "o", "value"), 5 if isinstance(value, str) else str(value),
                                 fx.S + "CompletedActionStatus" if isinstance(value, str) else value + 1)]
            self.assertEqual(len(members), 8 + 5 * 4 + 3 * 2)
            cases = []
            for column, path, wrong, elsewhere in members:
                document, key = json.loads(row[column]), path[-1]
                value = document
                for step in path:
                    value = value[step]
                pairs = dict(twice=[(key, value), (key, elsewhere)], twice_reversed=[(key, elsewhere), (key, value)],
                             twice_the_same=[(key, value)] * 2)
                if key not in ("title", "expiresAt"):  # the contract does not use these two
                    pairs.update(missing=[], wrong_type=[(key, wrong)], from_elsewhere=[(key, elsewhere)])
                cases += [(column, path, change, edited(document, path, new)) for change, new in pairs.items()]
            conditions = json.loads(row["expect"])
            for i, condition in enumerate(conditions):
                changed = dict(condition, o=dict(kind="int", value=9))
                for change, new in dict(missing=[], twice=[condition, changed], twice_reversed=[changed, condition],
                                        twice_the_same=[condition] * 2, wrong_type=[5], from_elsewhere=[other[i]]).items():
                    cases.append(("expect", i, change, json.dumps(conditions[:i] + new + conditions[i + 1:])))
            for number in ("NaN", "Infinity", "-Infinity", "1e999", "1.5"):
                cases.append(("manifest", number, "", row["manifest"].replace("1893459600", number)))
                cases.append(("expect", number, "", row["expect"].replace('"value":3', '"value":' + number)))
            manifest = row["manifest"]
            cases += [("manifest", "escaped key", "twice", manifest.replace('"itemRevision"', '"item\\u0052evision":2,"itemRevision"')),
                      ("manifest", "deep key", "twice", manifest[:-1] + ',"settlement":{"target":"a","target":"b"}}')]
            for column, path, change, text in cases:
                with self.subTest(ask=ask, column=column, path=path, change=change):
                    self.assertNotEqual(text, row[column])
                    rows = [dict(r, **{column: text}) if r is row else r for r in self.response["rows"]]
                    got = self.read(dict(self.response, rows=rows))
                    self.assertEqual(got[ask]["state"], "unknown")
                    self.assertEqual({v["state"] for v in got.values()} == {"unknown"}, ask == fx.TRUST["control"]["ask"])

    def test_other_layout_and_an_extra_condition_still_read_answered(self):
        ask = fx.PREFIX + "answered"
        row = next(r for r in self.response["rows"] if r["ask"] == ask)
        target = dict(graph=fx.PROJECT, s=fx.PREFIX + "waiting", p=fx.S + "version", o=dict(kind="int", value=3))
        change = dict(expect=json.dumps(json.loads(row["expect"]) + [target], indent=1),
                      manifest=json.dumps(dict(json.loads(row["manifest"]), settlement=dict(target=target["s"])), indent=1))
        rows = [dict(r, **change) if r is row else r for r in self.response["rows"]]
        self.assertEqual(self.read(dict(self.response, rows=rows))[ask]["state"], "answered")

    def test_full_call_gives_each_ask_its_own_result(self):
        quads, expected = fx.full_call()
        asks, seen = list(expected) + [fx.TRUST["control"]["ask"]], dict(fx.SEEN)
        seen.update({s: o for g, s, p, o in quads if p == fx.S + "version"})
        response, sparql = self.load(fx.quads + quads, asks)

        def check(response, lost=None):
            got = reader.read(response, sparql, asks, fx.TRUST, seen, fx.LISTING)
            self.assertEqual(len(got), 50)
            self.assertEqual(fx.summary(got.pop(fx.TRUST["control"]["ask"])),
                             ("unanswered", None, None, None, [("Yes", 3, 1893456000)]))
            self.assertEqual({a: fx.summary(v) for a, v in got.items()},
                             dict(expected, **{lost: ("unknown", "not_covered", None, None, [])}) if lost else expected)

        check(response)
        for lost in (fx.PREFIX + "m0", fx.PREFIX + "m24", fx.PREFIX + "m48"):
            rows = [r for r in response["rows"] if r["ask"] != lost]
            self.assertEqual(len(rows), 49)
            check(dict(response, rows=rows, count=49), lost)
            # The same loss while the count still says 50: nothing in the response can be used.
            got = reader.read(dict(response, rows=rows), sparql, asks, fx.TRUST, seen, fx.LISTING)
            self.assertAllUnknown(got, "incomplete")

    def test_malformed_response_or_listing_is_unknown_for_every_ask(self):
        r, rows = self.response, self.response["rows"]
        for bad in ([], [r], "rows", 1, {k: v for k, v in r.items() if k != "rows"}, dict(r, rows=None),
                    dict(r, rows={}), dict(r, count=str(r["count"])), dict(r, count=float(r["count"])),
                    *(dict(r, rows=[row] + rows[1:]) for row in (None, [], "row", {}, dict(rows[0], ask=None),
                                                                dict(rows[0], ask=["x"])))):
            with self.subTest(bad=str(bad)[:60]):
                got = reader.read(bad, self.sparql, self.asks, fx.TRUST, fx.SEEN, fx.LISTING)
                self.assertEqual({v["state"] for v in got.values()}, {"unknown"})
        graph, = fx.LISTING["graphs"]
        for listing in ([], "x", dict(count=1, graphs=[None]), dict(count=1, graphs={"0": graph}),
                        dict(count=True, graphs=[graph]), dict(count=1, graphs=[dict(graph, g=7.0)])):
            with self.subTest(listing=str(listing)[:60]):
                self.assertAllUnknown(self.read(listing=listing), "graph_not_verified")

    def test_every_field_of_the_response_and_the_listing(self):
        r = self.response
        for field, wrong in dict(query=5, sparql=5, rows="rows", count=str(r["count"]), truncated=0).items():
            for change, bad in (("missing", {k: v for k, v in r.items() if k != field}), ("wrong type", dict(r, **{field: wrong}))):
                with self.subTest(field=field, change=change):
                    self.assertEqual({v["state"] for v in self.read(bad).values()}, {"unknown"})
        graph, = fx.LISTING["graphs"]
        listings = [dict(fx.LISTING, count="1"), dict(count=1), dict(graphs=[graph])]
        for field in graph:
            listings += [dict(count=1, graphs=[new]) for new in (
                {k: v for k, v in graph.items() if k != field}, dict(graph, **{field: [graph[field]]}))]
        for field, wrong in dict(actor=5, timestamp=5).items():
            listings += [dict(count=1, graphs=[dict(graph, creation=new)]) for new in (
                {k: v for k, v in graph["creation"].items() if k != field}, dict(graph["creation"], **{field: wrong}))]
        for listing in listings:
            with self.subTest(listing=listing):
                self.assertAllUnknown(self.read(listing=listing), "graph_not_verified")

    def test_ask_that_moved_since_the_consumer_read_it_is_unknown(self):
        ask = fx.PREFIX + "answered"
        got = self.read(seen=dict(fx.SEEN, **{ask: 4}))
        self.assertEqual((got[ask]["state"], got[ask]["reason"]), ("unknown", "revision_moved"))

    def test_a_graph_that_is_not_the_pinned_one_is_unknown_for_every_ask(self):
        entry, = fx.LISTING["graphs"]
        wrong = [dict(entry, iri="https://example.test/other"), dict(entry, **{"class": "draft"}), dict(entry, g=8),
                 dict(entry, creation=dict(entry["creation"], timestamp="2030-01-02T00:00:00Z"))]
        listings = [None, {}, dict(count=0, graphs=[]), dict(count=2, graphs=[entry]), dict(count=1, graphs=[entry] * 2)]
        for listing in listings + [dict(count=1, graphs=[graph]) for graph in wrong]:
            with self.subTest(listing=listing):
                self.assertAllUnknown(self.read(listing=listing), "graph_not_verified")

    def test_missing_operator_evidence_is_unknown_for_every_ask(self):
        for name in fx.TRUST["evidence"]:
            for value in (None, ""):
                with self.subTest(name=name, value=value):
                    trust = dict(fx.TRUST, evidence=dict(fx.TRUST["evidence"], **{name: value}))
                    self.assertAllUnknown(self.read(trust=trust), "not_admitted")

    def test_no_response_is_unknown_for_every_ask(self):
        got = reader.read(None, self.sparql, self.asks, fx.TRUST, fx.SEEN, fx.LISTING)
        self.assertAllUnknown(got, "query_not_admitted")

    def test_missing_or_changed_control_is_unknown_for_every_ask(self):
        control = fx.TRUST["control"]
        for change in (dict(ask=fx.PREFIX + "missing"), dict(ask=fx.PREFIX + "wrong-signer"), dict(option="No"),
                       dict(signed_revision=4), dict(attestation="urn:quipu:attest:" + "0" * 64)):
            with self.subTest(change=change):
                got = self.read(trust=dict(fx.TRUST, control=dict(control, **change)))
                self.assertAllUnknown(got, "control_missing")
        self.assertAllUnknown(self.read(trust=dict(fx.TRUST, signers={("fixture-retired", "urn:fixture:operator")})),
                              "control_missing")

    def test_an_absent_answers_graph_has_rows_but_no_decision_and_is_unknown(self):
        sparql = render(self.asks, answers="https://example.test/absent")
        response = self.ask(sparql)
        self.assertEqual({r["ask"] for r in response["rows"]}, set(fx.SEEN))
        self.assertFalse([r for r in response["rows"] if "decision" in r])
        self.assertAllUnknown(self.read(response, sparql), "control_missing")


if __name__ == "__main__":
    unittest.main()
