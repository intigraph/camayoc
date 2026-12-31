"""Offline read results through the MCP dispatcher."""
import json
import re
import unittest
from unittest.mock import Mock

from camayoc_cli import quipu
from connector.core import server

LIMIT = 100_000


def encode(value):
    return json.dumps(value, ensure_ascii=False)


class ReadSize(unittest.TestCase):
    def setUp(self):
        url = "http://127.0.0.1"
        config = server.Config(url, url, url, {"sub": "Operator"}, ["urn:example:graph"], clients=["app"],
                               questions=["example", *map(str, range(4000))])
        self.client = quipu.Client(base=url)
        self.connector = server.Connector(config, client_factory=lambda: self.client)

    def read(self, answer, tool="ask", **arguments):
        self.client._request = Mock(side_effect=answer if isinstance(answer, list) else lambda *_: answer)
        params = {"name": "quipu_" + tool, "arguments": arguments or {"name": "example"}}
        reply = self.connector.handle({"id": 1, "method": "tools/call", "params": params}, None)
        result = json.loads(json.dumps(reply))["result"]
        self.assertFalse(result["isError"])
        text = result["content"][0]["text"]
        self.assertLessEqual(len(text), LIMIT)
        data = json.loads(text)
        self.assertEqual(text, encode(result["structuredContent"]))
        return data

    def cut(self, data, returned, received):
        self.assertIs(data["truncated"], True)
        self.assertEqual(data["rows_returned"], returned)
        self.assertEqual(data["rows_received"], received)
        self.assertIn("narrow", data["hint"].lower())

    def test_boundary(self):
        for size in (LIMIT - 1, LIMIT, LIMIT + 1):
            answer = {"query": "example", "columns": ["label"], "rows": [{"label": ""}], "count": 1,
                      "truncated": False}
            answer["rows"][0]["label"] = "界" * (size - len(encode(answer)))
            data = self.read(answer)
            if size <= LIMIT:
                self.assertEqual(data, answer)
            else:
                self.cut(data, 1, 1)
                self.assertTrue(data["rows"][0]["label"].endswith("[shortened]"))

    def test_whole_rows_and_upstream_marks(self):
        rows = [{"index": i, "body": "x" * 1000} for i in range(5000)]
        marks = {"truncated": True, "coverage": {"partial": True}, "scope": ["example"]}
        data = self.read({"columns": ["index", "body"], "rows": rows, **marks})
        count = len(data["rows"])
        self.cut(data, count, len(rows))
        self.assertGreater(count, 1)
        self.assertEqual(data["rows"], rows[:count])
        self.assertGreater(len(encode(dict(data, rows=rows[:count + 1], rows_returned=count + 1))), LIMIT)
        self.assertEqual(server.INCOMPLETE, data["incomplete_note"])
        self.assertFalse({"coverage", "scope"} & set(data))
        self.client._request.assert_called_once_with(
            "/ask", {"name": "example", "params": {}, "graph": "urn:example:graph"})

    def test_search(self):
        """A hit has a short text of its own graphs, so the most hits there can be always fit."""
        iris = [f"urn:example:{i}" for i in range(server.MAX_SEARCH)]
        hits = [{"entity": iri, "graph": "urn:example:graph", "score": 1, "similarity": 1, "text": "other graph"}
                for iri in iris]
        texts = [{"s": iri, "p": "urn:example:p", "o": "😀" * 49000} for iri in iris]
        data = self.read([{"results": hits, "context": {}, "context_results": hits, "insufficient_context": False},
                          {"rows": texts}], "search", query="example", limit=server.MAX_SEARCH)
        self.assertEqual(["results"], list(data))
        self.assertEqual(iris, [hit["entity"] for hit in data["results"]])
        for hit in data["results"]:
            self.assertEqual({"entity", "graph", "score", "text"}, set(hit))
            self.assertTrue(hit["text"].startswith("😀") and hit["text"].endswith("[shortened]"))
        path, body = self.client._request.call_args.args
        self.assertEqual("/query", path)
        self.assertEqual(["<urn:example:graph>"], re.findall(r"FROM (\S+)", body["query"]))

    def test_search_says_when_the_texts_are_not_complete(self):
        hits = [{"entity": "urn:example:1"}, {"entity": "_:blank"}]
        data = self.read([{"results": hits}, {"rows": [], "truncated": True}], "search", query="example")
        self.assertEqual([{**hit, "text": ""} for hit in hits], data["results"])
        self.assertIn("not complete", data["text_note"])

    def test_catalog(self):
        questions = [{"name": str(i), "params": ["query"]} for i in range(4000)]
        data = self.read({"queries": questions}, name="list")
        count = len(data["queries"])
        self.cut(data, count, len(questions))
        self.assertGreater(count, 0)
        self.assertEqual(data["queries"], questions[:count])

    def test_no_rows(self):
        self.assertEqual(self.read({"columns": ["a"], "rows": []}),
                         {"query": "example", "columns": ["a"], "rows": [], "count": 0, "truncated": False})
        data = self.read({"columns": ["abc" * LIMIT], "rows": []})
        self.cut(data, 0, 0)
        self.assertTrue(data["columns"][0].endswith("[shortened]"))

    def test_entity_huge_literal(self):
        row = {"p": "urn:example:text", "o": {"value": '"\n' * LIMIT}}
        data = self.read({"rows": [row]}, "entity", iri="urn:example:item")
        self.cut(data, 1, 1)
        self.assertEqual(data["facts"][0]["p"], row["p"])
        self.assertTrue(data["facts"][0]["o"]["value"].endswith("[shortened]"))

    def test_entity_incomplete_before_local_limit(self):
        marks = {"truncated": True, "coverage": "partial", "scope": "example"}
        data = self.read({"rows": [], **marks}, "entity", iri="urn:example:item")
        self.assertEqual({"iri": "urn:example:item", "graphs": ["urn:example:graph"], "facts": [], "truncated": True,
                          "incomplete_note": server.INCOMPLETE}, data)
