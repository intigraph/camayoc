"""Offline rehearsal for a private ChatGPT plugin. No captured client traffic."""
import http.client
import json
import os
import select
import urllib.error
import urllib.request
from unittest.mock import Mock, call, patch

from pyoxigraph import NamedNode, RdfFormat, Store

import test_connector_core as core
from camayoc_cli import memory, planes, quipu


def store_client(store):
    """A Quipu client whose reads and writes run against an in-memory store."""
    def query(sparql, **kwargs):
        rows = store.query(sparql)
        return [{v.value: row[v].value for v in rows.variables if row[v] is not None}
                for row in rows]

    def knot(turtle, graph, actor, source):
        store.load(turtle, RdfFormat.TURTLE, to_graph=NamedNode(graph))

    def request(path, body):
        assert path == "/update", path
        before = len(store)
        store.update(body["update"])
        return {"asserted": len(store) - before}

    guarded = quipu.Client("http://127.0.0.1:9")
    guarded._request = request
    client = Mock(spec=quipu.Client)
    client.query.side_effect = query
    client.write_if.side_effect = guarded.write_if
    client.knot.side_effect = knot
    client.ask.side_effect = quipu.QuipuError("unknown stored query")
    return client


TOPIC = "https://example.test/topic/layout"
# Tool -> arguments of a first record, and a field with another answer to the same question.
REPLACEABLE = {
    "record_directive": ({"topic": TOPIC, "appliesTo": "crew", "rule": "Use indigo headings",
                          "verbatim": "Please use indigo headings."}, "rule", "Use black headings"),
    "record_preference": ({"topic": TOPIC, "context": "chat", "prefers": "Use indigo headings"},
                          "prefers", "Use black headings"),
    "record_reference": ({"topic": TOPIC, "subject": "Operator", "locator": "https://example.test/one"},
                         "locator", "https://example.test/two"),
}


def memory_store():
    """A store that knows the operator and the topic."""
    store = Store()
    store.load(f'<{memory.to_iri("Operator")}> a <{memory.ns()}Person> . '
               f'<{TOPIC}> a <{memory.ns()}MemoryTopic> .',
               RdfFormat.TURTLE, to_graph=NamedNode(quipu.ROOT_GRAPH))
    return store


class ChatGPTConnector(core.ConnectorCase):
    def setUp(self):
        super().setUp()
        self.config.subjects["op-1"] = "Operator"

    def discover(self):
        """Initialize as the plugin does, then return the listed tools by name."""
        status, _, reply = self.post({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "chatgpt-rehearsal", "version": "1"}},
        }, headers={"Accept": "application/json, text/event-stream"})
        self.assertEqual(200, status)
        self.assertIn("tools", reply["result"]["capabilities"])
        self.assertEqual(202, self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})[0])
        status, _, reply = self.post({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(200, status)
        return {t["name"]: t for t in reply["result"]["tools"]}

    def test_private_plugin_scan(self):
        scan = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
        status, headers, _ = self.post(scan, token=None)
        self.assertEqual(401, status)
        self.assertIn("resource_metadata=", headers["WWW-Authenticate"])
        tools = self.discover()
        for name in ("recall_preference", "decision_status", "record_preference",
                     "record_decision", "declare_decision"):
            self.assertEqual(name in ("recall_preference", "decision_status"),
                             tools[name]["annotations"]["readOnlyHint"], name)
            self.assertEqual("object", tools[name]["inputSchema"]["type"])
        self.assertNotIn("person", tools["record_preference"]["inputSchema"]["required"])
        # Only these tools take the IRI of the record to replace, and none of them needs it.
        self.assertEqual(set(REPLACEABLE),
                         {name for name, tool in tools.items() if "supersede" in tool["inputSchema"]["properties"]})
        for name in REPLACEABLE:
            schema = tools[name]["inputSchema"]
            self.assertEqual("string", schema["properties"]["supersede"]["type"], name)
            self.assertIn("exact IRI", schema["properties"]["supersede"]["description"], name)
            self.assertNotIn("supersede", schema["required"], name)

    def test_a_record_needs_no_replacement_target(self):
        store = memory_store()
        with patch.object(self.server.connector, "client_factory", lambda: store_client(store)):
            tools = self.discover()
            for name, (args, field, text) in REPLACEABLE.items():
                with self.subTest(tool=name):
                    schema = tools[name]["inputSchema"]
                    self.assertLessEqual(set(schema["required"]), set(args))
                    self.assertLessEqual(set(args), set(schema["properties"]))
                    before = len(store)
                    created = self.call(name, args)
                    self.assertFalse(created["isError"], created)
                    self.assertEqual("recorded", created["structuredContent"]["status"])
                    self.assertGreater(len(store), before)

                    # A different answer writes nothing and names the discovered argument.
                    before = set(store)
                    refused = self.call(name, {**args, field: text})
                    self.assertTrue(refused["isError"])
                    self.assertIn(f"supersede set to exactly {created['structuredContent']['iri']}",
                                  refused["content"][0]["text"])
                    self.assertEqual(before, set(store))

    def test_annotations_after_reinitialization_agree_with_what_the_tools_do(self):
        store = memory_store()
        newer = NamedNode(memory.ns() + "supersededBy")
        client = store_client(store)
        # Writes use the connector's client; recall makes its own.
        with patch.object(self.server.connector, "client_factory", lambda: client), \
                patch.object(quipu, "Client", return_value=client):
            first = self.discover()
            with patch.dict(os.environ, {"CAMAYOC_NOW": "2026-01-01T00:00:01Z"}):
                created = {name: self.call(name, args) for name, (args, _, _) in REPLACEABLE.items()}
            tools = self.discover()
            self.assertEqual(first, tools)
            replacing = {name for name, tool in tools.items() if "supersede" in tool["inputSchema"]["properties"]}
            self.assertEqual(set(REPLACEABLE), replacing)
            for name, (args, field, text) in REPLACEABLE.items():
                recall = name.replace("record_", "recall_")
                filters = {k: args[k] for k in ("appliesTo", "context", "subject") if k in args}
                with self.subTest(tool=name):
                    old = created[name]["structuredContent"]["iri"]
                    notes = tools[recall]["annotations"]
                    self.assertEqual((True, False), (notes["readOnlyHint"], notes["destructiveHint"]))
                    before = set(store)
                    self.assertIn(args[field], self.call(recall, filters)["content"][0]["text"])
                    self.assertEqual(before, set(store), "recall changed the store")

                    notes = tools[name]["annotations"]
                    self.assertEqual((False, True), (notes["readOnlyHint"], notes["destructiveHint"]))
                    replaced = self.call(name, {**args, field: text, "supersede": old})
                    self.assertFalse(replaced["isError"], replaced)
                    new = replaced["structuredContent"]["iri"]
                    self.assertEqual([NamedNode(new)], [q.object for q in store.quads_for_pattern(
                        NamedNode(old), newer, None, None)])

                    # The old answer has left recall, which is why the tool is marked destructive.
                    shown = self.call(recall, filters)["content"][0]["text"]
                    self.assertIn(text, shown)
                    self.assertNotIn(args[field], shown)

    def test_expiry_reauthorization_and_operator_change_after_initialize(self):
        self.config.subjects.update({"op-1": "Alpha", "op-2": "Beta"})
        tokens = {
            "alpha": {**core.TOKENS["good"], "exp": 100},
            "alpha-fresh": {**core.TOKENS["good"], "exp": 200},
            "beta": {**core.TOKENS["good"], "sub": "op-2", "exp": 200},
        }
        now = 99
        self.server.connector.introspector.clock = lambda: now

        def write(request_id, token, prefers, **extra):
            args = {"topic": "https://example.test/topic/layout", "context": "chat",
                    "prefers": prefers, **extra}
            msg = {"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                   "params": {"name": "record_preference", "arguments": args}}
            request = urllib.request.Request(
                self.url + "/mcp", data=json.dumps(msg).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
            try:
                response = urllib.request.urlopen(request, timeout=10)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                return response.status, response.headers, json.load(response)

        def assert_expired(request_id):
            status, headers, body = write(request_id, "alpha", "expired")
            self.assertEqual(401, status)
            self.assertEqual("invalid_token", body["error"])
            challenge = headers["WWW-Authenticate"]
            self.assertTrue(challenge.startswith("Bearer "), challenge)
            self.assertIn('error="invalid_token"', challenge)
            self.assertIn('resource_metadata="https://memory.example.test/.well-known/oauth-protected-resource"',
                          challenge)

        outcome = memory.Outcome(0, ["recorded"], {"iri": "urn:example:preference"})
        with patch.dict(core.TOKENS, tokens), patch.object(memory, "record", return_value=outcome) as record:
            status, _, reply = self.post({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "chatgpt-rehearsal", "version": "1"}},
            }, token="alpha")
            self.assertEqual((200, 1), (status, reply["id"]))
            self.assertIn("tools", reply["result"]["capabilities"])
            self.assertEqual(202, self.post({"jsonrpc": "2.0", "method": "notifications/initialized"},
                                            token="alpha")[0])

            status, _, reply = write(2, "alpha", "original")
            self.assertEqual((200, 2, False), (status, reply["id"], reply["result"]["isError"]))
            record.assert_called_once()

            now = 100
            assert_expired(3)
            record.assert_called_once()
            now = 101
            status, _, reply = write(4, "alpha-fresh", "renewed")
            self.assertEqual((200, 4, False), (status, reply["id"], reply["result"]["isError"]))
            assert_expired(5)

            for request_id, token, operator, other in (
                (6, "alpha-fresh", "Alpha", "Beta"),
                (7, "beta", "Beta", "Alpha"),
            ):
                status, _, reply = write(request_id, token, "impersonated", person=other)
                self.assertEqual((200, request_id, True), (status, reply["id"], reply["result"]["isError"]))
                self.assertIn(f"person must be the signed-in operator ({operator})",
                              reply["result"]["content"][0]["text"])
            self.assertEqual(2, record.call_count)

            status, _, reply = write(8, "beta", "explicit")
            self.assertEqual((200, 8, False), (status, reply["id"], reply["result"]["isError"]))
            assert_expired(9)
            self.assertEqual(
                [("preference", "Alpha", "original"), ("preference", "Alpha", "renewed"),
                 ("preference", "Beta", "explicit")],
                [(entity, values["person"], values["prefers"])
                 for (entity, values), _ in record.call_args_list],
            )

    def test_expired_decision_retry_and_lost_reply_replay_store_one_proposal(self):
        """The stored content prevents the duplicate. The JSON-RPC id does not."""
        topic, about = "https://example.test/topic/press-run", "https://example.test/system-press"
        seed = "https://example.test/item/demo-1"
        store = Store()
        store.load(f'<{memory.to_iri("Operator")}> a <{memory.ns()}Person> . '
                   f'<{topic}> a <{memory.ns()}MemoryTopic> . <{about}> a <urn:example:System> .',
                   RdfFormat.TURTLE, to_graph=NamedNode(quipu.ROOT_GRAPH))
        client = store_client(store)
        # The card desk is a stand-in. The handoff suite covers its own duplicate checks.
        desk = Mock()
        desk.item.return_value = (seed, 7)
        desk.hand_over.return_value = {"status": "proposed", "signed": False, "card": "urn:example:card"}
        tokens = {"old": {**core.TOKENS["good"], "exp": 100}, "fresh": {**core.TOKENS["good"], "exp": 200}}
        now = 99
        self.server.connector.introspector.clock = lambda: now

        def message(chose="Ship the paper edition"):
            return {"jsonrpc": "2.0", "id": 41, "method": "tools/call", "params": {
                "name": "record_decision", "arguments": {
                    "chose": chose, "about": about, "topic": topic, "door": "two-way",
                    "rationale": "Readers asked for it", "decidedIn": "demo-1"}}}

        def at(second):  # a new version stamp, so an equal IRI cannot come from an equal clock
            return patch.dict(os.environ, {"CAMAYOC_NOW": f"2026-01-01T00:00:{second:02}Z"})

        def proposals():
            return {row["d"].value for row in store.query(
                f'SELECT ?d WHERE {{ GRAPH ?g {{ ?d a <{memory.ns()}Decision> }} }}')}

        def current():
            return {row["d"].value for row in store.query(
                f'SELECT ?d WHERE {{ GRAPH ?g {{ ?d a <{memory.ns()}Decision> '
                f'FILTER NOT EXISTS {{ ?d <{memory.ns()}supersededBy> ?newer }} }} }}')}

        with patch.dict(core.TOKENS, tokens), patch.object(self.server.connector, "client_factory", lambda: client), \
                patch.object(self.server.connector, "desk", desk):
            self.assertEqual(200, self.post({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="old")[0])
            now = 100
            status, headers, _ = self.post(message(), token="old")
            self.assertEqual(401, status)
            self.assertIn('error="invalid_token"', headers["WWW-Authenticate"])
            self.assertEqual([], client.mock_calls + desk.mock_calls)

            # The retry is answered, but the client never reads the answer.
            lost = http.client.HTTPConnection(*self.server.server_address[:2], timeout=10)
            self.addCleanup(lost.close)
            with at(1):
                lost.request("POST", "/mcp", json.dumps(message()), {
                    "Content-Type": "application/json", "Authorization": "Bearer fresh"})
                self.assertTrue(select.select([lost.sock], [], [], 10)[0], "no answer to the retry")
            client.knot.assert_called_once()
            iri, = proposals()

            with at(2):
                status, _, reply = self.post(message(), token="fresh")
            self.assertEqual((200, 41), (status, reply["id"]))
            self.assertEqual({
                "content": [{"type": "text", "text": "Proposed and unsigned. Its card is on the Brief; it is a "
                                                     f"ruling only after the operator approves it there. {iri}"}],
                "isError": False,
                "structuredContent": {"iri": iri, **desk.hand_over.return_value},
            }, reply["result"])
            client.knot.assert_called_once()
            self.assertEqual({iri}, proposals())
            # Both attempts ask for the card of the same proposal at the same item revision.
            self.assertEqual([call(iri, seed, 7)] * 2, desk.hand_over.mock_calls)

            # The same id with other content is a new write that replaces the first proposal.
            with at(3):
                _, _, reply = self.post(message("Ship the web edition"), token="fresh")
            changed = reply["result"]["structuredContent"]["iri"]
            self.assertNotEqual(iri, changed)
            self.assertEqual(({iri, changed}, {changed}), (proposals(), current()))

            # So a replay that arrives after that change is written again as the newest proposal.
            with at(4):
                _, _, reply = self.post(message(), token="fresh")
            late = reply["result"]["structuredContent"]["iri"]
            self.assertEqual(3, len({iri, changed, late}))
            self.assertEqual(({iri, changed, late}, {late}), (proposals(), current()))

    def test_interleaved_decision_sessions_preserve_first_receipt(self):
        self.config.subjects["op-2"] = "Other"
        tokens = {"other": {**core.TOKENS["good"], "sub": "op-2"}}
        about = "https://example.test/system-press"
        paper = "https://example.test/topic/paper"
        web = "https://example.test/topic/web"
        store = Store()
        store.load(f"""
            @prefix a: <{memory.ns()}> .
            <{memory.to_iri("Operator")}> a a:Person .
            <{memory.to_iri("Other")}> a a:Person .
            <{about}> a <urn:example:System> .
            <{paper}> a a:MemoryTopic .
            <{web}> a a:MemoryTopic .
        """, RdfFormat.TURTLE, to_graph=NamedNode(quipu.ROOT_GRAPH))
        client = store_client(store)
        desk = Mock()
        desk.item.return_value = ("https://example.test/item/demo-1", 7)
        desk.hand_over.side_effect = lambda iri, seed, rev: {
            "status": "proposed", "signed": False, "card": iri + "/card"}

        common = {"about": about, "door": "two-way", "decidedIn": "demo-1",
                  "rationale": "Readers asked for it"}
        first = {**common, "topic": paper, "chose": "Print a pocket edition"}
        second = {**common, "topic": web, "chose": "Publish an online index"}

        def submit(token, args, tick):
            with patch.dict(os.environ, {"CAMAYOC_NOW": f"2026-01-01T00:00:{tick:02}Z"}):
                result = self.call("record_decision", args, token=token)
            self.assertFalse(result["isError"], result)
            receipt = result["structuredContent"]
            self.assertEqual("proposed", receipt["status"])
            self.assertFalse(receipt["signed"])
            return receipt

        with patch.dict(core.TOKENS, tokens), patch.object(self.server.connector, "client_factory", lambda: client), \
                patch.object(self.server.connector, "desk", desk):
            a = submit("good", first, 1)
            b = submit("other", second, 2)
            self.assertNotEqual(a["iri"], b["iri"])
            self.assertEqual(a, submit("good", first, 3))

        self.assertEqual(2, client.knot.call_count)
        stored = store.query(f'SELECT ?d WHERE {{ GRAPH ?g {{ ?d a <{memory.ns()}Decision> }} }}')
        self.assertCountEqual([a["iri"], b["iri"]], [row["d"].value for row in stored])

    def test_operator_write_and_recall(self):
        # Run the connector's generated Turtle and fallback recall query in memory.
        store = Store()
        topic = "https://example.test/topic/layout"
        store.load(f'<{memory.to_iri("Operator")}> a <{memory.ns()}Person> . '
                   f'<{topic}> a <{memory.ns()}MemoryTopic> .',
                   RdfFormat.TURTLE, to_graph=NamedNode(quipu.ROOT_GRAPH))

        store.load(f"""
            @prefix a: <{memory.ns()}> .
            <urn:example:known> a a:Preference ;
                a:naturalKey <urn:example:key> ;
                <http://www.w3.org/2000/01/rdf-schema#label> "Fixture" ;
                a:sourceKind "declared" ; a:recordedAt "2026-01-01T00:00:00Z" ;
                a:person <{memory.to_iri("Operator")}> ; a:context "email" ;
                a:prefers "Use short subjects" .
        """, RdfFormat.TURTLE, to_graph=NamedNode(planes.plane_for("declared")))

        client = store_client(store)
        args = {"topic": topic, "context": "chat", "prefers": "Use indigo headings"}
        with patch.object(self.server.connector, "client_factory", lambda: client):
            known = self.call("recall_preference", {"person": "Operator", "context": "email"})
            self.assertIn("Use short subjects", known["content"][0]["text"])
            status, _, _ = self.post({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                      "params": {"name": "record_preference", "arguments": args}},
                                     token="stranger")
            self.assertEqual(403, status)
            denied = self.call("record_preference", {**args, "person": "Other"})
            self.assertTrue(denied["isError"])
            client.write_if.assert_not_called()
            written = self.call("record_preference", args)
            self.assertFalse(written["isError"], written)
            client.write_if.assert_called_once()
            client.knot.assert_not_called()
            self.assertEqual([planes.plane_for("declared")], list(client.write_if.call_args.args[0]))
            other = self.call("record_preference", {**args, "prefers": "Use black headings"})
            self.assertTrue(other["isError"])
            self.assertIn(written["structuredContent"]["iri"], other["content"][0]["text"])
            client.write_if.assert_called_once()
            result = self.call("recall_preference", {"person": "Operator", "context": "chat"})
            self.assertFalse(result["isError"], result)
            self.assertIn(args["prefers"], result["content"][0]["text"])
            row, = result["structuredContent"]["rows"]
            self.assertEqual(written["structuredContent"]["iri"], row["iri"])
            self.assertEqual(args["prefers"], row["body"])

    def test_chat_confirmation_cannot_replace_a_signed_receipt(self):
        desk = Mock()
        pending = {"status": "proposed", "signed": False}
        desk.status.return_value = pending
        desk.read.return_value = ({"by": ["Operator"]}, pending)
        args = {"iri": "https://example.test/proposal"}
        with patch.object(self.server.connector, "desk", desk), patch.object(memory, "record") as record:
            self.assertEqual(pending, self.call("decision_status", args)["structuredContent"])
            refused = self.call("declare_decision", args)
            self.assertTrue(refused["isError"])
            self.assertIn("not approved", refused["content"][0]["text"])
            record.assert_not_called()
