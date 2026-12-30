"""Gemini custom app compatibility at the resource boundary, without a Google account."""
import json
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
        with patch.dict(core.TOKENS, {"bound": claims, "fresh": claims}):
            status, _, body = discover(1, "bound")
            self.assertEqual(200, status)
            names = sorted(tool["name"] for tool in body["result"]["tools"])
            self.assertIn("recall_preference", names)

            with patch.object(self.issuer, "RequestHandlerClass", UnavailableIssuer):
                status, headers, body = discover(2, "bound")
                self.assertEqual(401, status)
                self.assertIn('error="invalid_token"', headers["WWW-Authenticate"])
                self.assertEqual("invalid_token", body["error"])
                self.assertEqual("the token could not be verified", body["error_description"])
                self.assertNotIn("result", body)
                self.assertEqual([], core.Quipu.calls)

            status, _, body = discover(3, "fresh")
            self.assertEqual(200, status)
            self.assertEqual(names, sorted(tool["name"] for tool in body["result"]["tools"]))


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
