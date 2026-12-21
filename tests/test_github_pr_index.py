"""Exercise the actual ingress updates and stored read on a disposable server."""
import json
import os
import time
import unittest
from unittest.mock import patch

import test_github_ingress as ingress
from test_github_queries import A, GRAPH, ROOT, SERVER, insert, lab, _guard
import github_pr_index as index

gi = ingress.gi
NAME = "camayoc_github_open_pr_states"
MANIFEST = json.loads((ROOT / f"queries/{NAME}.json").read_text())


class OpenIndex(unittest.TestCase):
    def setUp(self):
        self.post = self.enterContext(lab(base_ns=A, server=SERVER))
        self.send("/queries", MANIFEST)
        self.enterContext(patch.dict(os.environ, QUIPU_BASE_NS=A, CAMAYOC_GITHUB_PR_INDEX="1"))
        self.enterContext(patch("planes._post", self.send))
        self.enterContext(patch.object(gi, "graph_iri", return_value=GRAPH))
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

    def seed_open(self, start, end):
        for batch in range(start, end, 16):
            self.add("".join(f"""
                <{self.repo}> a:githubOpenPRSlot <urn:slot:{n}> .
                <urn:slot:{n}> a:githubOpenPR <urn:p:{n}> ; a:githubOpenNumber {n} ;
                    a:githubOpenKind "pull_request.opened" ; a:githubOpenAt "2026-01-01T00:00:00Z" .
                """ for n in reversed(range(batch, min(end, batch+16)))))

    def test_unlimited_and_scoped(self):
        self.add(f"""<{self.repo}> a:githubPRIndexReady true .
            <urn:other> a:githubOpenPRSlot <urn:outside> ; a:githubPendingPRActivity <urn:x> .
            <urn:outside> a:githubOpenPR <urn:other> ; a:githubOpenNumber 1 ;
                a:githubOpenKind "pull_request.opened" ; a:githubOpenAt "2026-01-02T00:00:00Z" .""")
        self.seed_open(1, 124)
        self.assertEqual([r["number"] for r in self.read()], list(range(1, 124)))

    def test_history_growth(self):
        self.add(f"<{self.repo}> a:githubPRIndexReady true .")
        self.seed_open(1, 66)

        def measure():
            with (self.post.db_path.parent / "server.log").open() as log:
                log.seek(0, 2)
                start = time.perf_counter()
                rows = self.read()
                elapsed = (time.perf_counter() - start) * 1000
                events = [json.loads(line) for line in log if line.startswith("{")]
            done, = [e for e in events if e.get("event") == "request_complete" and e["path"] == "/ask"]
            peak = done["request_peak_alloc_bytes"]
            self.assertEqual([r["number"] for r in rows], list(range(1, 66)))
            print(f"open=65 read_ms={elapsed:.2f} peak_bytes={peak}", flush=True)
            return peak

        cold = measure()
        history = 1024 if os.environ.get("CAMAYOC_INDEX_SCALE") == "1" else 128
        for start in range(0, history, 32):
            self.add("".join(f"""
                <urn:closed:{n}> a:inGitHubRepository <{self.repo}> ; a:githubNumber {n+1000} .
                <urn:slot:c{n}> a:githubLatestPRActivity <urn:end:{n}> .
                <urn:end:{n}> a:aboutGitHubEntity <urn:closed:{n}> ;
                    a:githubEventKind "pull_request.closed" ; a:githubState "closed" ;
                    a:occurredAt "2026-01-01T00:00:00Z" .
                <urn:hot:{n}> a:aboutGitHubEntity <urn:p:1> ; a:githubState "open" ;
                    a:githubEventKind "pull_request.edited" ; a:commitSha "old" ;
                    a:githubDraft true ; a:occurredAt "2025-01-01T00:00:00Z" .
                """ for n in range(start, start+32)))
        self.assertLess(measure(), cold * 2)
        self.assertLess(measure(), cold * 2)

    def test_batch_replay_and_cost(self):
        self.add(f"<{self.repo}> a:githubPRIndexReady true .")
        self.send("/shapes", {"action": "load", "name": "github-test",
                              "turtle": (ROOT / "shapes/github.shapes.ttl").read_text()})
        event = ingress.LatestActivityOrderTests.pr_event
        bodies = [event("opened", f"PR_kwDOTvaTnM8AAAAOrder{n}", n, "a"*40, False,
                        "open", "2026-01-01T00:00:00Z") for n in range(1, 5)]
        batch = gi.merge_episodes(bodies)
        start = time.perf_counter()
        self.send("/episode", index.marked(batch))
        episode = time.perf_counter() - start
        self.assertTrue(self.writer.confirmed(GRAPH, index.marked(batch)["name"],
                                              gi.episode_content_hash(index.marked(batch))))
        self.assertEqual(self.read(), [{"number": -1}])
        start = time.perf_counter()
        self.writer.finish(batch)
        overhead = time.perf_counter() - start
        print(f"batch=4 episode_ms={1000*episode:.2f} index_ms={1000*overhead:.2f}", flush=True)
        self.assertEqual([r["number"] for r in self.read()], [1, 2, 3, 4])
        self.writer.finish(batch)
        self.assertEqual([r["number"] for r in self.read()], [1, 2, 3, 4])

    def test_partial_batch_recovery(self):
        self.add(f"<{self.repo}> a:githubPRIndexReady true .")
        event = ingress.LatestActivityOrderTests.pr_event
        node = "PR_kwDOTvaTnM8AAAAOrderA"
        first = event("opened", node, 1, "a"*40, False, "open", "2026-01-01T00:00:00Z")
        close = event("closed", node, 1, "b"*40, False, "closed", "2026-01-01T00:00:01Z")
        other = event("opened", node+"B", 2, "c"*40, True, "open", "2026-01-01T00:00:01Z")
        batch = gi.merge_episodes([close, first, other])
        self.send("/episode", index.marked(gi.merge_episodes([first, other])))
        # Missing close evidence prevents advancing the first slot. Only the
        # independent second slot can be acknowledged.
        with self.assertRaisesRegex(RuntimeError, "acknowledgement"):
            self.writer.finish(batch)
        self.assertEqual(self.read(), [{"number": -1}])
        self.send("/episode", index.marked(close))
        with patch("planes._post", wraps=self.send) as post:
            self.writer.finish(batch)
            self.assertEqual([c.args[0] for c in post.call_args_list], ["/update", "/update", "/query"])
        self.assertEqual([r["number"] for r in self.read()], [2])
        self.writer.finish(first)
        self.assertEqual([r["number"] for r in self.read()], [2])

    def test_batch_tie_and_refusal(self):
        self.add(f"<{self.repo}> a:githubPRIndexReady true .")
        event = ingress.LatestActivityOrderTests.pr_event
        bodies = [event("synchronize", "PR_kwDOTvaTnM8AAAAOrderA", 1, c*40, False, "open", stamp)
                  for c, stamp in [("a", "2026-01-01T01:00:00.10+01:00"), ("b", "2026-01-01T00:00:00.1Z")]]
        bodies.sort(key=lambda body: body["nodes"][0]["name"], reverse=True)
        batch = gi.merge_episodes(bodies)
        self.send("/episode", index.marked(batch))
        with patch("planes._post", return_value={"asserted": 0, "retracted": 0, "conforms": False}):
            with self.assertRaisesRegex(RuntimeError, "update"):
                self.writer.finish(batch)
        self.assertEqual(self.read(), [{"number": -1}])
        with patch("planes._post", wraps=self.send) as post:
            self.writer.finish(batch)
            self.assertEqual(post.call_count, 2)
        self.assertEqual(self.read()[0]["head"], bodies[0]["nodes"][0]["properties"]["commitSha"])

    def test_broken_slot(self):
        self.add(f"<{self.repo}> a:githubPRIndexReady true ; a:githubOpenPRSlot <urn:broken> .")
        self.assertEqual(self.read(), [{"number": -1}])

    def test_interrupted_acknowledgement(self):
        self.add(f"<{self.repo}> a:githubPRIndexReady true .")
        calls = []

        def lose_ack(path, request, **kwargs):
            calls.append(path)
            if calls.count("/update") == 2:
                raise TimeoutError()
            return self.send(path, request, **kwargs)

        spool = gi.Spool(":memory:")
        self.addCleanup(spool.conn.close)
        payload = ingress.delivery("pull_request.opened")["body"]
        spool.add("first", "pull_request", payload, now=0)
        with patch("planes._post", lose_ack):
            self.assertEqual(gi.drain_once(spool, actor="test", writer=self.writer, now=1), {"retry": 1})
        self.assertEqual(self.read(), [{"number": -1}])
        self.assertTrue(spool.receipt("first"))
        with patch("planes._post", wraps=self.send) as post:
            self.assertEqual(gi.drain_once(spool, actor="test", writer=self.writer, now=100), {"written": 1},
                             list(spool.conn.execute("SELECT reason FROM deliveries")))
            self.assertNotIn("/episode", [c.args[0] for c in post.call_args_list])
        self.assertEqual([r["number"] for r in self.read()], [payload["pull_request"]["number"]])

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
        exact = "camayoc_github_pr_current_state_v2"
        self.send("/queries", json.loads((ROOT / f"queries/{exact}.json").read_text()))
        current, = self.send("/ask", dict(name=exact, params={"pr": row["pr"]}))["rows"]
        for key in ("at", "kind", "head", "draft"):
            self.assertEqual(current[key], row[key])
        merged = event("closed", node, 1, "4"*40, False, "closed", "2026-01-02T00:00:00Z")
        merged["nodes"][0]["properties"].update(githubMerged=True, githubMergeCommitSha="5"*40)
        self.writer(merged)
        self.writer.finish(reopen)
        self.assertEqual(self.read(), [])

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
