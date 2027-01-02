"""A release gets its address only once it is published.

While a release is a draft its address is .../releases/tag/untagged-<hash>. It
changes on every save and again on publishing. An episode only adds and the
shape allows one address, so a stored draft address would refuse every later
delivery of that release.
"""
from __future__ import annotations

import copy
import io
import json
import os
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import github_ingress as gi
from quipu_bin_guard import QUIPU_GITHUB_SERVER, requires_quipu_github_server

ROOT = Path(__file__).resolve().parents[1]
RECORD = json.loads((ROOT / "tests/fixtures/github/deliveries/release.published.json").read_text())["body"]
BASE = "https://github.com/example/widget/releases/tag/"
ONT = "http://aegis.gastown.local/ontology/"


def payload(action: str, node: str = "RE_one", tag: str = "v1.2.0", draft: object = False,
            save: int = 1) -> dict:
    """What the spool keeps of one release delivery; draft=None: the field is missing."""
    body = copy.deepcopy(RECORD)
    body["action"] = action
    url = BASE + (f"untagged-{save:020x}" if draft else tag)
    body["release"].update(node_id=node, id=sum(map(ord, node)), tag_name=tag, html_url=url, draft=draft,
                           published_at=None if draft else "2026-10-20T21:41:34Z")
    if draft is None:
        del body["release"]["draft"]
    return gi.redact(body)


def release(body: dict) -> dict:
    episode = gi.episode_for("release", body, actor="tester")[0]
    node, = [n["properties"] for n in episode["nodes"] if n["type"] == "GitHubRelease"]
    return node


class Mapping(unittest.TestCase):
    def test_only_a_published_release_has_an_address(self):
        for action in ("published", "released", "prereleased", "edited", "deleted"):
            with self.subTest(action):
                self.assertEqual(BASE + "v1.2.0", release(payload(action))["githubUrl"])
        for action in ("edited", "unpublished", "deleted"):
            with self.subTest(action, draft=True):
                self.assertNotIn("githubUrl", release(payload(action, draft=True)))

    def test_a_payload_that_does_not_say_gets_no_address(self):
        for draft in (None, "false", 0):
            with self.subTest(draft=draft):
                self.assertNotIn("githubUrl", release(payload("edited", draft=draft)))

    def test_a_temporary_address_is_never_sent_whatever_the_draft_field_says(self):
        body = payload("edited", draft=True)
        body["release"]["draft"] = False
        self.assertNotIn("githubUrl", release(body))

    def test_everything_else_about_a_draft_stays(self):
        draft, published = release(payload("edited", draft=True)), release(payload("published"))
        published.pop("githubUrl")
        self.assertEqual(published, draft)


class RefusalReason(unittest.TestCase):
    def reason(self, answer: bytes) -> str:
        import planes  # here, not at the top: the drain imports it late, and another test may replace it
        spool = gi.Spool(":memory:")
        spool.add("d", "release", payload("published"), now=0)
        writer = gi.Writer()
        writer.ensured.add(gi.graph_iri())

        def refuse(req, connection):
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(answer))
        with mock.patch.object(gi, "_refresh_repository", return_value=False), \
                mock.patch.object(planes.quipu_auth, "write_destination",
                                  return_value=("http://127.0.0.1:9", {"Authorization": "Bearer TEST-ONLY"})), \
                mock.patch.object(planes, "_open", refuse):
            self.assertEqual({"refused": 1}, gi.drain_once(spool, actor="tester", writer=writer, now=1))
        return spool.conn.execute("SELECT reason FROM deliveries").fetchone()[0]

    def test_violation_details_are_excluded(self):
        sentence = ("post-state http://www.w3.org/ns/shacl#MaxCountConstraintComponent on "
                    f"{ONT}github.RE_kwDOExample0123456789: MaxCount(1) not satisfied")
        answer = json.dumps({"error": "SHACL validation failed: 1 violation(s)", "violations": [sentence]})
        reason = self.reason(answer.encode())
        self.assertEqual("permanent refusal: HTTP 400", reason)
        self.assertNotIn(sentence, reason)
        self.assertNotIn("TEST-ONLY", reason)

    def test_a_long_answer_leaves_no_fragment(self):
        reason = self.reason(b"x" * 100_000)
        self.assertLessEqual(len(reason), 500)
        self.assertEqual("permanent refusal: HTTP 400", reason)
        self.assertNotIn("x", reason)


@requires_quipu_github_server
class StoredAddress(unittest.TestCase):
    """The same deliveries against a real server with this repository's shapes."""

    def lab(self):
        from test_memory_write_safe_profiles import lab
        return lab(base_ns=ONT, server=QUIPU_GITHUB_SERVER)

    def prepare(self, post):
        self.assertEqual(200, post("/shapes", {"action": "load", "name": "github-test",
                         "turtle": (ROOT / "shapes/github.shapes.ttl").read_text()})[0])
        self.assertEqual(200, post("/graph/create", {"graph": gi.graph_iri()})[0])

    def addresses(self, post, node: str) -> list[str]:
        status, result = post("/query", {"query": f"SELECT ?url WHERE {{ GRAPH <{gi.graph_iri()}> "
                              f"{{ <{ONT}github.{node}> <{ONT}githubUrl> ?url }} }}"})
        self.assertEqual(200, status, result)
        return [row["url"] for row in result["rows"]]

    def test_a_release_is_accepted_from_draft_to_published(self):
        with self.lab() as post, mock.patch.dict(os.environ, QUIPU_BASE_NS=ONT):
            self.prepare(post)
            for node, tag, saves in (("RE_plain", "v0.6.0", 1), ("RE_prefixed", "widget-ai-v0.44.2", 1),
                                     ("RE_saved_often", "v0.56.2", 3)):
                steps = [("edited", dict(draft=True, save=n)) for n in range(1, saves + 1)]
                steps += [("published", {}), ("released", {}), ("unpublished", dict(draft=True, save=9))]
                for action, kw in steps:
                    with self.subTest(node, action=action, **kw):
                        status, result = post("/episode", gi.episode_for(
                            "release", payload(action, node, tag, **kw), actor="tester")[0])
                        self.assertEqual(200, status, result)
                        self.assertNotEqual(False, result.get("conforms"), result)
                self.assertEqual([BASE + tag], self.addresses(post, node))

    def test_a_stored_draft_address_is_what_refuses_the_published_release(self):
        """The control: only this one property is added to the draft."""
        with self.lab() as post, mock.patch.dict(os.environ, QUIPU_BASE_NS=ONT):
            self.prepare(post)
            draft = gi.episode_for("release", payload("edited", draft=True), actor="tester")[0]
            node, = [n for n in draft["nodes"] if n["type"] == "GitHubRelease"]
            node["properties"]["githubUrl"] = BASE + "untagged-1"
            self.assertEqual(200, post("/episode", draft)[0])
            status, answer = post("/episode", gi.episode_for("release", payload("published"), actor="tester")[0])
            self.assertEqual(400, status, answer)
            self.assertIn("MaxCount", str(answer))
            self.assertEqual([BASE + "untagged-1"], self.addresses(post, "RE_one"))


if __name__ == "__main__":
    unittest.main()
