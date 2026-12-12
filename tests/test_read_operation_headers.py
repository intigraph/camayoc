"""Actual adapter entry points declare their read operation on the HTTP wire."""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def bundle():
    modules = {}
    with mock.patch.dict(sys.modules):
        for name in ("planes", "blocked_by", "change_adapter", "review_due",
                     "ingest_filesystem", "ingest_transcript_sessions"):
            spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            modules[name] = module
    return modules


class ReadOperationTests(unittest.TestCase):
    def setUp(self):
        self.modules = bundle()
        self.planes = self.modules["planes"]
        self.seen = []
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(self.planes, "auth_token", return_value=None))
        self.stack.enter_context(mock.patch.object(self.planes, "provenance_headers", return_value={}))
        self.stack.enter_context(mock.patch.object(self.planes.urllib.request, "urlopen", self.receive))

    def receive(self, request, **_kwargs):
        self.seen.append(request)
        return io.BytesIO(b'{"rows": [], "truncated": false}')

    def test_optional_transport_operation_preserves_body_and_client(self):
        body = {"sparql": "SELECT ?s WHERE { ?s ?p ?o } LIMIT 1"}
        self.planes._post("/query", body, client="test", operation="poll")
        self.assertEqual(self.seen[0].get_header("X-quipu-operation"), "poll")
        self.assertEqual(self.seen[0].get_header("X-quipu-client"), "test")
        self.assertEqual(json.loads(self.seen[0].data), body)
        self.planes._post("/query", body, client="test")
        self.assertIsNone(self.seen[1].get_header("X-quipu-operation"))

    def test_change_protocol_modes_reach_real_transport_with_exact_cost(self):
        ca = self.modules["change_adapter"]
        cases = [
            ({"discover": True}, "reconcile"),
            ({"full": True}, "reconcile"),
            ({"route": [{"entity": "urn:changed"}]}, "change-follow"),
            ({"changes": [{"entity": "urn:changed"}]}, "change-follow"),
            ({"items": ["urn:deadline"]}, "poll"),
        ]
        for mode, expected in cases:
            with self.subTest(mode=mode):
                self.seen.clear()
                stdout = io.StringIO()
                request = {"now": 1000, "budget": {"max_requests": 1}, **mode}

                def evaluate(_kind, post, _request):
                    return post("/query", {"sparql": "SELECT ?s WHERE { ?s ?p ?o } LIMIT 1"})

                with mock.patch.object(ca, "evaluate", evaluate), \
                     mock.patch.object(ca.time, "sleep"), \
                     mock.patch.object(sys, "stdin", io.StringIO(json.dumps(request))), \
                     contextlib.redirect_stdout(stdout):
                    self.assertEqual(ca.main("review"), 0)
                self.assertEqual(len(self.seen), 1)
                self.assertEqual(self.seen[0].get_header("X-quipu-operation"), expected)
                self.assertEqual(self.seen[0].get_header("X-quipu-client"), "chaski-adapter")
                self.assertEqual(json.loads(stdout.getvalue())["cost"]["quipu_requests"], 1)

    def test_scheduled_ingress_reads_declare_reconciliation(self):
        transcripts = self.modules["ingest_transcript_sessions"]
        self.assertEqual(transcripts.query("SELECT ?s WHERE { ?s ?p ?o } LIMIT 1"), [])
        request = self.seen.pop()
        self.assertEqual(request.get_header("X-quipu-operation"), "reconcile")
        self.assertEqual(request.get_header("X-quipu-client"), "camayoc-transcripts")

        filesystem = self.modules["ingest_filesystem"]
        def count(request, **_kwargs):
            self.seen.append(request)
            return io.BytesIO(b'{"rows": [{"n": 2}]}')
        with mock.patch.object(self.planes.urllib.request, "urlopen", count):
            self.assertEqual(filesystem.prior_collection_count("export-test"), 2)
        request = self.seen.pop()
        self.assertEqual(request.get_header("X-quipu-operation"), "reconcile")
        self.assertEqual(request.get_header("X-quipu-client"), "camayoc-ingress")
        self.assertIn("graph", json.loads(request.data))

    def test_legacy_population_and_single_item_reads_are_distinct(self):
        for name, args, expected in [
            ("blocked_by", [], "reconcile"),
            ("blocked_by", ["--item", "test-1"], "show"),
            ("review_due", [], "reconcile"),
        ]:
            with self.subTest(name=name, args=args):
                self.seen.clear()
                module = self.modules[name]

                def evaluate(post, **_kwargs):
                    post("/query", {"sparql": "SELECT ?s WHERE { ?s ?p ?o } LIMIT 1"})
                    return []

                with mock.patch.object(module, "evaluate", evaluate), \
                     contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(module.main(args), 0)
                self.assertEqual(len(self.seen), 1)
                self.assertEqual(self.seen[0].get_header("X-quipu-operation"), expected)


if __name__ == "__main__":
    unittest.main()
