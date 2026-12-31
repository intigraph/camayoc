"""Offline: quipu_ask runs only the questions the configuration names."""
import json
import unittest
from unittest.mock import Mock

import test_connector_core as core

front = core.front
CATALOG = {"queries": [{"name": "open_items", "params": []}, {"name": "names_its_graph", "params": []}, "odd"],
           "note": "names_its_graph"}


class Questions(unittest.TestCase):
    def ask(self, questions, name, answer=None, **arguments):
        env = {"CONNECTOR_RESOURCE": core.RESOURCE, "CONNECTOR_ISSUER": core.ISSUER,
               "CONNECTOR_INTROSPECTION_URL": "http://127.0.0.1/i", "CONNECTOR_SUBJECTS": "op-1=Operator",
               "CONNECTOR_CLIENTS": "chat-app", "CONNECTOR_READ_GRAPHS": core.ALLOWED[0]}
        if questions is not None:
            env["CONNECTOR_QUESTIONS"] = questions
        self.client = Mock()
        self.client._request.return_value = answer or {"columns": [], "rows": []}
        connector = front.Connector(front.Config.from_env(env), client_factory=lambda: self.client)
        reply = connector.handle({"id": 1, "method": "tools/call", "params": {
            "name": "quipu_ask", "arguments": {"name": name, **arguments}}}, None)["result"]
        return reply["isError"], reply["content"][0]["text"]

    def test_only_a_listed_name_reaches_quipu(self):
        failed, _ = self.ask("open_items, other", "open_items")
        self.assertFalse(failed)
        self.client._request.assert_called_once_with(
            "/ask", {"name": "open_items", "params": {}, "graph": core.ALLOWED[0]})
        for name in ("names_its_graph", "OPEN_ITEMS", " open_items", "open_items ", "open_items,other", "LIST", "list "):
            with self.subTest(name):
                failed, text = self.ask("open_items, other", name)
                self.assertTrue(failed)
                self.assertIn("not on this connector's list", text)
                self.client._request.assert_not_called()

    def test_the_list_shows_only_listed_names(self):
        failed, text = self.ask("open_items", "list", CATALOG)
        self.assertFalse(failed)
        self.assertEqual({"queries": CATALOG["queries"][:1]}, json.loads(text))

    def test_a_list_that_cannot_be_filtered_is_not_shown(self):
        for answer in ({"names": ["names_its_graph"]}, ["names_its_graph"], {"queries": "names_its_graph"}):
            failed, text = self.ask("open_items", "list", answer)
            self.assertTrue(failed)
            self.assertNotIn("names_its_graph", text)

    def test_without_a_list_the_tool_is_off_and_says_why(self):
        for questions in (None, "", " , "):
            with self.subTest(questions):
                failed, text = self.ask(questions, "open_items")
                self.assertTrue(failed)
                self.assertIn("CONNECTOR_QUESTIONS", text)
                self.client._request.assert_not_called()
                failed, text = self.ask(questions, "list")
                self.assertFalse(failed)
                self.assertEqual([], json.loads(text)["queries"])
                self.assertIn("CONNECTOR_QUESTIONS", json.loads(text)["note"])
                self.client._request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
