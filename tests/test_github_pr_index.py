"""Exercise the actual ingress updates and stored read on a disposable server."""
import json
import os
import time
import unittest
from unittest.mock import patch

import test_github_ingress as ingress
from test_github_queries import A, GRAPH, ROOT, SERVER, insert, lab, _guard
import github_pr_index as index
import planes

gi = ingress.gi
NAME = "camayoc_github_open_pr_states"
MANIFEST = json.loads((ROOT / f"queries/{NAME}.json").read_text())


class OpenIndex(unittest.TestCase):
    def setUp(self):
        self.post = self.enterContext(lab(base_ns=A, server=SERVER))
        self.send("/queries", MANIFEST)
        self.enterContext(patch.dict(os.environ, QUIPU_BASE_NS=A, CAMAYOC_GITHUB_PR_INDEX="1"))
        self.enterContext(patch.object(planes, "_post", self.send))
        self.repo = ingress.LatestActivityOrderTests.REPO
        self.writer = gi.Writer()
        self.writer.ensured.add(GRAPH)
        self.send("/graph/create", {"graph": GRAPH})

    def send(self, path, body, *, form=False, client=None):
        status, result = self.post(path, body, form=form)
        self.assertEqual(status, 200, result)
        return result

    def add(self, data):
        insert(self.post, GRAPH, data, create=False)

    def read(self):
        result = self.send("/ask", dict(name=NAME, params={"repo": self.repo}))
        self.assertFalse(result["truncated"])
        return result["rows"]

    def test_order_and_recovery(self):
        self.assertEqual(self.read(), [{"number": -1}])
        self.add(f"<{self.repo}> a:githubPRIndexReady true .")
        self.assertEqual(self.read(), [])
        event = ingress.LatestActivityOrderTests.pr_event
        node = "PR_kwDOTvaTnM8AAAAOrderA"
        opened = event("opened", node, 1, "1"*40, False, "open", "2026-01-01T00:00:00Z")
        close = event("closed", node, 1, "2"*40, False, "closed", "2026-01-01T00:00:00.1Z")
        reopen = event("reopened", node, 1, "3"*40, True, "open", "2026-01-01T01:00:01+01:00")
        self.send("/episode", index.marked(close))
        self.assertEqual(self.read(), [{"number": -1}])
        self.writer.finish(close)
        self.writer(opened)
        self.assertEqual(self.read(), [])
        self.writer(reopen)
        self.writer.finish(close)
        self.writer.finish(reopen)
        row, = self.read()
        self.assertEqual((row["number"], row["head"], row["draft"]), (1, "3"*40, True))
        self.assertEqual(row["kind"], "pull_request.reopened")

    def test_tie_and_field_removal(self):
        self.repo = "urn:r"
        self.add("<urn:r> a:githubPRIndexReady true . <urn:p> a:githubNumber 2 .")
        for key, state, at in [("m", "open", "00:00:00Z"), ("a", "closed", "01:00:00+01:00"),
                               ("z", "open", "00:00:00Z")]:
            extra = '; a:commitSha "old" ; a:githubDraft true' if key == "m" else ""
            self.add(f"""<urn:r> a:githubPendingPRActivity <urn:{key}> .
                <urn:{key}> a:inGitHubRepository <urn:r> ; a:aboutGitHubEntity <urn:p> ;
                a:githubState "{state}" ; a:githubEventKind "pull_request.{key}" ;
                a:occurredAt "2026-01-01T{at}" {extra} .""")
            for update in index.updates(A, GRAPH, self.repo, "urn:p", "urn:"+key, state):
                self.send("/update", dict(actor="fixture", source="fixture", update=update), form=True)
            row, = self.read()
            self.assertEqual(row["kind"], "pull_request." + max(key, "m"))
        self.assertNotIn("head", row)
        self.assertNotIn("draft", row)


OpenIndex = _guard(OpenIndex, SERVER, "QUIPU_GITHUB_SERVER_BIN", "quipu-server")
