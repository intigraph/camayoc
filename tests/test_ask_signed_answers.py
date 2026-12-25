"""ask_signed_answers_v1 against synthetic cross-graph evidence, read by the reference reader."""
import json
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
    values = {p["name"]: p.get("default") for p in QUERY["params"]}
    values.update(dict(project=fx.PROJECT, requests=fx.REQUESTS, answers=fx.ANSWERS), **graphs)
    values.update({f"ask{i}": ask for i, ask in enumerate(asks, 1)})
    text = QUERY["template"]
    for name, value in values.items():
        text = text.replace("{" + name + "}", value)
    return text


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
    def ask(cls, sparql):
        with patch("rdflib.plugins.sparql.SPARQL_LOAD_GRAPHS", False):
            rows = [{str(k): v.toPython() if isinstance(v, rdflib.Literal) else str(v)
                     for k, v in row.asdict().items()} for row in cls.store.query(sparql)]
        return dict(query=QUERY["name"], sparql=sparql, rows=rows, count=len(rows), truncated=False)

    def read(self, response=None, sparql=None, seen=None, verified=True):
        return reader.read(response or self.response, sparql or self.sparql, self.asks, fx.TRUST,
                           seen or fx.SEEN, verified)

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
        self.assertAllUnknown(self.read(verified=False), "graph_not_verified")
        self.assertAllUnknown(self.read(dict(r, sparql=r["sparql"] + " ")), "query_not_admitted")
        self.assertAllUnknown(self.read(dict(r, query="other")), "query_not_admitted")
        self.assertAllUnknown(self.read(dict(r, truncated=True)), "incomplete")
        self.assertAllUnknown(self.read(dict(r, count=r["count"] + 1)), "incomplete")
        full = r["rows"] + [r["rows"][0]] * (reader.CAP - r["count"])
        self.assertAllUnknown(self.read(dict(r, rows=full, count=len(full))), "incomplete")

    def test_ask_that_moved_since_the_consumer_read_it_is_unknown(self):
        ask = fx.PREFIX + "answered"
        got = self.read(seen=dict(fx.SEEN, **{ask: 4}))
        self.assertEqual((got[ask]["state"], got[ask]["reason"]), ("unknown", "revision_moved"))

    def test_an_absent_answers_graph_looks_unanswered_so_the_graph_check_is_required(self):
        sparql = render(self.asks, answers="https://example.test/absent")
        got = self.read(self.ask(sparql), sparql)
        self.assertEqual(got[fx.PREFIX + "answered"]["state"], "unanswered")


if __name__ == "__main__":
    unittest.main()
