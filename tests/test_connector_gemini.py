"""Gemini custom app compatibility at the resource boundary, without a Google account."""
import json
import os
import urllib.request
from unittest.mock import patch

import test_connector_core as core
import test_connector_writes as writes
from quipu_bin_guard import requires_quipu_memory_server


class GeminiStaticClient(core.ConnectorCase):
    def test_discovery_and_token_after_google_relay(self):
        # Model the two possible introspection results after a static client exchange.
        # The relay returns the code to Google. No callback goes to the MCP server.
        client = "synthetic-gemini"
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        status, headers, _ = self.post(request, token=None)
        self.assertEqual(401, status)
        self.assertIn(f'resource_metadata="{self.config.metadata_url}"', headers["WWW-Authenticate"])
        with urllib.request.urlopen(self.url + core.front.METADATA_PATH, timeout=5) as response:
            metadata = json.load(response)
        self.assertEqual([core.ISSUER], metadata["authorization_servers"])
        self.assertEqual(core.RESOURCE, metadata["resource"])

        claims = core.TOKENS["good"]
        with patch.dict(core.TOKENS, {
            "client-only": {**claims, "aud": [client]},
            "bound": {**claims, "aud": [client, metadata["resource"]]},
        }):
            self.assertEqual(401, self.post(request, token="client-only")[0])
            status, _, body = self.post(request, token="bound")
            self.assertEqual(200, status)
            names = {tool["name"] for tool in body["result"]["tools"]}
            self.assertTrue({"recall_preference", "record_preference", "record_decision", "decision_status"} <= names)

        write = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "record_preference", "arguments": {
                     "topic": "press-run", "context": "chat", "prefers": "Blue ink"}}}
        self.assertEqual(403, self.post(write, token="stranger")[0])
        self.assertEqual([], core.Quipu.calls)

    def test_discovery_recovers_after_issuer_outage(self):
        class UnavailableIssuer(core.Issuer):
            def do_POST(self):
                self.send_error(503)

        def discover(request_id, token):
            return self.post({"jsonrpc": "2.0", "id": request_id, "method": "tools/list"}, token)

        claims = {**core.TOKENS["good"], "aud": ["synthetic-gemini", core.RESOURCE]}
        with patch.dict(core.TOKENS, {"bound": claims}):
            status, _, body = discover(1, "bound")
            self.assertEqual(200, status)
            names = sorted(tool["name"] for tool in body["result"]["tools"])
            self.assertIn("recall_preference", names)

            with patch.object(self.issuer, "RequestHandlerClass", UnavailableIssuer):
                status, headers, body = discover(2, "bound")
                self.assertEqual(503, status)
                self.assertNotIn("WWW-Authenticate", headers)
                self.assertGreater(int(headers["Retry-After"]), 0)
                self.assertNotIn("result", body)
                self.assertEqual([], core.Quipu.calls)

            status, _, body = discover(3, "bound")
            self.assertEqual(200, status)
            self.assertEqual(names, sorted(tool["name"] for tool in body["result"]["tools"]))

    def test_scoped_reads_survive_refused_operator_change(self):
        claims = {**core.TOKENS["good"], "aud": ["synthetic-gemini", core.RESOURCE]}
        subjects = self.config.subjects.copy()

        def read(query):
            result = self.call("quipu_search", {"query": query}, token="bound")
            self.assertFalse(result["isError"], result)
            path, request = core.Quipu.calls[-1]
            self.assertEqual("/search", path)
            self.assertEqual(query, request["query"])
            self.assertEqual(core.ALLOWED, request["graphs"])
            self.assertNotIn("all_graphs", request)

        with patch.dict(core.TOKENS, {"bound": claims}):
            status, _, body = self.post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                         "params": {"protocolVersion": "2025-06-18"}}, token="bound")
            self.assertEqual(200, status)
            self.assertIn("result", body)
            status, _, _ = self.post({"jsonrpc": "2.0", "method": "notifications/initialized"},
                                     token="bound")
            self.assertEqual(202, status)

            read("press-run")
            with patch.object(core.memory, "record") as record:
                refused = self.call("record_preference", {
                    "person": "Other", "topic": "press-run", "context": "chat", "prefers": "Blue ink"
                }, token="bound")
            self.assertTrue(refused["isError"], refused)
            self.assertIn("must be the signed-in operator", refused["content"][0]["text"])
            record.assert_not_called()
            self.assertEqual(1, len(core.Quipu.calls))
            read("ink")
            self.assertEqual(2, len(core.Quipu.calls))
            self.assertEqual(subjects, self.config.subjects)


@requires_quipu_memory_server
class GeminiScratchSession(writes.ScratchStore):
    def test_operator_readback_and_unsigned_proposal(self):
        ruling = writes.memory.record(
            "decision", {**writes.DECISION, "about": self.about, "decidedIn": None,
                         "by": "Operator", "chose": "Web only"}, env={"QUIPU_AGENT": "test"})
        self.assertEqual(0, ruling.code, ruling.lines)
        known = self.call("recall_decision", {"about": self.about})
        self.assertFalse(known["isError"], known)
        self.assertIn(ruling.data["iri"], known["content"][0]["text"])
        self.assertIn("Web only", known["content"][0]["text"])

        args = {"topic": "press-run", "context": "chat", "prefers": "Blue ink"}
        self.assertTrue(self.call("record_preference", {**args, "person": "Other"})["isError"])
        result = self.call("record_preference", args)
        self.assertFalse(result["isError"], result)
        recall = self.call("recall_preference", {"person": "Operator", "context": "chat"})
        self.assertFalse(recall["isError"], recall)
        self.assertEqual(["Blue ink"], [row["body"] for row in recall["structuredContent"]["rows"]])

        proposal = self.propose()
        iri = proposal["iri"]
        self.assertEqual([proposal["card"]], [card["id"] for card in self.cards()])
        self.assertTrue(self.call("declare_decision", {"iri": iri})["isError"])
        status = self.status(iri)
        self.assertEqual(("proposed", False), (status["status"], status["signed"]))
        self.assertEqual({}, self.facts(iri, "declared"))

    # Preferences are keyed by person and topic, so each test registers its own topic. It also
    # uses its own context, so a recall in that context returns this test's records only.
    LATER = "2031-01-01T00:00:00Z"

    def gemini(self, name, arguments):
        return self.call(name, arguments, token="bound")

    def record_original(self, context):
        """Connect the synthetic Gemini client and record one preference with it."""
        claims = {**core.TOKENS["good"], "aud": ["synthetic-gemini", core.RESOURCE]}
        tokens = patch.dict(core.TOKENS, {"bound": claims})
        tokens.start()
        self.addCleanup(tokens.stop)
        topic = f"gemini-ink-{self.n}"
        self.api("/knot", {"actor": "test", "turtle": (
            f'<{writes.A}mem/topic/{topic}> a <{writes.A}MemoryTopic> ; <{writes.LABEL}> "{topic}" .')})
        wish = {"topic": topic, "context": context, "prefers": "Black ink"}
        result = self.gemini("record_preference", wish)
        self.assertFalse(result["isError"], result)
        return wish, result["structuredContent"]["iri"]

    def recalled(self, context):
        result = self.gemini("recall_preference", {"person": "Operator", "context": context})
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]["rows"]

    def test_a_conflicting_preference_that_names_no_record_changes_nothing(self):
        wish, original = self.record_original("document")
        before, watermark = self.recalled("document"), self.api("/watermark")
        self.assertEqual([(original, "Black ink")], [(row["iri"], row["body"]) for row in before])

        with patch.dict(os.environ, {"CAMAYOC_NOW": self.LATER}):
            refused = self.gemini("record_preference", {**wish, "prefers": "Blue ink"})
        self.assertTrue(refused["isError"], refused)
        text = refused["content"][0]["text"]
        for part in ("Nothing was written", "Black ink", f"supersede set to exactly {original}"):
            self.assertIn(part, text)
        self.assertEqual(("exists", original, "Black ink"),
                         tuple(refused["structuredContent"][k] for k in ("status", "iri", "text")))

        self.assertEqual(watermark, self.api("/watermark"), "the store has a new transaction")
        self.assertEqual(before, self.recalled("document"))

    def test_the_named_preference_is_replaced_for_the_same_client_without_a_card(self):
        wish, original = self.record_original("email")
        _, _, listed = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token="bound")
        [tool] = [t for t in listed["result"]["tools"] if t["name"] == "record_preference"]
        self.assertIn("supersede", tool["inputSchema"]["properties"])
        self.assertNotIn("supersede", tool["inputSchema"]["required"])

        def card_graphs():
            return [self.rows(f"GRAPH <{writes.B[name]}> {{ ?s ?p ?o }}") for name in ("requestGraph", "answerGraph")]

        cards = card_graphs()
        change = {**wish, "prefers": "Blue ink"}
        with patch.dict(os.environ, {"CAMAYOC_NOW": self.LATER}):
            refused = self.gemini("record_preference", change)
            self.assertTrue(refused["isError"], refused)
            named = refused["structuredContent"]["iri"]
            self.assertEqual(original, named)
            replaced = self.gemini("record_preference", {**change, "supersede": named})
        self.assertFalse(replaced["isError"], replaced)
        outcome = replaced["structuredContent"]
        self.assertEqual(("superseded", original), (outcome["status"], outcome["supersedes"]))
        self.assertNotEqual(original, outcome["iri"])

        self.assertEqual([(outcome["iri"], "Blue ink")],
                         [(row["iri"], row["body"]) for row in self.recalled("email")])
        self.assertEqual(outcome["iri"], self.facts(original, "declared")[writes.A + "supersededBy"])
        self.assertEqual("declared", self.facts(outcome["iri"], "declared")[writes.A + "sourceKind"])
        self.assertEqual([], self.cards())
        self.assertEqual(cards, card_graphs())
