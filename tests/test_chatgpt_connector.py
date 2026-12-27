"""Offline rehearsal for a private ChatGPT plugin. No captured client traffic."""
from unittest.mock import Mock, patch

from pyoxigraph import NamedNode, RdfFormat, Store

import test_connector_core as core
from camayoc_cli import memory, planes, quipu


class ChatGPTConnector(core.ConnectorCase):
    def setUp(self):
        super().setUp()
        self.config.subjects["op-1"] = "Operator"

    def test_private_plugin_scan(self):
        scan = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
        status, headers, _ = self.post(scan, token=None)
        self.assertEqual(401, status)
        self.assertIn("resource_metadata=", headers["WWW-Authenticate"])
        status, _, reply = self.post({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "chatgpt-rehearsal", "version": "1"}},
        }, headers={"Accept": "application/json, text/event-stream"})
        self.assertEqual(200, status)
        self.assertIn("tools", reply["result"]["capabilities"])
        self.assertEqual(202, self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})[0])
        status, _, reply = self.post(scan)
        self.assertEqual(200, status)
        tools = {t["name"]: t for t in reply["result"]["tools"]}
        for name in ("recall_preference", "decision_status", "record_preference",
                     "record_decision", "declare_decision"):
            self.assertEqual(name in ("recall_preference", "decision_status"),
                             tools[name]["annotations"]["readOnlyHint"], name)
            self.assertEqual("object", tools[name]["inputSchema"]["type"])
        self.assertNotIn("person", tools["record_preference"]["inputSchema"]["required"])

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

        def query(sparql, **kwargs):
            rows = store.query(sparql)
            return [{v.value: row[v].value for v in rows.variables if row[v] is not None}
                    for row in rows]

        def knot(turtle, graph, actor, source):
            store.load(turtle, RdfFormat.TURTLE, to_graph=NamedNode(graph))

        client = Mock(spec=quipu.Client)
        client.query.side_effect = query
        client.knot.side_effect = knot
        client.ask.side_effect = quipu.QuipuError("unknown stored query")
        args = {"topic": topic, "context": "chat", "prefers": "Use indigo headings"}
        with patch.object(quipu, "Client", return_value=client):
            known = self.call("recall_preference", {"person": "Operator", "context": "email"})
            self.assertIn("Use short subjects", known["content"][0]["text"])
            status, _, _ = self.post({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                      "params": {"name": "record_preference", "arguments": args}},
                                     token="stranger")
            self.assertEqual(403, status)
            denied = self.call("record_preference", {**args, "person": "Other"})
            self.assertTrue(denied["isError"])
            client.knot.assert_not_called()
            written = self.call("record_preference", args)
            self.assertFalse(written["isError"], written)
            client.knot.assert_called_once()
            self.assertEqual(planes.plane_for("declared"), client.knot.call_args.args[1])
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
