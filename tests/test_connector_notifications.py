"""Check write dispatch for HTTP tool calls with and without a request ID."""
from unittest.mock import ANY, patch

import test_connector_core as core
from camayoc_cli import memory

CURRENT = "https://camayoc.local/mem/mem/directive/crew/press-run/20260101T000000Z"


class ToolNotifications(core.ConnectorCase):
    def test_record_preference_requires_a_request_id(self):
        arguments = {"topic": "tea", "prefers": "green tea", "context": "chat"}
        request = {
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {"name": "record_preference", "arguments": arguments},
        }
        with patch.object(self.server.connector, "call", return_value=memory.Outcome(0, ["ok"])) as dispatch:
            for fields in ({}, {"id": None}):
                with self.subTest(fields=fields):
                    status, headers, body = self.post({**request, **fields})
                    self.assertEqual(202, status)
                    self.assertEqual("0", headers["Content-Length"])
                    self.assertIsNone(body)
                    dispatch.assert_not_called()

            status, _, body = self.post({**request, "id": 0})
            dispatch.assert_called_once_with("record_preference", arguments, ANY)
            self.assertEqual(200, status)
            self.assertIs(type(body["id"]), int)
            self.assertEqual(0, body["id"])
            self.assertFalse(body["result"]["isError"])

    def test_directive_replacement_requires_a_request_id(self):
        arguments = {"rule": "Print weekly.", "verbatim": "print weekly", "appliesTo": "crew",
                     "topic": "press-run", "supersede": CURRENT}
        request = {
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {"name": "record_directive", "arguments": arguments},
        }
        records = {CURRENT: "Print daily."}

        def replace(name, values, principal):
            del records[values["supersede"]]
            records["urn:example:replacement"] = values["rule"]
            return memory.Outcome(0, ["ok"])

        with patch.object(self.server.connector, "call", side_effect=replace) as dispatch:
            for fields in ({}, {"id": None}):
                with self.subTest(fields=fields):
                    status, headers, body = self.post({**request, **fields})
                    self.assertEqual(202, status)
                    self.assertEqual("0", headers["Content-Length"])
                    self.assertIsNone(body)
                    dispatch.assert_not_called()
                    self.assertEqual({CURRENT: "Print daily."}, records)
                    self.assertEqual([], core.Quipu.calls)

            status, _, body = self.post({**request, "id": "replace-1"})
            dispatch.assert_called_once_with("record_directive", arguments, ANY)
            self.assertEqual(CURRENT, dispatch.call_args.args[1]["supersede"])
            self.assertEqual(200, status)
            self.assertEqual("replace-1", body["id"])
            self.assertFalse(body["result"]["isError"])
            self.assertEqual({"urn:example:replacement": "Print weekly."}, records)
            self.assertEqual([], core.Quipu.calls)
