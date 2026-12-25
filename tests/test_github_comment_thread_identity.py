"""A comment on a pull request does not restate what only the pull request knows.

An issue_comment payload carries the issue behind the pull request: the same
node id, but another database id and sometimes a creation time one second later.
"""
from __future__ import annotations

import copy
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import github_ingress as gi
from quipu_bin_guard import QUIPU_GITHUB_SERVER, requires_quipu_github_server

ROOT = Path(__file__).resolve().parents[1]
ONT = "http://aegis.gastown.local/ontology/"
FIRST, SECOND = "2026-10-24T01:05:29Z", "2026-10-24T01:05:30Z"


def record(name: str) -> dict:
    return copy.deepcopy(json.loads((ROOT / f"tests/fixtures/github/deliveries/{name}.json").read_text())["body"])


def opened() -> dict:
    body = record("pull_request.opened")
    body["pull_request"].update(created_at=FIRST)
    return gi.redact(body)


def comment(node: str | None = None, pull: bool = True, n: int = 1) -> dict:
    body, pr = record("issue_comment.created"), record("pull_request.opened")["pull_request"]
    body["issue"].update(node_id=node or pr["node_id"], number=pr["number"], html_url=pr["html_url"],
                         user=pr["user"], created_at=SECOND)
    if not pull:
        body["issue"].pop("pull_request", None)
    body["comment"].update(node_id=f"IC_{n}", id=n)
    return gi.redact(body)


def thread(event: str, body: dict) -> dict:
    node, = [n for n in gi.episode_for(event, body, actor="tester")[0]["nodes"]
             if n["type"] in ("GitHubPullRequest", "GitHubIssue")]
    return node


class Mapping(unittest.TestCase):
    def test_a_comment_on_a_pull_request_leaves_out_time_and_database_id(self):
        body = comment()
        self.assertEqual({}, body["issue"]["pull_request"])  # the spool keeps only the marker
        node, own = thread("issue_comment", body), thread("pull_request", opened())
        self.assertEqual("GitHubPullRequest", node["type"])
        self.assertEqual({"githubCreatedAt", "githubDatabaseId"}, set(own["properties"]) - set(node["properties"]))
        self.assertEqual(node["properties"], {k: own["properties"][k] for k in node["properties"]})

    def test_a_comment_on_an_issue_still_states_both(self):
        node = thread("issue_comment", comment("I_one", pull=False))
        self.assertEqual("GitHubIssue", node["type"])
        self.assertEqual(SECOND, node["properties"]["githubCreatedAt"])
        self.assertIn("githubDatabaseId", node["properties"])

    def test_one_merged_write_keeps_the_time_in_either_order(self):
        bodies = [gi.episode_for(event, body, actor="tester")[0] for event, body in
                  (("pull_request", opened()), ("issue_comment", comment()))]
        own = bodies[0]["nodes"][1]
        before = copy.deepcopy(bodies)
        for order in (bodies, bodies[::-1]):
            merged = gi.merge_episodes(order)
            node, = [n for n in merged["nodes"] if n["name"] == own["name"]]
            self.assertEqual(own["properties"], node["properties"])
            self.assertEqual(len({n["name"] for b in bodies for n in b["nodes"]}), len(merged["nodes"]))
        self.assertEqual(before, bodies)  # the inputs are not changed


@requires_quipu_github_server
class Store(unittest.TestCase):
    def test_both_orders_are_accepted_with_the_time_of_the_pull_request(self):
        from test_memory_write_safe_profiles import lab
        subject = ONT + thread("pull_request", opened())["name"]
        steps = {"opened": ("pull_request", opened()), "first": ("issue_comment", comment(n=1)),
                 "second": ("issue_comment", comment(n=2))}
        for order in (("opened", "first", "second"), ("first", "opened", "second")):
            with self.subTest(order), mock.patch.dict(os.environ, QUIPU_BASE_NS=ONT), \
                    lab(base_ns=ONT, server=QUIPU_GITHUB_SERVER) as post:
                self.assertEqual(200, post("/shapes", {"action": "load", "name": "github-test",
                                 "turtle": (ROOT / "shapes/github.shapes.ttl").read_text()})[0])
                self.assertEqual(200, post("/graph/create", {"graph": gi.graph_iri()})[0])
                for step in order:
                    event, body = steps[step]
                    status, result = post("/episode", gi.episode_for(event, body, actor="tester")[0])
                    self.assertEqual(200, status, (step, result))
                rows = post("/query", {"query": f"SELECT ?t ?i WHERE {{ GRAPH <{gi.graph_iri()}> {{ <{subject}> "
                                       f"<{ONT}githubCreatedAt> ?t ; <{ONT}githubDatabaseId> ?i }} }}"})[1]["rows"]
                self.assertEqual([FIRST], [r["t"] for r in rows])


if __name__ == "__main__":
    unittest.main()
