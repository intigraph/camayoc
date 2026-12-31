"""Offline tests for the chat-app connector core (connector/core/server.py).

The issuer's introspection endpoint and Quipu are real local HTTP stubs, and
the connector runs as a real HTTP server, so each case goes over the wire:
A1 unauthenticated refusal, A7 refuse-not-queue, A8 read scope that excludes
the job-search graph, A9 a different identity refused.
"""
import http.server
import importlib.util
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from camayoc_cli import memory, offline

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("connector_core_server", ROOT / "connector/core/server.py")
front = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = front
_spec.loader.exec_module(front)

RESOURCE = "https://memory.example.test/mcp"
ISSUER = "https://issuer.example.test"
ALLOWED = ["urn:quipu:graph:root", "https://camayoc.local/plane/declared"]
TOKENS = {
    "good": {"active": True, "iss": ISSUER, "aud": RESOURCE, "sub": "op-1", "client_id": "chat-app"},
    "stranger": {"active": True, "iss": ISSUER, "aud": RESOURCE, "sub": "someone-else", "client_id": "chat-app"},
    "other-aud": {"active": True, "iss": ISSUER, "aud": "https://elsewhere.test/mcp", "sub": "op-1"},
    "other-iss": {"active": True, "iss": "https://evil.test", "aud": RESOURCE, "sub": "op-1"},
    "expired": {"active": True, "iss": ISSUER, "aud": [RESOURCE], "sub": "op-1", "exp": 1},
    "inactive": {"active": False},
}


def _serve(handler):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class Issuer(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        claims = dict(TOKENS.get(form.get("token", [""])[0], {"active": False}))
        if claims.get("active") and "exp" not in claims:
            claims["exp"] = int(time.time()) + 600
        out = json.dumps(claims).replace("Infinity", "1e999").encode()  # valid JSON that reads as infinity
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class Quipu(http.server.BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        Quipu.calls.append((self.path, body))
        out = {"/search": {"results": []}, "/ask": {"columns": [], "rows": [], "queries": []},
               "/query": {"rows": []}}.get(self.path, {"error": "unexpected"})
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ConnectorCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.issuer = _serve(Issuer)
        cls.quipu = _serve(Quipu)

    @classmethod
    def tearDownClass(cls):
        for srv in (cls.issuer, cls.quipu):
            srv.shutdown()
            srv.server_close()

    def setUp(self):
        Quipu.calls.clear()
        self.state = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {
            "QUIPU_SERVER": f"http://127.0.0.1:{self.quipu.server_address[1]}",
            "QUIPU_AUTH_TOKEN": "", "QUIPU_AUTH_TOKEN_FILE": os.devnull,
            "XDG_STATE_HOME": self.state.name}, clear=False)
        self.env.start()
        self.config = front.Config(
            resource=RESOURCE, issuer=ISSUER,
            introspection_url=f"http://127.0.0.1:{self.issuer.server_address[1]}/introspect",
            subjects={"op-1": "Stiwi"}, clients=["chat-app"], read_graphs=list(ALLOWED), port=0,
            questions=["entity_facts"])
        self.server = front.build(self.config)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.env.stop()
        self.state.cleanup()

    def post(self, msg, token="good", path="/mcp", headers=None):
        data = json.dumps(msg).encode()
        req = urllib.request.Request(self.url + path, data=data, method="POST",
                                     headers={"Content-Type": "application/json", **(headers or {})})
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = resp.read()
                return resp.status, dict(resp.headers), json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            body = exc.read()
            return exc.code, dict(exc.headers), json.loads(body) if body else None

    def call(self, name, arguments, token="good"):
        status, _, body = self.post({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                     "params": {"name": name, "arguments": arguments}}, token)
        self.assertEqual(200, status)
        return body["result"]


class AuthenticationA1(ConnectorCase):
    def test_unauthenticated_post_is_401_pointing_at_resource_metadata(self):
        status, headers, _ = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token=None)
        self.assertEqual(401, status)
        self.assertIn('resource_metadata="https://memory.example.test/.well-known/oauth-protected-resource"',
                      headers["WWW-Authenticate"])
        self.assertTrue(headers["WWW-Authenticate"].startswith("Bearer "))

    def test_resource_metadata_names_resource_and_issuer(self):
        for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            with urllib.request.urlopen(self.url + path, timeout=10) as resp:
                meta = json.loads(resp.read())
            self.assertEqual(RESOURCE, meta["resource"])
            self.assertEqual([ISSUER], meta["authorization_servers"])

    def test_bad_tokens_are_401_invalid_token_and_strangers_403(self):
        for token in ("nonsense", "inactive", "other-aud", "other-iss", "expired"):
            status, headers, _ = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token)
            self.assertEqual(401, status, token)
            self.assertIn('error="invalid_token"', headers["WWW-Authenticate"], token)
        status, headers, _ = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, "stranger")
        self.assertEqual(403, status)

    def test_unreachable_issuer_fails_closed(self):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        with patch.object(self.config, "introspection_url", f"http://127.0.0.1:{closed_port()}/i"):
            with patch.object(self.server.connector, "introspector", front.Introspector(self.config)):
                status, headers, _ = self.post(request)
                self.assertEqual(503, status)
                self.assertNotIn("WWW-Authenticate", headers)
                self.assertEqual([], Quipu.calls)
        self.assertEqual(200, self.post(request)[0])

    def test_stateless_json_transport(self):
        status, headers, body = self.post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                           "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(200, status)
        self.assertTrue(headers["Content-Type"].startswith("application/json"))
        self.assertNotIn("Mcp-Session-Id", headers)
        self.assertEqual("camayoc-connector", body["result"]["serverInfo"]["name"])
        status, _, body = self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((202, None), (status, body))
        status, _, body = self.post({"jsonrpc": "2.0", "id": 2, "method": "server/discover"})
        self.assertEqual(-32601, body["error"]["code"])
        status, _, body = self.post([{"jsonrpc": "2.0", "id": 3, "method": "ping"}])
        self.assertEqual(400, status)
        req = urllib.request.Request(self.url + "/mcp", method="GET")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(405, caught.exception.code)

    def test_foreign_origin_is_refused(self):
        status, _, _ = self.post({"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                 headers={"Origin": "https://evil.test"})
        self.assertEqual(403, status)
        status, _, _ = self.post({"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                 headers={"Origin": "https://claude.ai"})
        self.assertEqual(200, status)

    def test_every_tool_is_annotated_and_no_raw_quipu_write_or_query(self):
        _, _, body = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools = {t["name"]: t for t in body["result"]["tools"]}
        self.assertEqual({"quipu_search", "quipu_ask", "quipu_entity"},
                         {n for n in tools if n.startswith("quipu_")})
        for name, tool in tools.items():
            notes = tool["annotations"]
            self.assertTrue(notes["title"], name)
            # Every record_ tool can take a current record out of recall. declare_decision never does.
            self.assertEqual(name.startswith("record_"), notes["destructiveHint"], name)
            self.assertEqual(not name.startswith(("record_", "declare_")), notes["readOnlyHint"], name)
        self.assertNotIn("person", tools["record_preference"]["inputSchema"]["required"])
        self.assertNotIn("by", tools["record_decision"]["inputSchema"]["required"])


class RefuseNotQueueA7(ConnectorCase):
    def test_unreachable_quipu_write_errors_and_queues_nothing(self):
        os.environ["QUIPU_SERVER"] = f"http://127.0.0.1:{closed_port()}"
        queue = offline.queue_path()
        before = offline.queue_length()
        with patch.object(memory, "record_or_queue", side_effect=AssertionError("queued")) as rq, \
                patch.object(memory, "enqueue", side_effect=AssertionError("queued")) as eq:
            result = self.call("record_preference", {"topic": "tea", "prefers": "green tea", "context": "chat"})
        rq.assert_not_called()
        eq.assert_not_called()
        self.assertTrue(result["isError"])
        text = result["content"][0]["text"]
        self.assertIn("unreachable", text)
        self.assertIn("Nothing was queued", text)
        self.assertEqual(before, offline.queue_length())
        self.assertFalse(queue.exists())


class ReadScopeA8(ConnectorCase):
    def test_search_is_scoped_to_the_allowlist_only(self):
        result = self.call("quipu_search", {"query": "job application"})
        self.assertFalse(result["isError"])
        [(path, body)] = Quipu.calls
        self.assertEqual("/search", path)
        self.assertEqual(ALLOWED, body["graphs"])
        self.assertNotIn("all_graphs", body)
        self.assertNotIn(front.JOB_SEARCH_GRAPH, json.dumps(body))

    def test_job_search_graph_is_refused_before_quipu_is_asked(self):
        for name, args in (("quipu_search", {"query": "x", "graph": front.JOB_SEARCH_GRAPH}),
                           ("quipu_ask", {"name": "list", "graph": front.JOB_SEARCH_GRAPH})):
            result = self.call(name, args)
            self.assertTrue(result["isError"], name)
            self.assertIn("outside this connector's read scope", result["content"][0]["text"])
        self.assertEqual([], Quipu.calls)

    def test_catalog_annotations_are_stable_across_a_refused_graph_read(self):
        def catalog():
            status, _, body = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(200, status)
            tools = body["result"]["tools"]
            normalized = {tool["name"]: tool["annotations"] for tool in tools}
            self.assertEqual(len(tools), len(normalized), "duplicate tool name")
            return normalized

        refused = "https://example.test/graph/out-of-scope"
        before = catalog()
        for name, args in (("quipu_search", {"query": "x"}), ("quipu_ask", {"name": "list"})):
            with self.subTest(tool=name):
                Quipu.calls.clear()
                self.assertTrue(before[name]["readOnlyHint"])
                result = self.call(name, {**args, "graph": refused})
                self.assertTrue(result["isError"])
                self.assertIn("outside this connector's read scope", result["content"][0]["text"])
                self.assertEqual(before, catalog())
                self.assertEqual([], Quipu.calls)

                # Control: the same read reaches the backend when its graph is allowed.
                self.assertFalse(self.call(name, {**args, "graph": ALLOWED[1]})["isError"])
                [(_, body)] = Quipu.calls
                self.assertIn(ALLOWED[1], json.dumps(body))
                self.assertNotIn(refused, json.dumps(body))
                self.assertEqual(before, catalog())

    def test_ask_always_carries_an_allowlisted_graph(self):
        self.call("quipu_ask", {"name": "entity_facts", "params": {"iri": "urn:x"}})
        self.call("quipu_ask", {"name": "entity_facts", "graph": ALLOWED[1]})
        self.assertEqual([ALLOWED[0], ALLOWED[1]], [b["graph"] for _, b in Quipu.calls])

    def test_entity_reads_only_from_allowlisted_graphs(self):
        self.call("quipu_entity", {"iri": "urn:example:thing"})
        [(path, body)] = Quipu.calls
        self.assertEqual("/query", path)
        froms = [part.split(">")[0] for part in body["query"].split("FROM <")[1:]]
        self.assertEqual(ALLOWED, froms)
        self.assertNotIn("GRAPH", body["query"])
        result = self.call("quipu_entity", {"iri": "urn:x> } UNION { ?s ?p ?o"})
        self.assertTrue(result["isError"])
        self.assertEqual(1, len(Quipu.calls))

    def test_job_search_graph_can_never_be_allowlisted(self):
        with self.assertRaisesRegex(front.ConfigError, "job-search"):
            front.Config(resource=RESOURCE, issuer=ISSUER, introspection_url="http://x/i",
                         subjects={"op-1": "Stiwi"}, clients=["chat-app"],
                         read_graphs=[*ALLOWED, front.JOB_SEARCH_GRAPH])
        env = {"CONNECTOR_RESOURCE": RESOURCE, "CONNECTOR_ISSUER": ISSUER,
               "CONNECTOR_INTROSPECTION_URL": "http://x/i", "CONNECTOR_SUBJECTS": "op-1=Stiwi",
               "CONNECTOR_CLIENTS": "chat-app",
               "CONNECTOR_READ_GRAPHS": f"{ALLOWED[0]},{front.JOB_SEARCH_GRAPH}",
               "CONNECTOR_DENY_GRAPHS": ""}
        with self.assertRaisesRegex(front.ConfigError, "job-search"):
            front.Config.from_env(env)


class IdentityA9(ConnectorCase):
    def test_a_different_identity_is_refused_and_nothing_is_written(self):
        with patch.object(memory, "record") as record:
            for name, field, other in (("record_preference", "person", "SomeoneElse"),
                                       ("record_decision", "by", "https://example.test/person/eve"),
                                       ("record_directive", "issuedBy", ["Stiwi", "hammond"])):
                result = self.call(name, {field: other, "topic": "t"})
                self.assertTrue(result["isError"], name)
                self.assertIn("must be the signed-in operator", result["content"][0]["text"])
        record.assert_not_called()
        self.assertEqual([], Quipu.calls)

    def test_identity_is_stamped_from_the_token_with_connector_provenance(self):
        seen = []

        def fake_record(entity_name, values, **kwargs):
            seen.append((entity_name, values, kwargs))
            return memory.Outcome(0, ["recorded"], {"iri": "urn:x", "status": "recorded"})

        with patch.object(memory, "record", side_effect=fake_record):
            self.assertFalse(self.call("record_preference", {"topic": "tea", "prefers": "green"})["isError"])
            self.assertFalse(self.call("record_directive", {"issuedBy": "Stiwi", "appliesTo": "crew", "topic": "t",
                                                            "rule": "a", "verbatim": "a"})["isError"])
        self.assertEqual("Stiwi", seen[0][1]["person"])
        self.assertEqual("Stiwi", seen[1][1]["issuedBy"])
        for _, _, kwargs in seen:
            self.assertEqual("camayoc-connector", memory.agent_name(kwargs["env"]))
            self.assertTrue(kwargs["source"].startswith("camayoc:connector "))


class HandoffAgents(ConnectorCase):
    HANDOFF = {"agent": "press-bot", "next": ["demo-1"]}

    def tools(self):
        _, _, body = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        return {t["name"]: t for t in body["result"]["tools"]}

    def test_without_a_list_the_tool_is_not_offered(self):
        self.assertNotIn("record_handoff", self.tools())
        self.assertIn("recall_handoff", self.tools())
        with patch.object(memory, "record") as record:
            result = self.call("record_handoff", self.HANDOFF)
        self.assertTrue(result["isError"])
        self.assertIn("Not recorded", result["content"][0]["text"])
        record.assert_not_called()
        self.assertEqual([], Quipu.calls)

    def test_only_a_listed_agent_reaches_the_store(self):
        self.config.handoff_agents = ["press-bot", "https://example.test/agent/ink"]
        self.assertEqual(self.config.handoff_agents,
                         self.tools()["record_handoff"]["inputSchema"]["properties"]["agent"]["enum"])
        with patch.object(memory, "record", return_value=memory.Outcome(0, ["recorded"])) as record:
            for agent in ("someone-else", "Press-bot", "press-bot2", "https://example.test/press-bot", "ink", "",
                          None, 7, ["press-bot"], ["press-bot", "someone-else"], "press-bot> } #"):
                with self.subTest(agent=agent):
                    result = self.call("record_handoff", {**self.HANDOFF, "agent": agent})
                    self.assertTrue(result["isError"])
                    self.assertIn("press-bot, https://example.test/agent/ink", result["content"][0]["text"])
            record.assert_not_called()
            self.assertEqual([], Quipu.calls)
            for agent in ("press-bot", memory.ns() + "press-bot", "https://example.test/agent/ink"):
                self.assertFalse(self.call("record_handoff", {**self.HANDOFF, "agent": agent})["isError"], agent)
        self.assertEqual(3, record.call_count)

    def test_the_list_comes_from_the_environment_and_a_bad_name_does_not_start(self):
        env = {"CONNECTOR_RESOURCE": RESOURCE, "CONNECTOR_ISSUER": ISSUER,
               "CONNECTOR_INTROSPECTION_URL": "http://x/i", "CONNECTOR_SUBJECTS": "op-1=Stiwi",
               "CONNECTOR_CLIENTS": "chat-app",
               "CONNECTOR_READ_GRAPHS": ALLOWED[0]}
        self.assertEqual([], front.Config.from_env(env).handoff_agents)
        env["CONNECTOR_HANDOFF_AGENTS"] = "press-bot, ink-bot"
        self.assertEqual(["press-bot", "ink-bot"], front.Config.from_env(env).handoff_agents)
        env["CONNECTOR_HANDOFF_AGENTS"] = "press bot"
        with self.assertRaisesRegex(front.ConfigError, "handoff agent"):
            front.Config.from_env(env)


if __name__ == "__main__":
    unittest.main()
