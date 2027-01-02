"""GitHub activity enters through one ingress as governed records (aegis-c01c.3).

Replays RECORDED deliveries (tests/fixtures/github/README.md says where each
came from) through the same spool and drain the receiver and the poller use,
so the replay exercises the production path, not a parallel one. The secret
below is a test value; no real secret is read anywhere in this file.
"""

from __future__ import annotations

import contextlib
import gc
import copy
import io
import hashlib
import hmac
import errno
import http.client
import importlib.util
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import urllib.error
import unittest
import warnings
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from pathlib import Path

from quipu_bin_guard import QUIPU, QUIPU_GITHUB_SERVER, _guard, requires_quipu, requires_quipu_github_server

# Event-time ordering needs xsd:dateTime casts that compare by INSTANT (UTC offset, fractional
# seconds). The pinned QUIPU_BIN (0.14.1) orders those two cases wrongly; the live server and the
# 0.19.11 CLI the integration job already fetches (QUIPU_PROVENANCE_BIN) do not. So the ordering
# tests run on that CLI, under the same promise rule as every other quipu gate (quipu_bin_guard).
QUIPU_ORDER = os.environ.get("QUIPU_PROVENANCE_BIN") or shutil.which("quipu")


def requires_order_cli(target):
    return _guard(target, QUIPU_ORDER, "QUIPU_PROVENANCE_BIN", "quipu")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("github_ingress", ROOT / "scripts/github_ingress.py")
gi = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(gi)

FIX = ROOT / "tests/fixtures/github"
DELIVERIES = FIX / "deliveries"
POLL = FIX / "poll"
SECRET = b"test-secret-not-a-real-credential"
GRAPH = "https://camayoc.local/operational/github"


def delivery(name: str) -> dict:
    return json.loads((DELIVERIES / f"{name}.json").read_text())


def body_bytes(rec: dict) -> bytes:
    """What a webhook sends on the wire (the receiver signs and redacts this)."""
    return json.dumps(rec["body"], sort_keys=True).encode()


def episode(name: str, **kw) -> dict:
    rec = delivery(name)
    return gi.episode_for(rec["headers"]["X-GitHub-Event"], rec["body"], actor="tester", **kw)[0]


def activity(body: dict) -> dict:
    return body["nodes"][0]["properties"]


class Collect:
    def __init__(self, fail: int = 0):
        self.bodies: list[dict] = []
        self.fail = fail

    def __call__(self, body: dict) -> None:
        if self.fail:
            self.fail -= 1
            raise OSError("quipu gave no answer")
        self.bodies.append(body)


def replay(spool=None) -> tuple[dict, list[dict]]:
    writer = Collect()
    counts = gi._replay(DELIVERIES, actor="tester", writer=writer, spool=spool or gi.Spool(":memory:"))
    return counts, writer.bodies


def label_delivery(action, **label):
    return dict(delivery("pull_request.opened")["body"], action=action,
                label=label or {"name": "Needs review", "node_id": "LA_review"})


class MappingTests(unittest.TestCase):
    def test_branch_identity_and_forks(self):
        def branches(body):
            return {n["properties"]["githubRef"]: n["name"] for n in body["nodes"]
                    if n["type"] == "GitHubBranch"}

        push = branches(episode("push"))
        opened = branches(episode("pull_request.opened"))
        self.assertEqual(2, len(opened))
        self.assertEqual(opened["refs/heads/main"], push["refs/heads/main"])
        payload = delivery("pull_request.opened")["body"]
        payload["pull_request"]["head"].update(ref="main", repo={"full_name": "fork/widget", "node_id": "R_fork"})
        body, _ = gi.episode_for("pull_request", gi.redact(payload), actor="test")
        body, _ = gi.elide_repository(body, gi.repository_digest(body)[1])
        self.assertIn("github.R_fork", [n["name"] for n in body["nodes"]])
        fork = "github.branch." + hashlib.sha256(b"R_fork\0refs/heads/main").hexdigest()[:32]
        self.assertIn({"source": fork, "target": "github.R_fork", "relation": "inGitHubRepository"}, body["edges"])
        payload["pull_request"]["head"].update(ref="topic", repo={"id": payload["repository"]["id"]})
        self.assertEqual(2, len(branches(gi.episode_for("pull_request", gi.redact(payload), actor="test")[0])))
        payload["pull_request"]["head"]["repo"] = {"id": 999}
        self.assertEqual(push, branches(gi.episode_for("pull_request", gi.redact(payload), actor="test")[0]))
        tag = dict(delivery("push")["body"], ref="refs/tags/v1")
        self.assertFalse(branches(gi.episode_for("push", tag, actor="test")[0]))

    def test_label_replay_and_membership(self):
        import planes
        from unittest.mock import patch
        spool = gi.Spool(":memory:")
        for i, action in enumerate(("labeled", "unlabeled") * 2):
            spool.add(str(i), "pull_request", gi.redact(label_delivery(action)), now=i)
        with patch.object(planes, "_post", return_value={"retracted": 1}) as post:
            result = gi.drain_once(spool, actor="test", writer=gi.Writer(), now=10)
        self.assertEqual({"written": 2, "duplicate": 2}, result)
        added, removed = [c.args[1] for c in post.call_args_list if c.args[0] == "/episode"]
        edge = {"source": added["nodes"][1]["name"], "target": "github.LA_review", "relation": "githubLabel"}
        self.assertIn(edge, added["edges"])
        self.assertNotIn(edge, removed["edges"])
        self.assertIn("GitHubLabel", [n["type"] for n in removed["nodes"]])
        self.assertEqual("/update", post.call_args.args[0])
        self.assertEqual(gi.label_retraction(removed), post.call_args.args[1])

        def fallback(name):
            body, key = gi.episode_for("pull_request", label_delivery("labeled", name=name), actor="test")
            return next(n["name"] for n in body["nodes"] if n["type"] == "GitHubLabel"), key
        self.assertEqual(fallback("Review"), fallback("review"))
        self.assertNotEqual(fallback("Review")[1], fallback("Bug")[1])


    def test_admitted_kinds_are_exactly_the_shape_closed_set(self):
        shapes = (ROOT / "shapes/github.shapes.ttl").read_text()
        block = shapes[shapes.index("sh:path aegis:githubEventKind ; sh:minCount 1 ; sh:maxCount 1 ; sh:in ("):]
        block = block[:block.index(") ]")]
        in_shape = set(re.findall(r'"([a-z_.]+)"', block))
        mapping, _ = gi.load_mapping()
        self.assertEqual(in_shape, gi.admitted_kinds(mapping))

    def test_pull_request_closed_merged(self):
        body = episode("pull_request.closed")
        props = activity(body)
        self.assertEqual("pull_request.closed", props["githubEventKind"])
        self.assertEqual("closed", props["githubState"])
        self.assertIs(True, props["githubMerged"])
        self.assertEqual("24091efeed09250206b3f3295bc7a31867c5b2c2", props["githubMergeCommitSha"])
        self.assertEqual("256a7e1433679ba0ccbff647d46738a65fdfc6af", props["commitSha"])
        self.assertEqual("2026-10-27T18:56:18Z", props["occurredAt"])
        self.assertEqual("main", props["githubBaseRef"])
        self.assertEqual(GRAPH, body["graph"])
        self.assertEqual("github", body["group_id"])
        pr = body["nodes"][1]
        self.assertEqual(("github.PR_kwDOTvaTnM8AAAABLF8ZkA", "GitHubPullRequest", 177),
                         (pr["name"], pr["type"], pr["properties"]["githubNumber"]))
        self.assertIn({"source": pr["name"], "target": "github.R_kgDOTvaTnA", "relation": "inGitHubRepository"},
                      body["edges"])
        self.assertIn({"source": body["nodes"][0]["name"], "target": pr["name"], "relation": "aboutGitHubEntity"},
                      body["edges"])

    def test_opened_keeps_mentions_and_never_the_body(self):
        body = episode("pull_request.opened")
        props = activity(body)
        self.assertEqual(("open", False), (props["githubState"], props["githubMerged"]))
        self.assertEqual(["sattler-bot", "scbrown"], props["githubMentions"])
        self.assertNotIn("Refuse oversize", json.dumps(body))

    def test_review_on_its_pull_request(self):
        body = episode("pull_request_review.submitted")
        props = activity(body)
        self.assertEqual("approved", props["reviewState"])
        review, repo, pr = body["nodes"][1], body["nodes"][2], body["nodes"][3]
        self.assertEqual(("GitHubReview", "GitHubRepository", "GitHubPullRequest"), (review["type"], repo["type"], pr["type"]))
        self.assertIn({"source": review["name"], "target": pr["name"], "relation": "onGitHubThread"}, body["edges"])

    def test_issue_comment_on_a_pr_thread_ignores_code_mentions(self):
        body = episode("issue_comment.created")
        self.assertEqual(["donna-box"], activity(body)["githubMentions"])
        self.assertEqual("GitHubPullRequest", body["nodes"][3]["type"])  # issue.pull_request present

    def test_recruitment_inbox_only_records_verified_webhooks_atomically(self):
        spool = gi.Spool(":memory:")
        payload = delivery("check_run.completed")["body"]
        spool.add("poll-row", "check_run", payload)
        spool.add("webhook-row", "check_run", payload, verified_webhook=True)
        spool.add("webhook-row", "check_run", payload, verified_webhook=True)
        rows = spool.conn.execute("SELECT delivery,event FROM recruitment_events").fetchall()
        self.assertEqual([("webhook-row", "check_run")], rows)
        spool.conn.execute("CREATE TRIGGER refuse_recruit BEFORE INSERT ON recruitment_events "
                           "BEGIN SELECT RAISE(ABORT, 'test disk failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            spool.add("failed-row", "check_run", payload, verified_webhook=True)
        self.assertFalse(spool.has("failed-row"))

    def test_check_suite_completed_survives_redaction_and_deduplicates(self):
        payload = copy.deepcopy(delivery("check_run.completed")["body"])
        run = payload.pop("check_run")
        payload["check_suite"] = {k: v for k, v in run.items()
                                  if k in ("node_id", "id", "head_sha", "status", "conclusion")}
        payload["check_suite"].update(updated_at="2026-11-21T12:00:00Z",
                                     head_branch="main", secret="discard this")
        redacted = gi.redact(payload)
        self.assertNotIn("secret", redacted["check_suite"])
        before, key = gi.episode_for("check_suite", payload, actor="tester")
        after, after_key = gi.episode_for("check_suite", redacted, actor="tester")
        self.assertEqual((before, key), (after, after_key))
        self.assertEqual("GitHubCheckSuite", after["nodes"][1]["type"])
        self.assertEqual("check_suite.completed", activity(after)["githubEventKind"])
        spool = gi.Spool(":memory:")
        spool.add("suite-one", "check_suite", redacted)
        spool.add("suite-two", "check_suite", redacted)
        writer = Collect()
        counts = gi.drain_once(spool, actor="tester", writer=writer)
        self.assertEqual({"written": 1, "duplicate": 1}, counts)
        self.assertEqual(1, len(writer.bodies))
        redacted["check_suite"]["head_sha"] = "invalid"
        with self.assertRaises(gi.Quarantined):
            gi.episode_for("check_suite", redacted, actor="tester")

    def test_runs_checks_push_release(self):
        wr = activity(episode("workflow_run.completed"))
        self.assertEqual(("completed", "success", 1, "main"),
                         (wr["githubStatus"], wr["githubConclusion"], wr["githubRunAttempt"], wr["githubBaseRef"]))
        cr = activity(episode("check_run.completed"))
        self.assertEqual(("completed", "success"), (cr["githubStatus"], cr["githubConclusion"]))
        push = episode("push")
        self.assertEqual("2026-10-27T14:25:37Z", activity(push)["occurredAt"])  # epoch pushed_at
        self.assertEqual("refs/heads/main", push["nodes"][1]["properties"]["githubRef"])
        rel = episode("release.published")
        self.assertEqual("v0.1.3", rel["nodes"][1]["properties"]["githubTagName"])

    def test_repeat_workflow_in_progress_is_ignored_first_and_terminal_kept(self):
        """aegis-n0wc: workflow_run.in_progress repeats the pending state that
        requested already recorded; it is acknowledged without a write. The
        first non-terminal transition of each run and every completed stay."""
        def run(action, status, conclusion=None):
            body = copy.deepcopy(delivery("workflow_run.completed")["body"])
            body["action"] = action
            body["workflow_run"].update(status=status, conclusion=conclusion)
            return body
        with self.assertRaisesRegex(gi.Ignored, "workflow_run.in_progress"):
            gi.episode_for("workflow_run", run("in_progress", "in_progress"), actor="t")
        requested = activity(gi.episode_for("workflow_run", run("requested", "queued"), actor="t")[0])
        self.assertEqual("queued", requested["githubStatus"])
        created = copy.deepcopy(delivery("check_run.completed")["body"])
        created["action"] = "created"
        created["check_run"].update(status="queued", conclusion=None)
        # aegis-okdh: an Actions job's created is covered by its run's requested ...
        with self.assertRaisesRegex(gi.Ignored, "check_run.created of a GitHub Actions job"):
            gi.episode_for("check_run", created, actor="t")
        # ... but another app's check run has no workflow_run: its created is kept.
        created["check_run"]["html_url"] = "https://github.com/intigraph/camayoc/runs/122399587112"
        self.assertEqual("queued", activity(gi.episode_for("check_run", created, actor="t")[0])["githubStatus"])
        created["check_run"].pop("html_url")
        self.assertEqual("queued", activity(gi.episode_for("check_run", created, actor="t")[0])["githubStatus"])
        self.assertEqual("completed", activity(episode("workflow_run.completed"))["githubStatus"])
        # Through the drain: settled 'ignored', nothing written, nothing retried.
        spool = gi.Spool(":memory:")
        spool.add("ip", "workflow_run", run("in_progress", "in_progress"))
        writer = Collect()
        self.assertEqual({"ignored": 1}, gi.drain_once(spool, actor="t", writer=writer))
        self.assertEqual([], writer.bodies)
        self.assertEqual({}, gi.drain_once(spool, actor="t", writer=writer))
        # A pending backlog spooled before aegis-okdh drains through the same
        # rule: Actions check_run.created settled 'ignored', no Quipu write.
        for n in range(3):
            spool.add(f"backlog{n}", "check_run", created | {"check_run": dict(
                created["check_run"], html_url=f"https://github.com/o/r/actions/runs/{n}/job/{n}")})
        self.assertEqual({"ignored": 3}, gi.drain_once(spool, actor="t", writer=writer))
        self.assertEqual([], writer.bodies)

    def test_ping_is_ignored_and_unknowns_are_quarantined(self):
        with self.assertRaises(gi.Ignored):
            episode("ping")
        with self.assertRaisesRegex(gi.Quarantined, "no mapping for GitHub event 'star'"):
            episode("star.created")
        rec = delivery("pull_request.closed")
        rec["body"]["action"] = "assigned"
        with self.assertRaisesRegex(gi.Quarantined, "action 'assigned'"):
            gi.episode_for("pull_request", rec["body"], actor="t")
        trimmed = copy.deepcopy(rec["body"])
        trimmed["action"] = "closed"
        trimmed["pull_request"] = {"id": 1, "number": 177, "url": gi.API + "/repos/intigraph/camayoc/pulls/177"}
        with self.assertRaises(gi.MissingField) as caught:
            gi.episode_for("pull_request", trimmed, actor="t")
        self.assertEqual(gi.API + "/repos/intigraph/camayoc/pulls/177", caught.exception.hydrate)
        bad = copy.deepcopy(rec["body"])
        bad["action"] = "closed"
        bad["pull_request"]["closed_at"] = "2026-02-30T00:00:00Z"
        with self.assertRaisesRegex(gi.Quarantined, "calendar-valid"):
            gi.episode_for("pull_request", bad, actor="t")

    def test_reviewed_ignored_actions_settle_ignored_not_quarantined(self):
        # aegis-ov41: ~130 deliveries of these actions were quarantined in
        # production. They carry no modelled fact, so the mapping records the
        # decision to acknowledge them without a write.
        mapping, _ = gi.load_mapping()
        for event, actions in {"pull_request": ["enqueued", "dequeued",
                                                  "auto_merge_enabled", "auto_merge_disabled"],
                               "release": ["created"]}.items():
            self.assertEqual(actions, mapping["events"][event]["ignored"])
            for action in actions:
                body = {"action": action}
                with self.assertRaisesRegex(gi.Ignored, f"{event}.{action}"):
                    gi.episode_for(event, body, actor="t")
        # An ignored action is never also admitted (the two lists are disjoint).
        for event, rule in mapping["events"].items():
            self.assertFalse(set(rule.get("ignored", ())) & set(rule["actions"] or ()), event)
        # Through the drain: settled 'ignored', nothing written, not retried.
        spool = gi.Spool(":memory:")
        rec = delivery("pull_request.closed")
        for action in mapping["events"]["pull_request"]["ignored"]:
            rec["body"]["action"] = action
            spool.add(action, "pull_request", rec["body"])
        writer = Collect()
        self.assertEqual({"ignored": 4}, gi.drain_once(spool, actor="t", writer=writer))
        self.assertEqual([], writer.bodies)

    def test_legacy_node_ids_are_hashed_not_sanitized(self):
        a, b = gi.node_name("MDEwOlJlcG9zaXRvcnkx+/="), gi.node_name("MDEwOlJlcG9zaXRvcnkx/+=")
        self.assertNotEqual(a, b)
        self.assertTrue(a.startswith("github.b"))
        self.assertEqual("github.PR_kw-1", gi.node_name("PR_kw-1"))

    def test_mentions(self):
        self.assertEqual(["a-b", "c"], gi.mentions("hi @A-b and @c, mail x@y.z, `@code` ```\n@block\n```", "@c"))
        self.assertEqual([], gi.mentions(None, "@-x @x-"))


class PendingCoalescingTests(unittest.TestCase):
    def run_payload(self, *, terminal=False, stamp="2026-11-01T01:00:00Z", **changes):
        payload = copy.deepcopy(delivery("workflow_run.completed")["body"])
        payload["action"] = "completed" if terminal else "requested"
        payload["workflow_run"].update(status="completed" if terminal else "queued",
                                       conclusion="success" if terminal else None,
                                       created_at=stamp, updated_at=stamp, **changes)
        return payload

    def test_out_of_order_terminal_supersedes_pending_and_replay_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "queue.db")
            spool = gi.Spool(path)
            terminal = self.run_payload(terminal=True, stamp="2026-11-01T02:00:00Z")
            pending = self.run_payload()
            spool.add("terminal", "workflow_run", terminal, now=0)
            spool.add("late-pending", "workflow_run", pending, now=1, reason="original audit reason")
            original = spool.conn.execute("SELECT body FROM deliveries WHERE id='late-pending'").fetchone()[0]
            writer = Collect()
            self.assertEqual({"superseded": 1, "written": 1},
                             gi.drain_once(spool, actor="t", writer=writer, now=2))
            self.assertEqual(1, len(writer.bodies))
            state, body, reason = spool.conn.execute(
                "SELECT state,body,reason FROM deliveries WHERE id='late-pending'").fetchone()
            self.assertEqual(("superseded", original), (state, body))
            self.assertIn("terminal", reason)
            self.assertIn("original audit reason", reason)
            spool.conn.close()
            spool = gi.Spool(path)
            self.assertEqual("duplicate", spool.add("late-pending", "workflow_run", pending, now=3))
            self.assertEqual({}, gi.drain_once(spool, actor="t", writer=writer, now=4))
            spool.conn.close()

    def test_identity_boundaries_uncertain_order_and_existing_states_are_untouched(self):
        variants = [dict(workflow_id=123), dict(head_sha="a" * 40), dict(name="renamed")]
        for changes in variants:
            with self.subTest(changes=changes):
                spool = gi.Spool(":memory:")
                spool.add("old", "workflow_run", self.run_payload(), now=0)
                spool.add("new", "workflow_run", self.run_payload(terminal=True,
                          stamp="2026-11-01T02:00:00Z", **changes), now=1)
                self.assertNotIn("superseded", gi.drain_once(spool, actor="t", writer=Collect(), now=2))
        for state in ("written", "quarantined", "hydrate", "foreign"):
            spool = gi.Spool(":memory:")
            spool.add("old", "workflow_run", self.run_payload(), now=0, state=state)
            spool.add("new", "workflow_run", self.run_payload(terminal=True,
                      stamp="2026-11-01T02:00:00Z"), now=1)
            gi.drain_once(spool, actor="t", writer=Collect(), now=2)
            self.assertEqual(state, spool.conn.execute("SELECT state FROM deliveries WHERE id='old'").fetchone()[0])
        spool = gi.Spool(":memory:")
        spool.add("pending", "workflow_run", self.run_payload(), now=0)
        spool.add("equal-time", "workflow_run", self.run_payload(terminal=True), now=1)
        self.assertNotIn("superseded", gi.drain_once(spool, actor="t", writer=Collect(), now=2))

    def test_retries_and_foreign_repositories_are_never_coalesced(self):
        spool = gi.Spool(":memory:")
        spool.add("old", "workflow_run", self.run_payload(), now=0)
        spool.retry("old", 0, -100, "indeterminate write")
        spool.add("new", "workflow_run", self.run_payload(terminal=True,
                  stamp="2026-11-01T02:00:00Z"), now=1)
        self.assertNotIn("superseded", gi.drain_once(spool, actor="t", writer=Collect(), now=2))
        spool = gi.Spool(":memory:")
        for i in range(2):
            spool.add(str(i), "workflow_run", self.run_payload(terminal=bool(i),
                      stamp=f"2026-11-01T0{i+1}:00:00Z"), now=i)
        self.assertEqual({"foreign": 2}, gi.drain_once(spool, actor="t", writer=Collect(),
                                                       repos={"other/repo"}, now=3))

    def test_completed_checks_across_batches_require_the_same_check_run(self):
        for change in ({}, {"name": "different-check"}, {"head_sha": "a" * 40}, {"node_id": "CR_other"}):
            with self.subTest(change=change):
                spool = gi.Spool(":memory:")
                old = copy.deepcopy(delivery("check_run.completed")["body"])
                new = copy.deepcopy(old)
                new["check_run"].update(completed_at="2026-11-01T02:00:00Z", **change)
                spool.add("old", "check_run", old, now=0)
                spool.add("new", "check_run", new, now=1)
                result = gi.drain_once(spool, actor="t", writer=Collect(), now=2, batch_limit=1)
                self.assertEqual({"written": 1} if change else {"superseded": 1, "written": 1}, result)
                self.assertEqual(["new"] if change else [], [row[0] for row in spool.due(2)])
                spool.purge(14, 100 * 86400)
                self.assertEqual(int(not change), spool.counts().get("superseded", 0))

    def test_refill_preserves_due_retry_order_and_limit(self):
        spool = gi.Spool(":memory:")
        for i in range(50):
            spool.add(f"old-{i}", "workflow_run", self.run_payload(), now=i)
        for i in range(50):
            spool.add(f"retry-{i:02}", "ping", {}, now=51)
        spool.conn.execute("UPDATE deliveries SET attempts=1 WHERE event='ping'")
        spool.conn.execute("UPDATE deliveries SET next_at=200 WHERE id='retry-00'")
        spool.add("winner", "workflow_run", self.run_payload(terminal=True,
                  stamp="2026-11-01T02:00:00Z"), now=52)
        spool.add("tail", "ping", {}, now=53)
        self.assertEqual({"superseded": 50, "ignored": 49, "written": 1},
                         gi.drain_once(spool, actor="t", writer=Collect(), now=100))
        self.assertEqual(["retry-00", "tail"], [row[0] for row in spool.due(200)])

    def test_refilled_unlabel_barrier_stops_before_relabel_and_tail(self):
        spool = gi.Spool(":memory:")
        spool.add("old", "workflow_run", self.run_payload(), now=0)
        spool.add("remove", "pull_request", label_delivery("unlabeled"), now=1)
        spool.add("add", "pull_request", label_delivery("labeled"), now=2)
        spool.add("tail", "ping", {}, now=3)
        spool.add("winner", "workflow_run", self.run_payload(terminal=True,
                  stamp="2026-11-01T02:00:00Z"), now=4)
        store = StopTheBatchTests.Store(["lost"])
        store.batch = True
        result = gi.drain_once(spool, actor="t", writer=store, now=5, batch_limit=3)
        self.assertEqual({"superseded": 1, "retry": 1, "stopped": 1, "deferred": 2}, result)
        self.assertEqual(1, len(store.sends))
        self.assertEqual(["add", "tail", "winner"], [row[0] for row in spool.due(5)])
        self.assertEqual(["remove", "add", "tail", "winner"], [row[0] for row in spool.due(100)])

    def test_expired_scan_resumes_after_restart_before_any_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "queue.db")
            spool = gi.Spool(path)
            for event in ("pull_request", "push"):
                fixture = "pull_request.opened" if event == "pull_request" else event
                spool.add(event, event, delivery(fixture)["body"], now=0)
            for i in range(3):
                spool.add(str(i), "workflow_run", self.run_payload(
                    stamp=f"2026-11-01T0{i+1}:00:00Z"), now=i+1)
            writer = Collect()
            with patch.object(gi, "RUN_SCAN_LIMIT", 1), patch.object(
                    gi.time, "monotonic", side_effect=[0, 0, 0, 20]):
                result = gi.drain_once(spool, actor="t", writer=writer, now=5, batch_limit=2)
            self.assertEqual({"coalescing": 1}, result)
            self.assertEqual([], writer.bodies)
            self.assertEqual({"pending": 5}, spool.counts())
            spool.conn.close()
            spool = gi.Spool(path)
            with patch.object(gi, "run_candidate", wraps=gi.run_candidate) as mapped:
                result = gi.drain_once(spool, actor="t", writer=writer, now=5, batch_limit=2)
                self.assertEqual(1, mapped.call_count)
            self.assertEqual({"superseded": 2, "written": 2}, result)
            self.assertEqual(["2"], [r[0] for r in spool.due(5)])
            self.assertEqual(2, len(writer.bodies))
            spool.conn.close()

    def test_receiver_and_retry_between_index_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "queue.db")
            spool, peer = gi.Spool(path), gi.Spool(path)
            spool.add("old", "workflow_run", self.run_payload(), now=0)
            spool.add("middle", "workflow_run", self.run_payload(stamp="2026-11-01T02:00:00Z"), now=1)
            spool.add("hydrate", "workflow_run", {}, state="hydrate", now=2)
            transaction = spool._run_transaction

            @contextlib.contextmanager
            def race():
                with transaction() as db:
                    yield db
                if not peer.has("retry"):
                    peer.add("retry", "workflow_run", self.run_payload(stamp="2026-11-01T05:00:00Z"), now=3)
                    peer.retry("retry", 0, 3, "uncertain")
                    peer.hydrated("hydrate", self.run_payload(terminal=True, stamp="2026-11-01T04:00:00Z"))

            with patch.object(spool, "_run_transaction", race), patch.object(gi, "RUN_SCAN_LIMIT", 1):
                self.assertEqual({"superseded": 2, "written": 1},
                                 gi.drain_once(spool, actor="t", writer=Collect(), now=4))
            self.assertEqual(["retry"], [r[0] for r in spool.due(10)])
            for (reason,) in spool.conn.execute("SELECT reason FROM deliveries WHERE state='superseded'"):
                self.assertTrue(reason.endswith("delivery hydrate"))
            peer.conn.close()
            spool.conn.close()

    def test_app_identity_and_fractional_instant_ties(self):
        spool = gi.Spool(":memory:")
        for i, (app, stamp) in enumerate([(1, "01:00:00.0000001Z"), (1, "03:00:00.00000010+02:00"),
                                          (2, "02:00:00Z"), (1, "01:00:00Z")]):
            payload = delivery("check_run.completed")["body"]
            payload["check_run"].update(app={"id": app}, completed_at="2026-11-01T" + stamp)
            spool.add(str(i), "check_run", payload, now=i)
        mapping, sha = gi.load_mapping()
        rows, changed = spool.select_due(4, 50, actor="t", repos=None, mapping=mapping, mapping_sha=sha)
        self.assertEqual(1, changed)
        self.assertEqual(["0", "1", "2"], [row[0] for row in rows])

    def test_index_rechecks_winner_and_scope_before_reduction(self):
        for mutation in ("retry", "foreign", "changed", "deleted"):
            with self.subTest(mutation=mutation):
                spool = gi.Spool(":memory:")
                spool.add("old", "workflow_run", self.run_payload(), now=0)
                spool.add("winner", "workflow_run", self.run_payload(
                    terminal=True, stamp="2026-11-01T02:00:00Z"), now=1)
                with patch.object(gi.time, "monotonic", side_effect=[0, 0, 20]):
                    self.assertEqual({"coalescing": 1}, gi.drain_once(spool, actor="t", writer=Collect(), now=2))
                repos = None
                if mutation == "retry":
                    spool.retry("winner", 0, 2, "uncertain")
                elif mutation == "foreign":
                    repos = {"another/project"}
                elif mutation == "changed":
                    spool.hydrated("winner", self.run_payload(name="different"))
                else:
                    spool.conn.execute("DELETE FROM deliveries WHERE id='winner'")
                result = gi.drain_once(spool, actor="t", writer=Collect(), now=3, repos=repos)
                self.assertNotIn("superseded", result)
                self.assertEqual("foreign" if repos else "written", spool.conn.execute(
                    "SELECT state FROM deliveries WHERE id='old'").fetchone()[0])
                spool.conn.close()

    def test_legacy_spool_spanning_windows_has_one_final_winner(self):
        spool = gi.Spool(":memory:")
        for i in range(550):
            spool.add(str(i), "workflow_run", self.run_payload(), now=i)
        spool.add("middle", "workflow_run", self.run_payload(stamp="2026-11-01T02:00:00Z"), now=550)
        spool.add("final", "workflow_run", self.run_payload(terminal=True, stamp="2026-11-01T03:00:00Z"), now=551)
        spool.conn.execute("DELETE FROM run_index")
        writer = Collect()
        self.assertEqual({"superseded": 551, "written": 1},
                         gi.drain_once(spool, actor="t", writer=writer, now=600))
        self.assertEqual(1, len(writer.bodies))
        self.assertEqual([("superseded pending state by delivery final",)], spool.conn.execute(
            "SELECT DISTINCT reason FROM deliveries WHERE state='superseded'").fetchall())
        spool.conn.close()

    def test_workflow_preview_is_read_only_and_matches_drain(self):
        for legacy in (True, False):
            with tempfile.TemporaryDirectory() as tmp:
                path = str(Path(tmp) / "spool.db")
                spool = gi.Spool(path)
                old = self.run_payload(terminal=True)
                new = self.run_payload(terminal=True,
                                       stamp="2026-11-01T02:00:00Z")
                if legacy:
                    for payload in (old, new):
                        del payload["workflow_run"]["workflow_id"]
                spool.add("old", "workflow_run", old, now=0)
                spool.add("new", "workflow_run", new, now=1)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    gi.main(["drain", "--preview-coalescing", "--spool", path, "--actor", "t"])
                self.assertEqual({"pending": 2, "would_supersede": 1}, json.loads(output.getvalue()))
                self.assertEqual({"pending": 2}, spool.counts())
                self.assertEqual({"superseded": 1, "written": 1},
                                 gi.drain_once(spool, actor="t", writer=Collect(), now=2))
                spool.conn.close()

    def test_other_repository_kept(self):
        spool = gi.Spool(":memory:")
        old = self.run_payload()
        other_repo = self.run_payload(terminal=True, stamp="2026-11-01T02:00:00Z")
        other_repo["repository"].update(node_id="R_other", full_name="example/other")
        spool.add("old", "workflow_run", old, now=0)
        spool.add("new", "workflow_run", other_repo, now=1)
        self.assertNotIn("superseded", gi.drain_once(spool, actor="t", writer=Collect(), now=2))

    def test_coalescing_transaction_rolls_back_and_terminal_is_retained_on_write_failure(self):
        spool = gi.Spool(":memory:")
        spool.add("old", "workflow_run", self.run_payload(), now=0)
        spool.add("middle", "workflow_run", self.run_payload(stamp="2026-11-01T01:30:00Z"), now=.5)
        spool.add("new", "workflow_run", self.run_payload(terminal=True,
                  stamp="2026-11-01T02:00:00Z"), now=1)
        spool.conn.execute("CREATE TRIGGER refuse_supersede BEFORE UPDATE ON deliveries "
                           "WHEN NEW.state='superseded' AND NEW.id='middle' BEGIN SELECT RAISE(ABORT, 'test'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            gi.drain_once(spool, actor="t", writer=Collect(), now=2)
        self.assertEqual({"pending": 3}, spool.counts())
        spool.conn.execute("DROP TRIGGER refuse_supersede")
        self.assertEqual({"superseded": 2, "retry": 1},
                         gi.drain_once(spool, actor="t", writer=Collect(fail=1), now=2))
        self.assertEqual({"written": 1}, gi.drain_once(spool, actor="t", writer=Collect(), now=100))

    def test_batch_bound_and_cli_validation(self):
        spool = gi.Spool(":memory:")
        for i in range(51):
            spool.add(str(i), "ping", {}, now=i)
        self.assertEqual({"ignored": 50}, gi.drain_once(spool, actor="t", writer=Collect(), now=100))
        self.assertEqual({"ignored": 1}, gi.drain_once(spool, actor="t", writer=Collect(), now=100,
                                                      batch_limit=200))
        for limit in (0, -1, gi.MAX_PENDING + 1):
            with self.assertRaises(ValueError):
                gi.drain_once(spool, actor="t", writer=Collect(), batch_limit=limit)
            with self.assertRaises(SystemExit) as exc:
                gi.main(["drain", "--spool", ":memory:", "--actor", "t", "--batch-limit", str(limit)])
            self.assertEqual(2, exc.exception.code)


class BatchTests(unittest.TestCase):
    def spool(self, count=8):
        spool = gi.Spool(":memory:")
        for i in range(count):
            payload = copy.deepcopy(delivery("check_run.completed")["body"])
            payload["check_run"]["node_id"] = f"CR_batch_{i}"
            payload["check_run"]["id"] = 1000 + i
            spool.add(f"d{i}", "check_run", payload, now=0)
        return spool

    def writer(self):
        writer = Collect()
        writer.batch = True
        return writer

    def test_batch_keeps_all_activities_in_one_write(self):
        spool, writer = self.spool(), self.writer()
        self.assertEqual({"written": 8}, gi.drain_once(spool, actor="t", writer=writer, now=1))
        self.assertEqual(1, len(writer.bodies))
        self.assertEqual(8, sum(n["type"] == "GitHubActivity" for n in writer.bodies[0]["nodes"]))
        self.assertEqual(1, sum(n["type"] == "GitHubRepository" for n in writer.bodies[0]["nodes"]))
        self.assertEqual({}, gi.drain_once(spool, actor="t", writer=writer, now=2))

    def test_batch_limit_bounds_delivery_count_and_body_is_deterministic(self):
        bodies = []
        for _ in range(2):
            spool, writer = self.spool(), self.writer()
            self.assertEqual({"written": 3}, gi.drain_once(
                spool, actor="t", writer=writer, now=1, batch_limit=3))
            self.assertEqual({"written": 3, "pending": 5}, spool.counts())
            bodies.append(writer.bodies)
            spool.conn.close()
        self.assertEqual(bodies[0], bodies[1])

    def test_refusal_split_reuses_first_successful_repository_assertion(self):
        spool, accepted = self.spool(), []

        def writer(body):
            if sum(n["type"] == "GitHubActivity" for n in body["nodes"]) > 1:
                raise gi.EpisodeRefused("split batch")
            accepted.append(body)

        writer.batch = True
        self.assertEqual({"written": 8}, gi.drain_once(spool, actor="t", writer=writer, now=1))
        self.assertEqual(8, len(accepted))
        self.assertEqual(1, sum(gi.repository_digest(body) is not None for body in accepted))
        for body in accepted:
            self.assertTrue(any(edge["relation"] == "inGitHubRepository"
                                and edge["target"] == "github.R_kgDOTvaTnA" for edge in body["edges"]))

    def test_batch_preserves_repository_change_back_to_previous_value(self):
        spool, writer = self.spool(1), self.writer()
        gi.drain_once(spool, actor="t", writer=writer, now=1)
        changed = delivery("push")["body"]
        changed["repository"]["html_url"] += "-renamed"
        spool.add("changed", "push", changed, now=2)
        spool.add("original", "pull_request", delivery("pull_request.closed")["body"], now=3)
        self.assertEqual({"written": 2}, gi.drain_once(spool, actor="t", writer=writer, now=4))
        original, renamed, restored = map(gi.repository_digest, writer.bodies)
        self.assertNotEqual(original, renamed)
        self.assertEqual(original, restored)
        self.assertEqual(original[1], spool.repo_asserted(original[0]))

    def test_permanent_refusal_isolated_and_peers_land(self):
        spool, accepted = self.spool(), []
        def writer(body):
            if any(n["name"] == "github.CR_batch_3" for n in body["nodes"]):
                raise gi.EpisodeRefused("bad delivery")
            accepted.append(body)
        writer.batch = True
        # Earlier peers landed the repository, so the isolated refusal was
        # edge-only. A full retry must confirm it before quarantine.
        self.assertEqual({"written": 7, "retry": 1},
                         gi.drain_once(spool, actor="t", writer=writer, now=1))
        self.assertEqual({"written": 7, "pending": 1}, spool.counts())
        self.assertEqual({"refused": 1}, gi.drain_once(spool, actor="t", writer=writer, now=1000))
        self.assertEqual({"written": 7, "quarantined": 1}, spool.counts())
        self.assertEqual(7, sum(n["type"] == "GitHubActivity" for b in accepted for n in b["nodes"]))

    def test_indeterminate_batch_retries_every_delivery(self):
        spool, writer = self.spool(), self.writer()
        writer.fail = 1
        self.assertEqual({"retry": 8}, gi.drain_once(spool, actor="t", writer=writer, now=1))
        self.assertIsNone(spool.repo_asserted("github.R_kgDOTvaTnA"))
        # The failed 8-delivery write halved the persisted write size.
        self.assertEqual(4, spool.get_state(gi.BATCH_SIZE_STATE))
        self.assertEqual({"written": 8}, gi.drain_once(spool, actor="t", writer=writer, now=1000))
        self.assertEqual([4, 4], [sum(n["type"] == "GitHubActivity" for n in b["nodes"])
                                  for b in writer.bodies])
        self.assertEqual(8, spool.get_state(gi.BATCH_SIZE_STATE))

    def test_store_slower_than_timeout_for_large_bodies_does_not_stall(self):
        # A store that times out on any write of more than two deliveries. With
        # a fixed write size every pass retried the same oversized batch forever.
        spool, accepted = self.spool(), []
        def writer(body):
            if sum(n["type"] == "GitHubActivity" for n in body["nodes"]) > 2:
                raise TimeoutError("read timed out")
            accepted.append(body)
        writer.batch = True
        now, passes = 1, 0
        while spool.counts().get("pending") and passes < 10:
            gi.drain_once(spool, actor="t", writer=writer, now=now)
            now, passes = now + 1000, passes + 1
        self.assertEqual({"written": 8}, spool.counts())
        self.assertEqual(8, sum(n["type"] == "GitHubActivity" for b in accepted for n in b["nodes"]))
        self.assertLessEqual(passes, 3)

    def test_node_limit_closes_a_write_before_it_grows_too_large(self):
        # Eight checks of one repository merge into 17 nodes. A store that needs
        # time per node and times out above seven must see no larger write.
        spool, accepted = self.spool(), []
        def writer(body):
            if len(body["nodes"]) > 7:
                raise TimeoutError("read timed out")
            accepted.append(body)
        writer.batch = True
        self.assertEqual({"written": 8}, gi.drain_once(spool, actor="t", writer=writer, now=1, node_limit=7))
        self.assertGreater(max(len(b["nodes"]) for b in accepted), 5)
        self.assertEqual(8, sum(n["type"] == "GitHubActivity" for b in accepted for n in b["nodes"]))

    def test_node_limit_never_splits_a_delivery_and_zero_means_none(self):
        spool, writer = self.spool(), self.writer()
        self.assertEqual({"written": 8}, gi.drain_once(spool, actor="t", writer=writer, now=1, node_limit=1))
        self.assertEqual(8, len(writer.bodies))
        spool, writer = self.spool(), self.writer()
        self.assertEqual({"written": 8}, gi.drain_once(spool, actor="t", writer=writer, now=1, node_limit=0))
        self.assertEqual([17], [len(b["nodes"]) for b in writer.bodies])
        with self.assertRaises(ValueError):
            gi.drain_once(spool, actor="t", writer=writer, node_limit=-1)
        with self.assertRaises(SystemExit) as exc:
            gi.main(["drain", "--spool", ":memory:", "--actor", "t", "--write-node-limit", "-1"])
        self.assertEqual(2, exc.exception.code)

    def test_node_limit_reaches_the_writes_from_the_drain_command(self):
        for flags, largest in ((["--write-node-limit", "7"], 7), ([], 17)):
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as tmp:
                path, writer = str(Path(tmp) / "s.db"), self.writer()
                spool = gi.Spool(path)
                for delivery_id, body in self.spool().conn.execute("SELECT id, body FROM deliveries"):
                    spool.add(delivery_id, "check_run", json.loads(body), now=0)
                spool.conn.close()
                with patch.object(gi, "Writer", return_value=writer), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(0, gi.main(["drain", "--spool", path, "--actor", "t", "--post", *flags]))
                self.assertEqual(8, sum(n["type"] == "GitHubActivity" for b in writer.bodies for n in b["nodes"]))
                self.assertEqual(largest, max(len(b["nodes"]) for b in writer.bodies))

    def test_node_limit_reaches_the_writes_from_the_loop(self):
        spool, writer, stop, wake = self.spool(), self.writer(), threading.Event(), threading.Event()

        def write(body):
            writer(body)
            stop.set()
            wake.set()

        write.batch = True
        gi.run_drain_loop(spool, actor="t", writer=write, repos=None, wake=wake, stop=stop, node_limit=7)
        self.assertEqual(8, sum(n["type"] == "GitHubActivity" for b in writer.bodies for n in b["nodes"]))
        self.assertEqual(7, max(len(b["nodes"]) for b in writer.bodies))

    def test_serve_and_poll_hand_the_node_limit_on(self):
        class Started(Exception):
            pass

        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "secret"
            secret.write_text("fixture")
            common = ["--spool", ":memory:", "--actor", "t", "--repo", "o/r", "--write-node-limit", "7"]
            with patch.object(gi, "LimitedServer"), \
                    patch.object(gi.threading, "Thread", side_effect=Started) as thread:
                with self.assertRaises(Started):
                    gi.main(["serve", *common, "--secret-file", str(secret), "--listen", "127.0.0.1:0"])
            self.assertIs(gi.run_drain_loop, thread.call_args.kwargs["target"])
            self.assertEqual(7, thread.call_args.kwargs["kwargs"]["node_limit"])
            with patch.object(gi.Poller, "cycle", return_value={}), \
                    patch.object(gi, "drain_once", return_value={}) as drain, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, gi.main(["poll", *common, "--once"]))
            self.assertEqual(7, drain.call_args.kwargs["node_limit"])

    def test_write_size_never_exceeds_a_lowered_batch_limit(self):
        spool, writer = self.spool(), self.writer()
        spool.set_state(gi.BATCH_SIZE_STATE, 50)
        self.assertEqual({"written": 3}, gi.drain_once(
            spool, actor="t", writer=writer, now=1, batch_limit=3))
        self.assertEqual(1, len(writer.bodies))

    def test_duplicate_within_batch_is_settled_after_acknowledgement(self):
        spool, writer = self.spool(1), self.writer()
        payload = json.loads(spool.conn.execute("SELECT body FROM deliveries").fetchone()[0])
        spool.add("duplicate", "check_run", payload, now=0)
        self.assertEqual({"written": 1, "duplicate": 1},
                         gi.drain_once(spool, actor="t", writer=writer, now=1))
        self.assertEqual(1, len(writer.bodies))

    def test_conflicting_repository_versions_use_separate_writes(self):
        spool, writer = self.spool(1), self.writer()
        payload = copy.deepcopy(delivery("push")["body"])
        payload["repository"]["html_url"] += "-renamed"
        spool.add("changed", "push", payload, now=0)
        self.assertEqual({"written": 2}, gi.drain_once(spool, actor="t", writer=writer, now=1))
        self.assertEqual(2, len(writer.bodies))

    def test_malformed_delivery_does_not_poison_batch(self):
        spool, writer = self.spool(), self.writer()
        spool.add("bad", "check_run", {}, now=0)
        self.assertEqual({"written": 8, "quarantined": 1},
                         gi.drain_once(spool, actor="t", writer=writer, now=1))
        self.assertEqual(1, len(writer.bodies))

    def test_semantic_validation_refusal_is_not_success(self):
        from unittest import mock
        import planes
        with mock.patch.object(planes, "_post", return_value={"conforms": False}):
            spool = self.spool(2)
            self.assertEqual({"refused": 2}, gi.drain_once(spool, actor="t", writer=gi.Writer(), now=1))
        self.assertEqual({"quarantined": 2}, spool.counts())


class ReplayTests(unittest.TestCase):
    def test_recorded_deliveries_end_to_end(self):
        spool = gi.Spool(":memory:")
        counts, bodies = replay(spool)
        self.assertEqual({"written": 8, "ignored": 1}, counts)
        self.assertEqual(1, spool.pending())
        self.assertEqual(8, len({b["name"] for b in bodies}))

    def test_replay_is_byte_identical(self):
        _, first = replay()
        _, second = replay()
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))

    def test_redelivery_is_spooled_once(self):
        spool = gi.Spool(":memory:")
        rec = delivery("pull_request.closed")
        self.assertEqual("accepted", spool.add(rec["headers"]["X-GitHub-Delivery"], "pull_request", rec["body"]))
        self.assertEqual("duplicate", spool.add(rec["headers"]["X-GitHub-Delivery"], "pull_request", rec["body"]))
        writer = Collect()
        self.assertEqual({"written": 1}, gi.drain_once(spool, actor="t", writer=writer))
        self.assertEqual({}, gi.drain_once(spool, actor="t", writer=writer))

    def test_repository_metadata_is_asserted_once_not_per_delivery(self):
        """aegis-xxoa.5.1: 12,500 deliveries re-asserted the same 7 repository
        values under 12,500 sources. Across N deliveries optional metadata
        rides in ONE body; later bodies reference only its IRI through edges."""
        _, bodies = replay()
        repo = "github.R_kgDOTvaTnA"
        carrying = [b for b in bodies if any(n["type"] == "GitHubRepository" and "description" in n for n in b["nodes"])]
        self.assertEqual(1, len(carrying))
        self.assertGreater(len(bodies), 1)
        self.assertTrue(all(not any(n["type"] == "GitHubRepository" for n in b["nodes"])
                            for b in bodies[1:]))
        for b in bodies:
            self.assertTrue(any(e["target"] == repo and e["relation"] == "inGitHubRepository"
                                for e in b["edges"]), b["name"])

    def test_changed_repository_metadata_is_written_again(self):
        spool = gi.Spool(":memory:")
        first, second = delivery("push")["body"], delivery("pull_request.closed")["body"]
        changed = copy.deepcopy(delivery("check_run.completed")["body"])
        changed["repository"]["html_url"] = "https://github.com/intigraph/camayoc-renamed"
        for i, (event, payload) in enumerate((("push", first), ("pull_request", second),
                                              ("check_run", changed))):
            spool.add(f"d{i}", event, payload, now=i)
        writer = Collect()
        self.assertEqual({"written": 3}, gi.drain_once(spool, actor="t", writer=writer, now=10))
        repos = [[n for n in b["nodes"] if n["type"] == "GitHubRepository"] for b in writer.bodies]
        self.assertEqual([True, False, True], [bool(r) and "githubUrl" in r[0]["properties"] for r in repos])
        self.assertEqual("https://github.com/intigraph/camayoc-renamed", repos[2][0]["properties"]["githubUrl"])

    def test_transport_retries_keep_unchanged_repository_reference_only(self):
        spool = gi.Spool(":memory:")
        writer = Collect()
        for i, name in enumerate(("push", "pull_request.closed", "check_run.completed")):
            rec = delivery(name)
            now = i * 100
            spool.add(str(i), rec["headers"]["X-GitHub-Event"], rec["body"], now=now)
            if i:
                self.assertEqual({"retry": 1}, gi.drain_once(
                    spool, actor="tester", writer=Collect(fail=1), now=now))
            self.assertEqual({"written": 1}, gi.drain_once(
                spool, actor="tester", writer=writer, now=now + 10))
            expected = episode(name)
            if i:
                expected["nodes"] = [n for n in expected["nodes"] if n["type"] != "GitHubRepository"]
            self.assertEqual(expected, writer.bodies[-1])

    def test_a_failed_write_does_not_mark_the_repository_written(self):
        spool = gi.Spool(":memory:")
        spool.add("d1", "push", delivery("push")["body"], now=0)
        self.assertEqual({"retry": 1}, gi.drain_once(spool, actor="t", writer=Collect(fail=1), now=1))
        self.assertIsNone(spool.repo_asserted("github.R_kgDOTvaTnA"))
        writer = Collect()
        self.assertEqual({"written": 1}, gi.drain_once(spool, actor="t", writer=writer, now=1000))
        self.assertTrue(any(n["type"] == "GitHubRepository" for n in writer.bodies[0]["nodes"]))

    def test_refusal_without_repository_retries_with_it(self):
        """If the store refuses a body that relied on the repository already
        being there (rebuilt store), the next attempt asserts it in full;
        only a full body's refusal is quarantined as permanent."""
        spool = gi.Spool(":memory:")
        spool.add("d0", "push", delivery("push")["body"], now=0)
        gi.drain_once(spool, actor="t", writer=Collect(), now=1)
        spool.add("d1", "pull_request", delivery("pull_request.closed")["body"], now=2)
        seen: list[dict] = []

        def refuse(body):
            seen.append(body)
            raise gi.EpisodeRefused("sh:class GitHubRepository")
        self.assertEqual({"retry": 1}, gi.drain_once(spool, actor="t", writer=refuse, now=3))
        self.assertEqual([], [n for n in seen[0]["nodes"] if n["type"] == "GitHubRepository"])
        self.assertIsNone(spool.repo_asserted("github.R_kgDOTvaTnA"))
        writer = Collect()
        self.assertEqual({"written": 1}, gi.drain_once(spool, actor="t", writer=writer, now=1000))
        self.assertTrue(any(n["type"] == "GitHubRepository" for n in writer.bodies[0]["nodes"]))
        self.assertIsNotNone(spool.repo_asserted("github.R_kgDOTvaTnA"))

    def test_repository_refusal_retry_survives_an_interleaved_success_and_restart(self):
        for permanent in (False, True):
            with self.subTest(permanent=permanent), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "spool.db"
                spool = gi.Spool(str(path))
                spool.add("first", "push", delivery("push")["body"], now=0)
                gi.drain_once(spool, actor="t", writer=Collect(), now=1)
                spool.add("retry", "pull_request", delivery("pull_request.closed")["body"], now=2)

                def refuse(body):
                    raise gi.EpisodeRefused("sh:class GitHubRepository")

                self.assertEqual({"retry": 1}, gi.drain_once(
                    spool, actor="t", writer=refuse, now=3))
                # A different delivery restores the shared repository digest.
                spool.add("peer", "check_run", delivery("check_run.completed")["body"], now=4)
                self.assertEqual({"written": 1}, gi.drain_once(
                    spool, actor="t", writer=Collect(), now=5))
                self.assertIsNotNone(spool.repo_asserted("github.R_kgDOTvaTnA"))
                self.assertEqual({"retry": 1}, gi.drain_once(
                    spool, actor="t", writer=Collect(fail=1), now=100))
                spool.conn.close()
                spool = gi.Spool(str(path))
                seen = []

                def retry(body):
                    seen.append(body)
                    if permanent:
                        raise gi.EpisodeRefused("sh:class GitHubRepository")

                self.assertEqual({"refused" if permanent else "written": 1},
                                 gi.drain_once(spool, actor="t", writer=retry, now=1000))
                self.assertEqual(1, len(seen))
                self.assertTrue(any(n["type"] == "GitHubRepository" for n in seen[0]["nodes"]))
                self.assertEqual({}, gi.drain_once(spool, actor="t", writer=retry, now=2000))
                spool.conn.close()

    def test_failed_write_stays_pending_then_lands(self):
        spool = gi.Spool(":memory:")
        rec = delivery("push")
        spool.add("d1", "push", rec["body"], now=0)
        writer = Collect(fail=1)
        self.assertEqual({"retry": 1}, gi.drain_once(spool, actor="t", writer=writer, now=1))
        self.assertEqual({}, gi.drain_once(spool, actor="t", writer=writer, now=2))  # backing off
        self.assertEqual({"written": 1}, gi.drain_once(spool, actor="t", writer=writer, now=100))
        self.assertEqual({"written": 1}, spool.counts())

    def test_http_400_refusal_is_quarantined_not_retried_forever(self):
        """aegis-n0wc: a 400 from the /episode POST refuses these exact bytes;
        quarantine with the reason. A 400 from /graph/create or /graph/label
        (wu, PR #261), and 401/403/408/429/5xx or transport errors on any
        call, keep the existing retry. Drives the real Writer."""
        import io
        import urllib.error
        from unittest import mock
        import planes

        def post_failing(path, code):
            def _post(endpoint, body, **kwargs):
                if endpoint != path:
                    return {}
                try:
                    raise urllib.error.HTTPError("http://q" + endpoint, code, "x", {},
                                                 io.BytesIO(b'{"error":"refused"}'))
                except urllib.error.HTTPError as e:
                    raise planes.PlaneError(f"{endpoint} failed: HTTP {code}") from e
            return _post

        def spool_with(n):
            spool = gi.Spool(":memory:")
            for i, name in enumerate(("push", "pull_request.closed", "check_run.completed")[:n]):
                rec = delivery(name)
                spool.add(f"d{i}", rec["headers"]["X-GitHub-Event"], rec["body"], now=0)
            return spool

        spool = spool_with(1)
        with mock.patch.object(planes, "_post", post_failing("/episode", 400)):
            self.assertEqual({"refused": 1}, gi.drain_once(spool, actor="t", writer=gi.Writer(), now=1))
        self.assertEqual({"quarantined": 1}, spool.counts())
        reason, = spool.conn.execute("SELECT reason FROM deliveries WHERE id='d0'").fetchone()
        self.assertIn("permanent refusal", reason)
        self.assertIn("HTTP 400", reason)

        for path in ("/graph/create", "/graph/label"):
            with self.subTest(path=path):
                spool = spool_with(3)
                with mock.patch.object(planes, "_post", post_failing(path, 400)):
                    counts = gi.drain_once(spool, actor="t", writer=gi.Writer(), now=1)
                self.assertEqual({"retry": 3}, counts)
                self.assertEqual({"pending": 3}, spool.counts())

        for code in (401, 403, 408, 429, 500, 503):
            with self.subTest(code=code):
                spool = spool_with(1)
                with mock.patch.object(planes, "_post", post_failing("/episode", code)):
                    self.assertEqual({"retry": 1}, gi.drain_once(spool, actor="t", writer=gi.Writer(), now=1))
                self.assertEqual({"pending": 1}, spool.counts())

        def transport(endpoint, body, **kwargs):
            if endpoint == "/episode":
                raise planes.PlaneError("/episode gave no answer (TimeoutError)") from TimeoutError()
            return {}
        spool = spool_with(1)
        with mock.patch.object(planes, "_post", transport):
            self.assertEqual({"retry": 1}, gi.drain_once(spool, actor="t", writer=gi.Writer(), now=1))

    def test_unwatched_repository_is_not_written(self):
        spool = gi.Spool(":memory:")
        spool.add("d1", "push", delivery("push")["body"])
        self.assertEqual({"foreign": 1}, gi.drain_once(spool, actor="t", writer=Collect(), repos={"other/repo"}))


def plane_error():
    import planes  # deferred like the module under test
    return planes.PlaneError


def sent_and_lost(kind="timeout"):
    """What planes._post raises for a SENT request that got no usable answer."""
    import planes
    exc = planes.PlaneError("/episode gave no answer; the request may have been applied")
    exc.transport = kind
    return exc


class FakeResponse:
    def __init__(self, raw=b"{}", exc=None):
        self.raw, self.exc = raw, exc

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *args):
        if self.exc is not None:
            raise self.exc
        return self.raw


class DrainDiagnosticTests(unittest.TestCase):
    detail = "EARLY_MARKER" + "x" * 230 + "LATE_MARKER"

    def spool(self):
        spool = gi.Spool(":memory:")
        self.addCleanup(spool.conn.close)
        self.add_push(spool, "a")
        return spool

    def add_push(self, spool, key):
        spool.add(key, "push", {"repository": {"node_id": "R_test", "full_name": "test/project", "pushed_at": 1700000000},
                                "ref": "refs/heads/main", "before": "0" * 40, "after": key * 40}, now=0)

    def test_http_diagnostics(self):
        import planes
        for path, code in [("/graph/create", 400)] + [
                ("/episode", status) for status in (400, 401, 404, 408, 429, 503)]:
            with self.subTest(path=path, code=code):
                spool = self.spool()
                sent = []

                def urlopen(req, timeout=None):
                    if req.full_url.endswith(path):
                        sent.append(json.loads(req.data))
                        raise urllib.error.HTTPError(req.full_url, code, self.detail, {},
                                                     io.BytesIO(self.detail.encode()))
                    return FakeResponse()

                stderr = io.StringIO()
                with patch.object(planes, "auth_token", return_value=None), \
                        patch.object(planes.urllib.request, "urlopen", urlopen), \
                        patch.object(planes.quipu_auth, "write_destination",
                                     return_value=("http://quipu.invalid", {"Authorization": "Bearer test"})), \
                        contextlib.redirect_stderr(stderr):
                    counts = gi.drain_once(spool, actor="t", writer=gi.Writer(), now=1)
                self.assertEqual(1, len(sent))
                self.assertIn("github-ingress write", stderr.getvalue())
                self.assertNotIn("EARLY_MARKER", stderr.getvalue())
                self.assertNotIn("LATE_MARKER", stderr.getvalue())
                refused = path == "/episode" and code == 400
                self.assertEqual({"refused" if refused else "retry": 1}, counts)
                stop = {408: "timeout", 503: "server_error"}.get(code)
                self.assertEqual({stop: 1} if stop else {}, spool.state_prefix(gi.STOPPED_STATE))
                prefix = "permanent refusal: " if refused else ""
                if stop:
                    prefix = f"reconcile:{sent[0]['name']}:{gi.episode_content_hash(sent[0])} "
                row = spool.conn.execute("SELECT state, attempts, reason FROM deliveries").fetchone()
                self.assertEqual(("quarantined" if refused else "pending", int(not refused),
                                  prefix + f"HTTP {code}"), row)

    def split_refusal(self, *, child_timeout=False):
        import planes
        spool = self.spool()
        self.add_push(spool, "b")
        sent = []
        parent = urllib.error.HTTPError("http://quipu.invalid/episode", 400, self.detail, {},
                                        io.BytesIO(self.detail.encode()))
        closed_at_split = []

        def urlopen(req, timeout=None):
            if req.full_url.endswith("/episode"):
                sent.append(json.loads(req.data))
                if len(sent) == 1:
                    raise parent
                closed_at_split.append(parent.closed)
                if child_timeout:
                    raise TimeoutError(self.detail)
            return FakeResponse()

        stderr = io.StringIO()
        with warnings.catch_warnings(), contextlib.redirect_stderr(stderr):
            warnings.simplefilter("always", ResourceWarning)
            with patch.object(planes, "auth_token", return_value=None), \
                    patch.object(planes.urllib.request, "urlopen", urlopen), \
                    patch.object(planes.quipu_auth, "write_destination",
                                 return_value=("http://quipu.invalid", {"Authorization": "Bearer test"})):
                counts = gi.drain_once(spool, actor="t", writer=gi.Writer(), now=1)
            del parent
            gc.collect()
        self.assertNotIn("EARLY_MARKER", stderr.getvalue())
        self.assertNotIn("LATE_MARKER", stderr.getvalue())
        return spool, counts, sent, closed_at_split

    def test_split_closes_refusal_before_successful_children(self):
        _, counts, _, closed = self.split_refusal()
        self.assertEqual({"written": 2}, counts)
        self.assertEqual([True, True], closed)

    def test_split_timeout_keeps_child_receipt_without_parent_status(self):
        spool, counts, sent, _ = self.split_refusal(child_timeout=True)
        self.assertEqual({"retry": 1, "stopped": 1, "deferred": 1}, counts)
        self.assertEqual({"timeout": 1}, spool.state_prefix(gi.STOPPED_STATE))
        self.assertEqual(2, len(sent))
        receipt = f"reconcile:{sent[1]['name']}:{gi.episode_content_hash(sent[1])} "
        rows = spool.conn.execute("SELECT state, attempts, reason FROM deliveries ORDER BY attempts").fetchall()
        self.assertEqual([("pending", 0, None), ("pending", 1, receipt + "timeout")], rows)

    def test_validation_refusal_elided_then_full(self):
        import planes
        spool = self.spool()
        gi.drain_once(spool, actor="t", writer=Collect(), now=1)
        self.add_push(spool, "b")
        full = []

        def post(path, body, **kwargs):
            if path == "/episode":
                full.append(gi.repository_digest(body) is not None)
                return {"conforms": False, "report": self.detail}
            return {}

        with patch.object(planes, "_post", post):
            for now, state, prefix in [(2, "pending", gi.REPO_REFUSAL),
                                       (100, "quarantined", "permanent refusal: ")]:
                gi.drain_once(spool, actor="t", writer=gi.Writer(), now=now)
                row = spool.conn.execute("SELECT state, reason FROM deliveries WHERE id='b'").fetchone()
                self.assertEqual((state, prefix + "validation refused"), row)
        self.assertEqual([False, True], full)

    def test_reconciliation_retains_only_receipt_and_category(self):
        import planes
        spool = self.spool()
        sent = []

        def post(path, body, **kwargs):
            if path == "/episode":
                sent.append(body)
                raise sent_and_lost()
            if path == "/query" and sent:
                raise ValueError(self.detail)
            return {}

        with patch.object(planes, "_post", post):
            for now in (1, 100):
                self.assertEqual({"retry": 1}, gi.drain_once(spool, actor="t", writer=gi.Writer(), now=now))
        self.assertEqual(1, len(sent))
        receipt = f"reconcile:{sent[0]['name']}:{gi.episode_content_hash(sent[0])} "
        self.assertEqual((2, receipt + "UNKNOWN: failure"),
                         spool.conn.execute("SELECT attempts, reason FROM deliveries").fetchone())

    def test_cli_escaped_http_error(self):
        stderr = io.StringIO()
        error = urllib.error.HTTPError("http://quipu.invalid", 503, self.detail, {}, io.BytesIO())
        with patch.object(gi, "Spool", return_value=self.spool()), \
                patch.object(gi, "drain_once", side_effect=error), contextlib.redirect_stderr(stderr):
            self.assertEqual(1, gi.main(["drain", "--spool", ":memory:", "--actor", "t", "--post"]))
        self.assertEqual("github-ingress drain error HTTP 503\n", stderr.getvalue())
        self.assertTrue(error.closed)

    def test_unstructured_failure_cannot_supply_status_or_category(self):
        spool = self.spool()

        def fail(body):
            error = RuntimeError("HTTP 400 " + self.detail)
            error.transport = self.detail
            raise error

        self.assertEqual({"retry": 1}, gi.drain_once(spool, actor="t", writer=fail, now=1))
        self.assertEqual(("failure",), spool.conn.execute("SELECT reason FROM deliveries").fetchone())

    def test_escaped_error_in_loop(self):
        stop = threading.Event()
        stderr = io.StringIO()

        def fail(*args, **kwargs):
            stop.set()
            raise type("PrivateError", (Exception,), {})(self.detail)

        with patch.object(gi, "drain_once", fail), contextlib.redirect_stderr(stderr):
            gi.run_drain_loop(self.spool(), actor="t", writer=gi.Writer(), repos=None,
                              wake=threading.Event(), stop=stop, period=0)
        self.assertEqual("github-ingress drain error failure\n", stderr.getvalue())


class StopTheBatchTests(unittest.TestCase):
    """aegis-4fl: an indeterminate /episode write stops the pass; offline only."""

    def spool(self, count=6):
        spool = gi.Spool(":memory:")
        for i in range(count):
            payload = copy.deepcopy(delivery("check_run.completed")["body"])
            payload["check_run"]["node_id"] = f"CR_stop_{i}"
            payload["check_run"]["id"] = 2000 + i
            spool.add(f"d{i}", "check_run", payload, now=i)  # received order = d0, d1, ...
        return spool

    class Store:
        """An offline store with Quipu's measured semantics: an identical episode
        re-sent after commit is a no-op (qp 0.19.23 2e91bda4: 0 facts, tx 0)."""

        def __init__(self, plan):
            self.plan = list(plan)   # per call: "ok", "lost" (timeout before commit),
            self.committed = {}      # "late" (commits, then the client times out), "refuse"
            self.sends = []          # (canonical body, step) for every request sent

        def __call__(self, body):
            step = self.plan.pop(0) if self.plan else "ok"
            canonical = json.dumps(body, sort_keys=True)
            self.sends.append((canonical, step))
            if step == "refuse":
                raise gi.EpisodeRefused("HTTP 400 refused")
            if step in ("ok", "late"):
                # A re-send of committed bytes changes nothing; different bytes would.
                self.committed.setdefault(body["name"], canonical)
                if self.committed[body["name"]] != canonical:
                    raise AssertionError(f"{body['name']} re-sent with different content")
            if step in ("lost", "late"):
                raise sent_and_lost()

    def test_timeout_before_commit_stops_pass_and_nothing_is_lost(self):
        spool, store = self.spool(), self.Store(["ok", "lost"])
        out = gi.drain_once(spool, actor="t", writer=store, now=10)
        self.assertEqual({"written": 1, "retry": 1, "stopped": 1, "deferred": 4}, out)
        self.assertEqual(2, len(store.sends))           # no doomed sends after the stall
        attempts = dict(spool.conn.execute("SELECT id, attempts FROM deliveries"))
        self.assertEqual({"d0": 0, "d1": 1, "d2": 0, "d3": 0, "d4": 0, "d5": 0}, attempts)
        self.assertEqual({"written": 1, "pending": 5}, spool.counts())
        self.assertEqual(1, spool.get_state(gi.STOPPED_STATE + "timeout"))
        out = gi.drain_once(spool, actor="t", writer=store, now=1000)
        self.assertEqual({"written": 5}, out)
        self.assertEqual({"written": 6}, spool.counts())
        self.assertEqual(7, len(store.sends))           # 6 deliveries + exactly 1 re-send
        self.assertEqual(6, len(store.committed))

    def test_reconcile_indeterminate_episode_before_retry(self):
        import planes
        for outcome in ("present", "absent", "failure", "truncated", "partial", "conflict", "batch", "unlabel", "existing"):
            with self.subTest(outcome=outcome):
                count = 3 if outcome == "batch" else 1
                spool = self.spool(0 if outcome == "unlabel" else count)
                if outcome == "unlabel":
                    spool.add("remove", "pull_request", label_delivery("unlabeled"), now=1)
                sends, reads, updates = [], [], []

                def post(path, body, **kwargs):
                    if path == "/episode":
                        sends.append(body)
                        if len(sends) == 1:
                            raise sent_and_lost()
                    if path == "/update":
                        updates.append(body)
                        return {"retracted": 1, "asserted": 1}
                    if path == "/query":
                        if body["query"].startswith("ASK"):
                            return {"result": outcome == "existing"}
                        reads.append(body["query"])
                        if outcome == "failure":
                            raise sent_and_lost()
                        if outcome == "absent":
                            return {"rows": []}
                        if outcome == "truncated":
                            return {"rows": [], "truncated": True}
                        if outcome == "partial":
                            return {"rows": [{"at": "2026-10-28T00:00:00Z"}]}
                        digest = "other" if outcome == "conflict" else gi.episode_content_hash(sends[0])
                        return {"rows": [{"at": "2026-10-28T00:00:00Z", "hash": digest}]}
                    return {}

                with patch.object(planes, "_post", post):
                    self.assertEqual({"retry": count}, gi.drain_once(spool, actor="t", writer=gi.Writer(), now=10))
                    self.assertEqual([], reads)
                    result = gi.drain_once(spool, actor="t", writer=gi.Writer(), now=100)
                    self.assertEqual(1, len(reads))
                    self.assertIn(f"GRAPH <{gi.graph_iri()}>", reads[0])
                    self.assertIn(f"<{gi._base_ns()}episode_{sends[0]['name'].replace(':', '_')}>", reads[0])
                    self.assertIn("generatedAtTime", reads[0])
                    self.assertIn(f"<{gi._base_ns()}contentHash>", reads[0])
                    self.assertEqual(2 if outcome == "absent" else 1, len(sends))
                    self.assertEqual(int(outcome in ("unlabel", "existing")), len(updates))
                    if outcome == "existing":
                        self.assertFalse(any(n["type"] == "GitHubRepository" for n in sends[0]["nodes"]))
                    if outcome in ("failure", "truncated", "partial", "conflict"):
                        self.assertEqual({"retry": 1}, result)
                        self.assertEqual({"pending": 1}, spool.counts())
                        self.assertIn("UNKNOWN", spool.conn.execute("SELECT reason FROM deliveries").fetchone()[0])
                        gi.drain_once(spool, actor="t", writer=gi.Writer(), now=200)
                        self.assertEqual(2, len(reads))
                        self.assertEqual(1, len(sends))
                    else:
                        self.assertEqual({"written": count}, result)
                        self.assertEqual(result, spool.counts())

    def test_writer_without_readback_resends_identical_bytes(self):
        spool, store = self.spool(2), self.Store(["late"])
        self.assertEqual({"retry": 1, "stopped": 1, "deferred": 1},
                         gi.drain_once(spool, actor="t", writer=store, now=10))
        self.assertEqual(1, len(store.sends))
        self.assertEqual({"written": 2}, gi.drain_once(spool, actor="t", writer=store, now=1000))
        self.assertEqual(3, len(store.sends))           # the late write once more, its peer once
        first, resend = store.sends[0][0], store.sends[1][0]
        self.assertEqual(first, resend)                 # byte-identical re-send: a store no-op
        self.assertEqual(2, len(store.committed))
        self.assertEqual({"written": 2}, spool.counts())
        self.assertEqual({}, gi.drain_once(spool, actor="t", writer=store, now=5000))
        self.assertEqual(3, len(store.sends))           # nothing is sent again after it lands

    def test_refusal_mid_batch_is_quarantined_and_the_pass_continues(self):
        # A full (non-elided) body is the only one a refusal can judge permanent.
        spool, store = self.spool(4), self.Store(["refuse", "ok", "ok", "ok"])
        self.assertEqual({"written": 3, "refused": 1}, gi.drain_once(spool, actor="t", writer=store, now=10))
        self.assertEqual({"written": 3, "quarantined": 1}, spool.counts())
        self.assertEqual({}, spool.state_prefix(gi.STOPPED_STATE))

    def test_poison_head_is_set_aside_after_three_consecutive_stops(self):
        spool = self.spool(3)

        def writer(body):
            if "CR_stop_0" in json.dumps(body):
                raise sent_and_lost()
        now = 10
        for loop in range(3):
            out = gi.drain_once(spool, actor="t", writer=writer, now=now)
            self.assertEqual(loop + 1, spool.get_state(gi.STOPPED_STATE + "timeout"))
            self.assertEqual(2, out["deferred"])
            self.assertEqual(loop == 2, out.get("set_aside") == 1)
            now += 1000                                   # past every backoff
        d0 = spool.conn.execute("SELECT state, attempts, next_at, reason FROM deliveries WHERE id='d0'").fetchone()
        self.assertEqual("pending", d0[0])                # set aside, never lost
        self.assertEqual(3, d0[1])                        # every attempt counted once
        self.assertGreaterEqual(d0[2], now - 1000 + gi.SET_ASIDE_SECONDS)
        self.assertIn("set aside", d0[3])
        self.assertEqual({}, spool.state_prefix(gi.STOP_HEAD_STATE))
        # The drain is no longer wedged: the others land on the next loop.
        self.assertEqual({"written": 2}, gi.drain_once(spool, actor="t", writer=writer, now=now))

    def test_streak_resets_when_a_pass_does_not_stop(self):
        spool = self.spool(2)
        store = self.Store(["lost", "ok", "ok"])
        gi.drain_once(spool, actor="t", writer=store, now=10)
        self.assertEqual({"d0": 1.0}, spool.state_prefix(gi.STOP_HEAD_STATE))
        gi.drain_once(spool, actor="t", writer=store, now=1000)
        self.assertEqual({}, spool.state_prefix(gi.STOP_HEAD_STATE))

    def test_local_errors_before_any_send_never_stop_the_pass(self):
        # Review finding 1: a local OSError (or one wrapped in PlaneError) is not
        # an ambiguous write. Every delivery retries; nothing stops or is set aside.
        for exc in (FileNotFoundError("credential file"), PermissionError("state dir"),
                    OSError("local"), plane_error()("wrapped local")):
            with self.subTest(exc=type(exc).__name__):
                spool, sends = self.spool(3), []

                def writer(body, exc=exc):
                    sends.append(body["name"])
                    if isinstance(exc, plane_error()):
                        raise exc from PermissionError("before send")
                    raise exc
                self.assertEqual({"retry": 3}, gi.drain_once(spool, actor="t", writer=writer, now=10))
                self.assertEqual(3, len(sends))
                self.assertEqual({}, spool.state_prefix(gi.STOPPED_STATE))
                self.assertEqual({}, spool.state_prefix(gi.STOP_HEAD_STATE))

    def drive_real_post(self, urlopen, presend=None):
        """Drain 3 deliveries through the real Writer and planes._post, offline."""
        from unittest import mock
        import planes
        sends = []

        def fake_urlopen(req, timeout=None):
            sends.append(req.full_url.rsplit("/", 1)[-1])
            return urlopen(req)

        def destination(server, path, body, auth):
            if presend is not None:
                raise presend
            return "http://quipu.invalid", {"Authorization": "Bearer test"}
        spool = self.spool(3)
        # One delivery per write, so "the rest of the pass" is observable.
        spool.set_state(gi.BATCH_SIZE_STATE, 1)
        # An interposed urlopen: connect completion is UNKNOWN to planes.
        with mock.patch.object(planes.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(planes.quipu_auth, "write_destination", destination):
            out = gi.drain_once(spool, actor="t", writer=gi.Writer(), now=10)
        return spool, out, [s for s in sends if s == "episode"]

    def test_truncated_response_after_send_stops_the_pass(self):
        # Review finding 2: IncompleteRead is an HTTPException, outside OSError.
        def urlopen(req):
            if req.full_url.endswith("/episode"):
                return FakeResponse(exc=http.client.IncompleteRead(b"{", 40))
            return FakeResponse()
        spool, out, episodes = self.drive_real_post(urlopen)
        self.assertEqual(1, len(episodes))                # one send, then stop
        self.assertEqual({"retry": 1, "stopped": 1, "deferred": 2}, out)
        self.assertEqual({"connection": 1.0}, spool.state_prefix(gi.STOPPED_STATE))
        attempts = dict(spool.conn.execute("SELECT id, attempts FROM deliveries"))
        self.assertEqual({"d0": 1, "d1": 0, "d2": 0}, attempts)  # the tail untouched

    def test_batched_write_commits_late_then_regroups_without_duplicate_facts(self):
        # Review (rex-8), main's batching (#349/#360): a MULTI-delivery write commits
        # and then times out while the rest of the pass is still pending. The pass
        # stops (tail untouched), the persisted write size shrinks, and the retry
        # regroups the deliveries. Every activity is committed once with identical
        # content, whatever grouping carried it.
        spool = self.spool(6)
        spool.set_state(gi.BATCH_SIZE_STATE, 3)            # writes: [d0 d1 d2] [d3 d4 d5]
        committed, sends = {}, []

        def activities(body):
            return {n["name"]: json.dumps(n, sort_keys=True)
                    for n in body["nodes"] if n["type"] == "GitHubActivity"}

        def writer(body):
            acts = activities(body)
            sends.append(sorted(acts))
            for name, node in acts.items():          # the store applies the whole body
                if committed.setdefault(name, node) != node:
                    raise AssertionError(f"{name} re-sent with different content")
            if len(sends) == 1:
                raise sent_and_lost()                # committed, then the client timed out
        writer.batch = True

        out = gi.drain_once(spool, actor="t", writer=writer, now=10)
        self.assertEqual({"retry": 3, "stopped": 1, "deferred": 3}, out)
        self.assertEqual(1, len(sends))              # the tail was never sent
        self.assertEqual(3, len(sends[0]))
        attempts = dict(spool.conn.execute("SELECT id, attempts FROM deliveries"))
        self.assertEqual({"d0": 1, "d1": 1, "d2": 1, "d3": 0, "d4": 0, "d5": 0}, attempts)
        self.assertEqual(1, spool.get_state(gi.BATCH_SIZE_STATE))   # 3 -> shrunk to 1
        self.assertEqual(3, len(committed))

        out = gi.drain_once(spool, actor="t", writer=writer, now=1000)
        self.assertEqual({"written": 6}, out)
        self.assertEqual(7, len(sends))              # 1 batch + 6 single-delivery writes
        self.assertTrue(all(len(group) == 1 for group in sends[1:]))
        resent = [name for group in sends[1:] for name in group if name in sends[0]]
        self.assertEqual(sorted(sends[0]), sorted(resent))   # each late commit re-sent once
        self.assertEqual(6, len(committed))          # unique facts across the regrouping
        self.assertEqual({"written": 6}, spool.counts())
        self.assertEqual(2, spool.get_state(gi.BATCH_SIZE_STATE))   # doubling back on success
        self.assertEqual({}, spool.state_prefix(gi.STOP_HEAD_STATE))

    def test_error_status_with_a_truncated_body_is_still_classified(self):
        # Review (rex-8): the status classifies BEFORE the diagnostic body read. A
        # 503/408 whose body truncates or stalls still stops the pass; a 4xx with
        # the same broken body does not.
        class BrokenBody:
            def __init__(self, exc):
                self.exc = exc

            def read(self, *args):
                raise self.exc

            def close(self):
                pass

        cases = [(503, http.client.IncompleteRead(b"", 40), "server_error"),
                 (503, TimeoutError("body stalled"), "server_error"),
                 (408, http.client.IncompleteRead(b"", 40), "timeout"),
                 (429, http.client.IncompleteRead(b"", 40), None),
                 (400, TimeoutError("body stalled"), None)]
        for code, body_error, kind in cases:
            with self.subTest(code=code, body=type(body_error).__name__):
                def urlopen(req, code=code, body_error=body_error):
                    if req.full_url.endswith("/episode"):
                        raise urllib.error.HTTPError("u", code, "x", {}, BrokenBody(body_error))
                    return FakeResponse()
                spool, out, episodes = self.drive_real_post(urlopen)
                attempts = dict(spool.conn.execute("SELECT id, attempts FROM deliveries"))
                if kind is None:
                    self.assertEqual(3, len(episodes))
                    self.assertEqual({}, spool.state_prefix(gi.STOPPED_STATE))
                else:
                    self.assertEqual(1, len(episodes))          # one send, then stop
                    self.assertEqual({kind: 1.0}, spool.state_prefix(gi.STOPPED_STATE))
                    self.assertEqual({"d0": 1, "d1": 0, "d2": 0}, attempts)  # tail untouched

    def drive_real_urllib(self, connect=None, getresponse=None, send_failure=None):
        """Like drive_real_post, but through REAL urllib.request.urlopen: only
        http.client.HTTPConnection's socket edges are replaced, so urllib's own
        request-phase wrapping (URLError) is what the drain sees."""
        from unittest import mock
        import planes

        class Sock:
            def __init__(self, conn):
                self.conn = conn

            def sendall(self, data):
                if send_failure is not None and getattr(self.conn, "_aegis_url", "").endswith("/episode"):
                    raise send_failure            # AFTER the connection was established

            def close(self):
                pass
        paths = []
        real_request = http.client.HTTPConnection.request

        def request(conn, method, url, *args, **kwargs):
            conn._aegis_url = url
            paths.append(url.rsplit("/", 1)[-1])
            return real_request(conn, method, url, *args, **kwargs)

        def default_connect(conn):
            conn.sock = Sock(conn)

        class Ok(FakeResponse):
            status, code, reason, will_close = 200, 200, "OK", True
            headers = msg = {}

            def info(self):
                return {}

            def getheaders(self):
                return []

        def default_getresponse(conn):
            if getattr(conn, "_aegis_url", "").endswith("/episode"):
                raise AssertionError("unexpected /episode response read")
            return Ok()                       # the graph create/label calls succeed

        def headers(server, auth):
            return {"Authorization": "Bearer test"}
        spool = self.spool(3)
        spool.set_state(getattr(gi, "BATCH_SIZE_STATE", "unused"), 1)
        with mock.patch.object(http.client.HTTPConnection, "connect", connect or default_connect), \
                mock.patch.object(http.client.HTTPConnection, "request", request), \
                mock.patch.object(http.client.HTTPConnection, "getresponse", getresponse or default_getresponse), \
                mock.patch.object(planes, "SERVER", "http://quipu.invalid"), \
                mock.patch.object(planes.quipu_auth, "write_destination", lambda server, path, body, auth: ("http://quipu.invalid", {"Authorization": "Bearer test"})):
            out = gi.drain_once(spool, actor="t", writer=gi.Writer(), now=10)
        return spool, out, [p for p in paths if p == "episode"]

    def test_connect_stage_timeout_is_determinate(self):
        # aegis-4fl.6: a TCP CONNECT timeout happens before anything is sent.
        def connect(conn):
            raise socket.timeout("timed out")
        spool, out, episodes = self.drive_real_urllib(connect=connect)
        self.assertEqual({"retry": 3}, out)             # every delivery tried, none deferred
        self.assertEqual({}, spool.state_prefix(gi.STOPPED_STATE))
        self.assertEqual({}, spool.state_prefix(gi.STOP_HEAD_STATE))

    def test_mid_send_failure_after_connect_stays_indeterminate(self):
        # dearing ruling on edmo-8: once connected, a timeout or reset while SENDING
        # is marked (the store may hold the request), through real urllib and a
        # real socket edge (Sock.sendall), with only connect/sendall replaced.
        for failure, kind in ((socket.timeout("send timed out"), "timeout"),
                              (ConnectionResetError("reset mid-send"), "connection"),
                              (BrokenPipeError("pipe"), "connection"),
                              (OSError(errno.EHOSTUNREACH, "no route"), "connection")):
            with self.subTest(failure=repr(failure)):
                spool, out, episodes = self.drive_real_urllib(send_failure=failure)
                self.assertEqual(1, len(episodes))
                self.assertEqual({kind: 1.0}, spool.state_prefix(gi.STOPPED_STATE))
                attempts = dict(spool.conn.execute("SELECT id, attempts FROM deliveries"))
                self.assertEqual({"d0": 1, "d1": 0, "d2": 0}, attempts)

    def test_response_read_timeout_after_send_still_stops(self):
        class Ok(FakeResponse):
            status, code, reason, will_close = 200, 200, "OK", True
            headers = msg = {}

            def read(self, *args):
                return b"{}"

            def close(self):
                pass

            def info(self):
                return {}

            def getheaders(self):
                return []

        def getresponse(conn):
            if conn._aegis_url.endswith("/episode"):
                raise socket.timeout("read timed out")  # the request was sent
            return Ok()
        spool, out, episodes = self.drive_real_urllib(getresponse=getresponse)
        self.assertEqual(1, len(episodes))
        self.assertEqual({"timeout": 1.0}, spool.state_prefix(gi.STOPPED_STATE))
        attempts = dict(spool.conn.execute("SELECT id, attempts FROM deliveries"))
        self.assertEqual({"d0": 1, "d1": 0, "d2": 0}, attempts)

    def test_transport_boundary_marks_only_sent_requests(self):
        import io
        cases = {
            "timeout": [socket.timeout("read"), TimeoutError("read"),
                        urllib.error.URLError(socket.timeout("unknown stage"))],
            "server_error": [urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(b"")),
                             urllib.error.HTTPError("u", 500, "x", {}, io.BytesIO(b""))],
            "connection": [ConnectionResetError("reset"), http.client.IncompleteRead(b"", 9),
                           urllib.error.URLError(ConnectionResetError("unknown stage"))],
        }
        cases["timeout"].append(urllib.error.HTTPError("u", 408, "x", {}, io.BytesIO(b"")))
        for kind, excs in cases.items():
            for exc in excs:
                with self.subTest(exc=repr(exc)):
                    def urlopen(req, exc=exc):
                        if req.full_url.endswith("/episode"):
                            raise exc
                        return FakeResponse()
                    spool, out, episodes = self.drive_real_post(urlopen)
                    self.assertEqual(1, len(episodes))
                    self.assertEqual({kind: 1.0}, spool.state_prefix(gi.STOPPED_STATE))
        # Review: a refused, unresolvable or unreachable connection sent nothing.
        # That is DETERMINATE: no stop, every delivery is tried and retried.
        import errno
        # (Counts below are urlopen ATTEMPTS, not proof of transmission; the
        # point is that a pre-send failure never stops the pass or starts a streak.)
        for reason in (ConnectionRefusedError("refused"), socket.gaierror("no such host"),
                       OSError(errno.ENETUNREACH, "unreachable"), "refused",
                       OSError(errno.EHOSTUNREACH, "no route"),
                       http.client.InvalidURL("bad endpoint"),
                       http.client.CannotSendRequest("idle")):
            with self.subTest(reason=repr(reason)):
                def urlopen(req, reason=reason):
                    if req.full_url.endswith("/episode"):
                        if isinstance(reason, http.client.HTTPException):
                            raise reason                    # raised before transmission
                        raise urllib.error.URLError(reason)
                    return FakeResponse()
                spool, out, episodes = self.drive_real_post(urlopen)
                self.assertEqual(3, len(episodes))
                self.assertEqual({"retry": 3}, out)
                self.assertEqual({}, spool.state_prefix(gi.STOPPED_STATE))
                self.assertEqual({}, spool.state_prefix(gi.STOP_HEAD_STATE))
        for code in (401, 403, 404, 429):
            with self.subTest(code=code):
                def urlopen(req, code=code):
                    if req.full_url.endswith("/episode"):
                        raise urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b""))
                    return FakeResponse()
                spool, out, episodes = self.drive_real_post(urlopen)
                self.assertEqual(3, len(episodes))        # no stop: every delivery tried
                self.assertEqual({}, spool.state_prefix(gi.STOPPED_STATE))
        # A local failure before the request leaves is never marked.
        spool, out, episodes = self.drive_real_post(lambda req: FakeResponse(),
                                                    presend=PermissionError("credential"))
        self.assertEqual({}, spool.state_prefix(gi.STOPPED_STATE))
        self.assertIsNone(gi.stop_reason(RuntimeError("x")))

    def test_stopped_counter_is_exported(self):
        import github_ingress_spool_metrics as metrics
        self.assertEqual(gi.STOPPED_STATE, metrics.STOPPED_STATE)
        spool, store = self.spool(2), self.Store(["lost"])
        gi.drain_once(spool, actor="t", writer=store, now=10)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "spool.prom"
            gi.publish_spool_metrics(spool, path, now=11)
            text = path.read_text()
        self.assertIn("# TYPE camayoc_github_ingress_drain_batches_stopped_total counter", text)
        self.assertIn('camayoc_github_ingress_drain_batches_stopped_total{reason="timeout"} 1\n', text)


class SignatureTests(unittest.TestCase):
    def test_github_documented_vector(self):
        # docs.github.com "Validating webhook deliveries", test values.
        self.assertTrue(gi.verify_signature(
            b"It's a Secret to Everybody",
            "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17", b"Hello, World!"))

    def test_refusals(self):
        sig = "sha256=" + hmac.new(SECRET, b"x", hashlib.sha256).hexdigest()
        self.assertTrue(gi.verify_signature(SECRET, sig, b"x"))
        self.assertFalse(gi.verify_signature(SECRET, sig, b"y"))
        self.assertFalse(gi.verify_signature(b"", sig, b"x"))  # no secret: fail closed
        self.assertFalse(gi.verify_signature(SECRET, None, b"x"))
        self.assertFalse(gi.verify_signature(SECRET, sig.replace("sha256=", "sha1="), b"x"))
        self.assertFalse(gi.verify_signature(SECRET, "sha256=\u00e9\u00e9", b"x"))  # non-ASCII: refused, no TypeError


def not_stored() -> sqlite3.OperationalError:
    """What Spool.add raises when the insert provably never committed."""
    exc = sqlite3.OperationalError("database is locked")
    exc.not_stored = True
    return exc


class GroupCommitTests(unittest.TestCase):
    """Deliveries that wait for the spool lock share one commit; each keeps its own outcome."""

    class Conn:
        """The real connection; `hook(sql, args)` runs before each statement."""

        def __init__(self, conn, hook):
            self.conn, self.hook, self.commits = conn, hook, 0

        def execute(self, sql, *args):
            self.hook(sql, *args)
            result = self.conn.execute(sql, *args)
            self.commits += sql == "COMMIT"
            return result

        def __getattr__(self, name):
            return getattr(self.conn, name)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "spool.db")
        self.spool = gi.Spool(self.path)
        self.addCleanup(lambda: self.spool.conn.close())

    def together(self, ids, hook=lambda sql, *args: None, **kwargs):
        """Store all ids while the lock is held, so that they form one group."""
        self.spool.conn = self.Conn(self.spool.conn, hook)
        results = {}

        def store(index, delivery_id):
            try:
                results[index] = self.spool.add(delivery_id, "push", {"ref": "refs/heads/a"}, **kwargs)
            except BaseException as exc:  # noqa: BLE001 - the outcome is the subject here
                results[index] = exc

        threads = []
        with self.spool.lock:
            for index, delivery_id in enumerate(ids):
                threads.append(threading.Thread(target=store, args=(index, delivery_id)))
                threads[-1].start()
                while len(self.spool.waiting) <= index:
                    pass
        for thread in threads:
            thread.join(10)
            self.assertFalse(thread.is_alive())
        return [results[index] for index in range(len(ids))]

    def stored(self):
        """What another process sees: committed rows only."""
        other = sqlite3.connect(self.path)
        try:
            return [row[0] for row in other.execute("SELECT id FROM deliveries ORDER BY rowid")]
        finally:
            other.close()

    def test_waiting_deliveries_share_one_commit_in_order(self):
        ids = [f"id-{n:02}" for n in range(20)]
        self.assertEqual(["accepted"] * 20, self.together(ids))
        self.assertEqual(1, self.spool.conn.commits)
        self.assertEqual(ids, self.stored())

    def test_nobody_is_answered_before_the_commit(self):
        seen = []

        def hook(sql, *args):
            if sql == "COMMIT":
                seen.append((self.stored(), threading.active_count()))

        before = threading.active_count()
        self.together(["a", "b", "c"], hook)
        self.assertEqual([([], before + 3)], seen)  # nothing visible, all three still wait

    def test_same_id_twice_in_a_group_is_stored_once(self):
        self.assertEqual(["accepted", "duplicate", "accepted"], self.together(["a", "a", "b"]))
        self.assertEqual(["a", "b"], self.stored())

    def test_known_ids_alone_need_no_commit(self):
        self.spool.add("a", "push", {})
        self.assertEqual(["duplicate", "duplicate"], self.together(["a", "a"]))
        self.assertEqual(0, self.spool.conn.commits)
        self.assertEqual("accepted", self.spool.add("b", "push", {}))

    def test_one_bad_row_fails_alone_and_leaves_no_part_behind(self):
        def hook(sql, *args):
            if sql.startswith("INSERT INTO recruitment_events") and args[0][0] == "bad":
                raise sqlite3.IntegrityError("bad row")

        first, bad, last = self.together(["a", "bad", "b"], hook, verified_webhook=True)
        self.assertEqual(["accepted", "accepted"], [first, last])
        self.assertIsInstance(bad, sqlite3.IntegrityError)
        self.assertTrue(bad.not_stored)
        self.assertEqual(["a", "b"], self.stored())  # the delivery row of "bad" is gone too

    def test_failed_begin_proves_all_absent(self):
        def hook(sql, *args):
            if sql.startswith("BEGIN"):
                raise sqlite3.OperationalError("database is locked")

        results = self.together(["a", "b"], hook)
        self.assertEqual([True, True], [getattr(r, "not_stored", None) for r in results])
        self.assertEqual([], self.stored())

    def test_failed_commit_leaves_all_open(self):
        def hook(sql, *args):
            if sql == "COMMIT":
                raise sqlite3.OperationalError("disk I/O error")

        results = self.together(["a", "a", "b"], hook)
        for result in results:
            self.assertIsInstance(result, sqlite3.OperationalError)
            self.assertFalse(hasattr(result, "not_stored"))

    def test_transaction_lost_at_a_row_fails_the_whole_group(self):
        def hook(sql, *args):
            if sql.startswith("INSERT OR IGNORE") and args[0][0] == "b":
                self.spool.conn.conn.execute("ROLLBACK")  # as SQLite does on a full disk
                raise sqlite3.OperationalError("database or disk is full")

        results = self.together(["a", "b", "c"], hook)
        self.assertEqual([True] * 3, [getattr(r, "not_stored", None) for r in results])
        self.assertEqual([], self.stored())

    def test_the_spool_works_after_each_failure(self):
        for statement in ("BEGIN IMMEDIATE", "SAVEPOINT delivery", "COMMIT"):
            with self.subTest(statement):
                conn = self.spool.conn

                def hook(sql, *args, statement=statement):
                    if sql == statement:
                        raise sqlite3.OperationalError("once")

                results = self.together([f"{statement}-1", f"{statement}-2"], hook)
                self.assertTrue(all(isinstance(r, sqlite3.OperationalError) for r in results))
                self.spool.conn = conn
                self.assertFalse(self.spool.waiting)
                self.assertEqual("accepted", self.spool.add(f"{statement}-1", "push", {}))


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.start()

    def start(self, **kw):
        self.spool = gi.Spool(":memory:")
        self.wake = threading.Event()
        self.metrics = gi.Metrics()
        handler = gi.make_handler(self.spool, SECRET, {"intigraph/camayoc"}, "/hooks/github", self.wake,
                                  metrics=self.metrics, **kw)
        self.server = gi.LimitedServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def restart(self, **kw):
        self.tearDown()
        self.start(**kw)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def post(self, rec: dict, *, body: bytes | None = None, secret: bytes | None = SECRET,
             path: str = "/hooks/github", length: str | None = None, method: str = "POST",
             extra: dict | None = None, drop: tuple = ()) -> tuple[int, dict]:
        body = body_bytes(rec) if body is None else body
        headers = dict(rec["headers"])
        if secret is not None:
            headers["X-Hub-Signature-256"] = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
        if length is not None:
            headers["Content-Length"] = length
        headers.update(extra or {})
        for name in drop:
            headers.pop(name, None)
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        self.last_raw = raw
        out = (resp.status, json.loads(raw or b"{}"))
        conn.close()
        return out

    def test_recruitment_inbox_is_opt_in_and_only_after_signature_verification(self):
        rec = delivery("check_run.completed")
        self.assertEqual(202, self.post(rec)[0])
        self.assertEqual(0, self.spool.conn.execute("SELECT COUNT(*) FROM recruitment_events").fetchone()[0])
        self.restart(recruitment_inbox=True)
        self.assertEqual(401, self.post(rec, secret=b"wrong")[0])
        self.assertEqual(0, self.spool.conn.execute("SELECT COUNT(*) FROM recruitment_events").fetchone()[0])
        self.assertEqual(202, self.post(rec)[0])
        self.assertEqual(1, self.spool.conn.execute("SELECT COUNT(*) FROM recruitment_events").fetchone()[0])

    def test_accept_then_signed_replay_is_refused(self):
        rec = delivery("pull_request.closed")
        self.assertEqual((202, "accepted"), (lambda r: (r[0], r[1]["outcome"]))(self.post(rec)))
        self.assertEqual(409, self.post(rec)[0])  # same delivery id, valid signature: a replay
        self.assertEqual(b"", self.last_raw)
        self.assertTrue(self.wake.is_set())
        self.assertEqual({"pending": 1}, self.spool.counts())
        self.assertEqual(1, self.metrics.counts["replay"])

    def test_full_spool_answers_503(self):
        old = gi.MAX_PENDING
        gi.MAX_PENDING = 1
        try:
            rec = delivery("pull_request.closed")
            self.assertEqual(202, self.post(rec)[0])
            other = copy.deepcopy(delivery("push"))
            self.assertEqual(503, self.post(other)[0])
        finally:
            gi.MAX_PENDING = old

    def test_a_raised_pending_cap_keeps_deliveries_past_the_default(self):
        """A deployment may raise the cap with serve --max-pending: past the
        built-in default the delivery is spooled (lag), and at the raised cap
        the receiver still answers 503 instead of filling the disk."""
        old = gi.MAX_PENDING
        gi.MAX_PENDING = 1
        try:
            self.restart(max_pending=2)
            self.assertEqual(202, self.post(delivery("pull_request.closed"))[0])
            self.assertEqual(202, self.post(copy.deepcopy(delivery("push")))[0])  # past the default 1
            self.assertEqual({"pending": 2}, self.spool.counts())
            self.assertEqual(503, self.post(delivery("check_run.completed"))[0])  # at the raised cap
        finally:
            gi.MAX_PENDING = old

    def test_the_pending_cap_is_bounded(self):
        self.assertEqual(150000, gi.MAX_PENDING_CEILING)
        gi.make_handler(self.spool, SECRET, set(), "/h", self.wake, max_pending=gi.MAX_PENDING_CEILING)
        for bad in (0, -1, gi.MAX_PENDING_CEILING + 1):
            with self.assertRaises(ValueError):
                gi.make_handler(self.spool, SECRET, set(), "/h", self.wake, max_pending=bad)
        out = subprocess.run([sys.executable, str(ROOT / "scripts/github_ingress.py"), "serve",
                              "--no-drain", "--spool", ":memory:", "--secret-file", "/dev/null",
                              "--repo", "intigraph/camayoc", "--actor", "t",
                              "--max-pending", str(gi.MAX_PENDING_CEILING + 1)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(2, out.returncode)
        self.assertIn("--max-pending must be between", out.stderr)

    def test_full_spool_still_settles_actions_no_reader_needs(self):
        """aegis-okdh: at MAX_PENDING the receiver answered 503 to every
        delivery, and GitHub does not redeliver on its own. An Actions job's
        check_run.created and a workflow_run.in_progress carry no fact a reader
        needs, so they are acknowledged without storage, take no pending
        slot, and are never refused. Outcomes (completed) still need a slot."""
        def variant(name, action, n, **fields):
            rec = copy.deepcopy(delivery(name))
            rec["body"]["action"] = action
            rec["body"][name.split(".")[0]].update(fields)
            rec["headers"]["X-GitHub-Delivery"] = f"00000000-0000-0000-0000-0000000ac{n:03d}"
            return rec
        created = variant("check_run.completed", "created", 1, status="queued", conclusion=None)
        running = variant("workflow_run.completed", "in_progress", 2, status="in_progress", conclusion=None)
        other_app = variant("check_run.completed", "created", 3, status="queued", conclusion=None,
                            html_url="https://github.com/intigraph/camayoc/runs/1")
        old = gi.MAX_PENDING
        gi.MAX_PENDING = 1
        try:
            self.assertEqual(202, self.post(delivery("pull_request.closed"))[0])  # fills the spool
            self.wake.clear()
            for rec in (created, running):
                status, out = self.post(rec)
                self.assertEqual((202, "ignored"), (status, out["outcome"]), rec["headers"])
                self.assertIn("already record", out["reason"])
            self.assertFalse(self.wake.is_set())  # nothing for the drain
            self.assertEqual({"pending": 1}, self.spool.counts())
            self.assertEqual({("check_run", "created"): 1, ("workflow_run", "in_progress"): 1},
                             self.metrics.ignored)
            self.assertEqual(409, self.post(created)[0])  # still replay-protected
            self.assertEqual(503, self.post(delivery("check_run.completed"))[0])
            self.assertEqual(503, self.post(other_app)[0])  # not covered: needs a slot
            self.assertEqual(2, self.metrics.counts["ignored"])
        finally:
            gi.MAX_PENDING = old
        writer = Collect()
        self.assertEqual({"written": 1}, gi.drain_once(self.spool, actor="t", writer=writer))
        self.assertEqual(1, len(writer.bodies))
        # Below the cap the completed outcome is spooled and written as before.
        self.assertEqual(202, self.post(delivery("check_run.completed"))[0])
        self.assertEqual({"written": 1}, gi.drain_once(self.spool, actor="t", writer=writer))
        self.assertEqual("completed", activity(writer.bodies[-1])["githubStatus"])

    def test_mapping_ignored_never_stored_and_unknown_action_quarantined(self):
        self.restart(recruitment_inbox=True)
        rec = copy.deepcopy(delivery("pull_request.closed"))
        rec["body"]["action"] = "enqueued"
        with tempfile.TemporaryDirectory() as tmp:
            self.metrics.path = Path(tmp) / "metrics.prom"
            self.assertEqual("ignored", self.post(rec)[1]["outcome"])
            self.assertIn('camayoc_github_ingress_events_total{event="pull_request",'
                          'action="enqueued",outcome="ignored_at_receive"} 1', self.metrics.path.read_text())
            self.metrics.path = None
        self.assertEqual({}, self.spool.counts())
        self.assertEqual(0, self.spool.recruitment_pending())
        self.assertFalse(self.wake.is_set())
        rec["body"]["action"] = "new_action"
        self.assertEqual(202, self.post(rec)[0])
        self.assertEqual({"quarantined": 1}, gi.drain_once(self.spool, actor="t", writer=Collect()))

    def test_unknown_event_stays_pending_until_mapped_without_blocking_batch(self):
        writer = Collect()
        self.assertEqual(202, self.post(delivery("star.created"))[0])
        self.assertEqual({"pending": 1}, self.spool.counts())
        self.assertEqual({}, gi.drain_once(self.spool, actor="t", writer=writer))
        self.assertEqual(202, self.post(delivery("check_run.completed"))[0])
        self.assertEqual({"written": 1}, gi.drain_once(self.spool, actor="t", writer=writer, batch_limit=1))
        self.assertEqual({"pending": 1, "written": 1}, self.spool.counts())

        mapping, sha = gi.load_mapping()
        mapping["events"]["star"] = {"actions": {}, "ignored": ["created"]}
        self.assertEqual({"ignored": 1}, gi.drain_once(self.spool, actor="t", writer=writer,
                                                       mapping=(mapping, sha)))
        self.assertEqual(0, self.spool.pending())

    def test_refusals_spool_nothing(self):
        rec = delivery("pull_request.closed")
        self.assertEqual(401, self.post(rec, secret=b"wrong")[0])
        self.assertEqual(404, self.post(rec, path="/other")[0])
        self.assertEqual(413, self.post(rec, length=str(gi.MAX_BODY + 1))[0])
        foreign = copy.deepcopy(rec)
        foreign["body"]["repository"]["full_name"] = "someone/else"
        self.assertEqual((202, "ignored"), (lambda r: (r[0], r[1]["outcome"]))(self.post(foreign)))
        self.assertEqual((200, "pong"), (lambda r: (r[0], r[1]["outcome"]))(self.post(delivery("ping"))))
        self.assertEqual({}, self.spool.counts())

    # ---- aegis-xxoa.5 internet-facing hardening: every negative arm spools nothing

    def test_negative_arms_are_bare_and_spool_nothing(self):
        rec = delivery("pull_request.closed")
        arms = {
            "unsigned": (401, dict(secret=None)),
            "wrong signature": (401, dict(secret=b"wrong")),
            "sha1 only": (401, dict(secret=None, extra={"X-Hub-Signature": "sha1=00"})),
            "wrong path": (404, dict(path="/hooks/github/x")),
            "query string": (404, dict(path="/hooks/github?a=1")),
            "GET on the path": (405, dict(method="GET", body=b"")),
            "PUT on the path": (405, dict(method="PUT")),
            "GET elsewhere": (404, dict(method="GET", path="/healthz", body=b"")),
            "oversize declared": (413, dict(length=str(gi.MAX_BODY + 1))),
            "malformed delivery id": (400, dict(extra={"X-GitHub-Delivery": "../../etc"})),
            "not json content type": (415, dict(extra={"Content-Type": "application/x-www-form-urlencoded"})),
        }
        for name, (code, kw) in arms.items():
            with self.subTest(name):
                status, _ = self.post(rec, **kw)
                self.assertEqual(code, status)
                self.assertEqual(b"", self.last_raw, "refusals carry no detail")
        self.assertEqual({}, self.spool.counts())
        self.assertNotIn("accepted", self.metrics.counts)

    def test_chunked_body_without_length_is_refused(self):
        import socket
        sock = socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5)
        sock.sendall(b"POST /hooks/github HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n")
        reply = sock.recv(200)
        sock.close()
        self.assertTrue(b" 411 " in reply.split(b"\r\n")[0], reply)
        self.assertEqual({}, self.spool.counts())

    def test_signed_but_not_json_is_refused(self):
        rec = delivery("pull_request.closed")
        self.assertEqual(400, self.post(rec, body=b"not json")[0])
        self.assertEqual({}, self.spool.counts())

    def test_configured_body_cap(self):
        self.restart(max_body=1024)
        rec = delivery("pull_request.closed")
        self.assertGreater(len(body_bytes(rec)), 1024)
        self.assertEqual(413, self.post(rec)[0])
        self.assertEqual({}, self.spool.counts())

    def test_header_count_cap(self):
        rec = delivery("pull_request.closed")
        many = {f"X-Pad-{i}": "x" for i in range(gi.MAX_HEADERS)}
        self.assertEqual(431, self.post(rec, extra=many)[0])
        self.assertEqual({}, self.spool.counts())

    def test_rejections_are_rate_limited_before_the_body_is_read(self):
        clock = [0.0]
        self.restart(limiter=gi.RejectLimiter(burst=3, rate=1.0, clock=lambda: clock[0]))
        rec = delivery("pull_request.closed")
        self.assertEqual([401, 401, 401, 429, 429], [self.post(rec, secret=b"bad")[0] for _ in range(5)])
        self.assertEqual(429, self.post(rec)[0], "while spent, even a valid delivery waits (the poller backstops)")
        clock[0] += 2.0  # two tokens back
        self.assertEqual(202, self.post(rec)[0])
        self.assertEqual({"pending": 1}, self.spool.counts())
        self.assertEqual(3, self.metrics.counts["rate_limited"])

    def test_metrics_textfile(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "github_ingress.prom"
            self.restart()
            clock = [1600000000.0]
            self.metrics = gi.Metrics(path, clock=lambda: clock[0])
            self.metrics.record("started")
            self.assertIn("camayoc_github_ingress_last_accepted_timestamp_seconds 1600000000", path.read_text())
            clock[0] = 1700000000.0
            self.tearDown()
            handler = gi.make_handler(self.spool, SECRET, {"intigraph/camayoc"}, "/hooks/github", self.wake,
                                      metrics=self.metrics)
            self.server = gi.LimitedServer(("127.0.0.1", 0), handler)
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
            rec = delivery("pull_request.closed")
            self.post(rec, secret=b"bad")
            self.post(rec)
            text = path.read_text()
            self.assertIn('camayoc_github_ingress_requests_total{verdict="signature"} 1', text)
            self.assertIn('camayoc_github_ingress_requests_total{verdict="accepted"} 1', text)
            self.assertIn("camayoc_github_ingress_last_accepted_timestamp_seconds 1700000000", text)

    def test_metrics_rewrite_a_precreated_file_in_a_readonly_directory(self):
        import os
        if os.geteuid() == 0:
            self.skipTest("root ignores directory permissions")
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "textfile"
            d.mkdir()
            path = d / "github_ingress.prom"
            path.write_text("old\n")
            d.chmod(0o555)  # like node_exporter's root-owned 0755 directory
            try:
                m = gi.Metrics(path, clock=lambda: 1700000000.0)
                m.record("accepted")
                text = path.read_text()
            finally:
                d.chmod(0o755)
            self.assertIn('camayoc_github_ingress_requests_total{verdict="accepted"} 1', text)
            self.assertNotIn("old", text)
            self.assertEqual(["github_ingress.prom"], sorted(p.name for p in d.iterdir()))

    # ---- aegis-xxoa.5 point 3: GitHub source ranges behind Tailscale Funnel

    def _allowlist(self, tmp, hooks=("192.30.252.0/22", "2a0a:a440::/29"), age=0.0, name="meta-hooks.json"):
        import time as _t
        path = Path(tmp) / name
        path.write_text(json.dumps({"fetched_at": _t.time() - age, "hooks": list(hooks)}))
        return gi.SourceAllowlist(path, max_age=3600)

    def test_source_allowlist_arms(self):
        funnel = {"Tailscale-Funnel-Request": "?1"}
        with tempfile.TemporaryDirectory() as tmp:
            self.restart(sources=self._allowlist(tmp))
            # GitHub address forwarded by Funnel: allowed through to the normal checks
            self.assertEqual(202, self.post(delivery("pull_request.closed"),
                                            extra={**funnel, "X-Forwarded-For": "192.30.252.10"})[0])
            self.assertEqual(202, self.post(delivery("push"),
                                            extra={**funnel, "X-Forwarded-For": "2a0a:a440::1"})[0])
            # non-GitHub source, validly signed: refused before the body is read
            self.assertEqual(403, self.post(delivery("release.published"),
                                            extra={**funnel, "X-Forwarded-For": "203.0.113.77"})[0])
            self.assertEqual(b"", self.last_raw)
            # no Funnel marker: no provable origin, even with a GitHub address
            self.assertEqual(403, self.post(delivery("release.published"),
                                            extra={"X-Forwarded-For": "192.30.252.10"})[0])
            # chained or garbage forwarded value: refused
            for xff in ("203.0.113.77, 192.30.252.10", "not-an-ip", ""):
                self.assertEqual(403, self.post(delivery("release.published"),
                                                extra={**funnel, "X-Forwarded-For": xff})[0], xff)
            self.assertEqual(403, self.post(delivery("release.published"), extra=funnel)[0])
            # a marker with any other value is not Funnel's
            self.assertEqual(403, self.post(delivery("release.published"),
                                            extra={"Tailscale-Funnel-Request": "1",
                                                   "X-Forwarded-For": "192.30.252.10"})[0])
            self.assertEqual({"pending": 2}, self.spool.counts())
            self.assertEqual(7, self.metrics.counts["source"])

    def test_source_allowlist_fails_closed(self):
        ok = {"Tailscale-Funnel-Request": "?1", "X-Forwarded-For": "192.30.252.10"}
        with tempfile.TemporaryDirectory() as tmp:
            for name, src in (("stale", self._allowlist(tmp, age=7200, name="stale.json")),
                              ("empty", self._allowlist(tmp, hooks=(), name="empty.json")),
                              ("missing", gi.SourceAllowlist(Path(tmp) / "absent.json")),
                              ("future", self._allowlist(tmp, age=-3600, name="future.json"))):
                self.restart(sources=src)
                self.assertEqual(403, self.post(delivery("pull_request.closed"), extra=ok)[0], name)
                self.assertEqual(1, self.metrics.counts["source_unknown"], name)
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json")
            self.restart(sources=gi.SourceAllowlist(bad))
            self.assertEqual(403, self.post(delivery("pull_request.closed"), extra=ok)[0])
            self.assertEqual({}, self.spool.counts())

    def test_source_allowlist_rereads_a_refreshed_file(self):
        import os as _os
        ok = {"Tailscale-Funnel-Request": "?1", "X-Forwarded-For": "198.51.100.5"}
        with tempfile.TemporaryDirectory() as tmp:
            src = self._allowlist(tmp)
            self.restart(sources=src)
            self.assertEqual(403, self.post(delivery("pull_request.closed"), extra=ok)[0])
            self._allowlist(tmp, hooks=("198.51.100.0/24",))
            _os.utime(src.path, (1, 2_000_000_000))  # a new mtime, as a timer refresh gives
            self.assertEqual(202, self.post(delivery("pull_request.closed"), extra=ok)[0])

    def test_direct_non_loopback_peer_is_judged_by_its_own_address(self):
        src = gi.SourceAllowlist(Path("/nonexistent"))
        self.assertEqual("203.0.113.9", src.client("203.0.113.9", {"X-Forwarded-For": "192.30.252.1"}))

    def test_meta_refresh_writes_only_a_valid_nonempty_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "meta-hooks.json"
            body = json.dumps({"hooks": ["192.30.252.0/22", "2a0a:a440::/29"], "web": ["1.2.3.0/24"]}).encode()
            self.assertEqual(0, gi.refresh_meta(out, fetch=lambda: body, clock=lambda: 1700000000.0))
            self.assertEqual({"fetched_at": 1700000000.0, "hooks": ["192.30.252.0/22", "2a0a:a440::/29"]},
                             json.loads(out.read_text()))
            before = out.read_bytes()
            for bad in (b'{"hooks": []}', b'{"hooks": ["192.30.252.1/22"]}', b'{"web": []}', b"<html>"):
                self.assertEqual(2, gi.refresh_meta(out, fetch=lambda b=bad: b), bad)
                self.assertEqual(before, out.read_bytes(), bad)

            def boom():
                raise OSError("network down")
            self.assertEqual(2, gi.refresh_meta(out, fetch=boom))
            self.assertEqual(before, out.read_bytes())

    def test_metrics_rewrites_in_place_when_directory_is_a_read_only_mount(self):
        """ProtectSystem=strict binds only the .prom file writable: creating the
        temp file fails with EROFS, not EACCES, and must take the same fallback."""
        import errno as _errno
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "github_ingress.prom"
            path.write_text("old\n")
            real = Path.write_bytes

            def ro_mount(self_path, data):
                if self_path.name.endswith(".tmp"):
                    raise OSError(_errno.EROFS, "Read-only file system")
                return real(self_path, data)

            with mock.patch.object(Path, "write_bytes", ro_mount), \
                    mock.patch("sys.stderr") as err:
                gi.Metrics(path, clock=lambda: 1700000000.0).record("accepted")
            self.assertIn('camayoc_github_ingress_requests_total{verdict="accepted"} 1', path.read_text())
            self.assertNotIn("old", path.read_text())
            self.assertEqual(["github_ingress.prom"], sorted(p.name for p in Path(tmp).iterdir()))
            err.write.assert_not_called()

    def test_metrics_other_write_errors_are_reported_not_hidden(self):
        import errno as _errno
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "github_ingress.prom"
            path.write_text("old\n")
            with mock.patch.object(Path, "write_bytes", side_effect=OSError(_errno.ENOSPC, "full")), \
                    mock.patch("sys.stderr") as err:
                gi.Metrics(path).record("accepted")  # never raises into the receiver
            self.assertEqual("old\n", path.read_text())
            err.write.assert_called_once_with("github-ingress metrics write failed: OSError\n")

    def full_receiver(self):
        """A receiver whose only slot is held by a client that never finishes its headers."""
        self.tearDown()
        self.spool, self.wake, self.metrics = gi.Spool(":memory:"), threading.Event(), gi.Metrics()
        handler = gi.make_handler(self.spool, SECRET, {"intigraph/camayoc"}, "/hooks/github", self.wake,
                                  metrics=self.metrics)
        self.server = gi.LimitedServer(("127.0.0.1", 0), handler, max_concurrent=1, metrics=self.metrics)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        slow = self.connect()
        slow.sendall(b"POST /hooks/github HTTP/1.1\r\nHost: x\r\n")
        self.addCleanup(slow.close)
        self.until(lambda: self.server.slots._value == 0)
        return slow

    def connect(self):
        import socket
        client = socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5)
        self.addCleanup(client.close)
        return client

    def until(self, reached):
        import time as _t
        end = _t.monotonic() + 5
        while not reached():
            self.assertLess(_t.monotonic(), end, "not reached in 5 s")
            _t.sleep(0.01)

    def test_full_receiver_answers_503_counts_and_logs_the_delivery(self):
        from unittest import mock
        slow = self.full_receiver()
        rec = delivery("pull_request.closed")
        with mock.patch("sys.stderr") as err:
            self.assertEqual(503, self.post(rec)[0])
            self.until(lambda: err.write.called)
        self.assertEqual({"busy": 1}, self.metrics.counts)
        line = err.write.call_args.args[0]
        self.assertRegex(line, r"^github-ingress verdict=busy status=503 event=pull_request delivery=[0-9A-Fa-f-]{36} ids=unverified\n$")
        self.assertEqual({}, self.spool.counts())
        slow.close()
        self.until(lambda: self.server.slots._value == 1)
        self.assertEqual(202, self.post(rec)[0])  # the refused delivery can come again
        self.assertEqual({"pending": 1}, self.spool.counts())

    def test_body_still_being_sent_does_not_lose_the_503(self):
        import socket
        import time as _t
        self.full_receiver()
        client = self.connect()
        client.sendall(b"POST /hooks/github HTTP/1.1\r\nContent-Length: 2097152\r\n\r\n")
        client.recv(1, socket.MSG_PEEK)  # the answer is here, the body is not sent yet
        for _ in range(8):
            client.sendall(b"x" * 262144)  # a closed connection would be reset here
            _t.sleep(0.02)
        self.assertTrue(client.recv(64).startswith(b"HTTP/1.0 503 "))

    def test_silent_clients_never_block_the_accept_loop(self):
        import time as _t
        self.full_receiver()
        first = self.connect()  # held by the one refusal thread for its headers
        self.until(lambda: self.server.refusals._value == 0)
        started = _t.monotonic()
        answers = [self.connect().recv(64) for _ in range(20)]
        self.assertLess(_t.monotonic() - started, gi.BUSY_SECONDS / 2)
        self.assertTrue(all(a.startswith(b"HTTP/1.0 503 ") for a in answers), answers)
        self.assertTrue(first.recv(64).startswith(b"HTTP/1.0 503 "))
        self.until(lambda: self.server.refusals._value == 1)
        self.assertEqual({"busy": 21}, self.metrics.counts)

    def test_busy_log_names_only_known_events_and_whole_ids(self):
        from unittest import mock
        guid = "71b7c51a-ffe5-11f1-8583-5c94eceec248"
        event, ident = b"X-GitHub-Event: pull_request", b"X-GitHub-Delivery: " + guid.encode()
        start = b"POST / HTTP/1.1\r\n"
        cases = {
            "both": (start + event + b"\r\n" + ident + b"\r\n\r\n", "pull_request", guid),
            "malformed": (start + b"X-GitHub-Event: Evil=1\r\nX-GitHub-Delivery: bad id\r\n\r\n", "-", "-"),
            "unknown event, short id": (start + b"X-GitHub-Event: nonsense\r\nX-GitHub-Delivery: 12345678\r\n\r\n",
                                        "-", "-"),
            "ids in the body": (start + b"\r\n" + event + b"\r\n" + ident + b"\r\n", "-", "-"),
            "event cut short": (start + ident + b"\r\n" + event, "-", guid),  # may be pull_request_review
            "id cut short": (start + event + b"\r\n" + ident[:-4], "pull_request", "-"),
            "nothing sent": (b"", "-", "-"),
        }
        with mock.patch.object(gi, "BUSY_SECONDS", 0.3):
            self.full_receiver()
            for name, (sent, want_event, want_id) in cases.items():
                with self.subTest(name), mock.patch("sys.stderr") as err:
                    client = self.connect()
                    client.sendall(sent)
                    self.assertTrue(client.recv(64).startswith(b"HTTP/1.0 503 "))
                    client.close()
                    self.until(lambda: self.server.refusals._value == 1 and err.write.called)
                    err.write.assert_called_once_with(
                        f"github-ingress verdict=busy status=503 event={want_event} "
                        f"delivery={want_id} ids=unverified\n")

    def test_failed_send_is_logged_without_a_status(self):
        from unittest import mock
        self.full_receiver()
        self.server.refusals.acquire()
        request = mock.Mock()
        request.recv.side_effect = [b"POST / HTTP/1.1\r\nX-GitHub-Event: push\r\n\r\n", b""]
        request.sendall.side_effect = BrokenPipeError
        with mock.patch("sys.stderr") as err:
            self.server._refuse(request)
        err.write.assert_called_once_with(
            "github-ingress verdict=busy status=- event=push delivery=- ids=unverified\n")
        self.assertEqual({"busy": 1}, self.metrics.counts)
        self.assertEqual(1, self.server.refusals._value)

    def test_stalled_disk_never_blocks_a_refusal(self):
        import time as _t
        from unittest import mock
        self.full_receiver()
        with tempfile.TemporaryDirectory() as tmp:
            self.metrics.path = Path(tmp) / "github_ingress.prom"
            stalled, resume, write = threading.Event(), threading.Event(), Path.write_bytes

            def stall(path, data):
                stalled.set()
                resume.wait(10)
                return write(path, data)

            with mock.patch.object(Path, "write_bytes", stall), mock.patch("sys.stderr"):
                writer = threading.Thread(target=self.metrics.record, args=("accepted",))
                writer.start()
                try:
                    self.assertTrue(stalled.wait(5))
                    # refused by its own thread: the slot comes back during the stall
                    client = self.connect()
                    client.sendall(b"POST / HTTP/1.1\r\n\r\n")
                    self.assertTrue(client.recv(64).startswith(b"HTTP/1.0 503 "))
                    client.close()
                    self.until(lambda: self.server.refusals._value == 1)
                    # refused by the accept loop itself
                    self.server.refusals.acquire()
                    started = _t.monotonic()
                    answers = [self.connect().recv(64) for _ in range(20)]
                    self.assertLess(_t.monotonic() - started, 1)
                    self.server.refusals.release()
                    self.assertTrue(all(a.startswith(b"HTTP/1.0 503 ") for a in answers), answers)
                    self.assertTrue(writer.is_alive())  # the disk was stalled all the time
                    self.assertEqual({"accepted": 1, "busy": 21}, self.metrics.counts)
                finally:
                    resume.set()
                    writer.join(5)
                self.assertNotIn("busy", self.metrics.path.read_text())  # counted after that snapshot
                self.metrics.record("accepted")
                self.assertIn('requests_total{verdict="busy"} 21', self.metrics.path.read_text())

    def test_a_later_textfile_never_holds_older_numbers(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            metrics, seen, write = gi.Metrics(Path(tmp) / "m.prom"), [], Path.write_bytes

            def slow(path, data):
                seen.append(int(re.search(rb'verdict="accepted"} (\d+)', data)[1]))
                threading.Event().wait(0.002)
                return write(path, data)

            with mock.patch.object(Path, "write_bytes", slow):
                threads = [threading.Thread(target=metrics.record, args=("accepted",)) for _ in range(40)]
                [t.start() for t in threads]
                [t.join(10) for t in threads]
            self.assertEqual(sorted(seen), seen)
            self.assertEqual((40, 40), (len(seen), seen[-1]))
            self.assertIn('verdict="accepted"} 40', metrics.path.read_text())

    def test_listen_queue_holds_a_burst(self):
        self.assertEqual(128, gi.LimitedServer.request_queue_size)

    def test_count_is_published_by_the_next_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "github_ingress.prom"
            metrics = gi.Metrics(path)
            metrics.count("busy")
            self.assertFalse(path.exists())
            metrics.record("accepted")
            self.assertIn('camayoc_github_ingress_requests_total{verdict="busy"} 1', path.read_text())

    def test_trickling_clients_cannot_hold_every_slot(self):
        """wu's reproduction: clients that send one header byte just inside the
        per-read timeout held every slot. A whole-request deadline frees them."""
        import socket
        import time as _t
        self.tearDown()
        self.spool, self.wake, self.metrics = gi.Spool(":memory:"), threading.Event(), gi.Metrics()
        handler = gi.make_handler(self.spool, SECRET, {"intigraph/camayoc"}, "/hooks/github", self.wake,
                                  metrics=self.metrics, deadline=1.0)
        self.server = gi.LimitedServer(("127.0.0.1", 0), handler, max_concurrent=2)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        port = self.server.server_address[1]
        stop = threading.Event()

        def trickle():
            s = socket.create_connection(("127.0.0.1", port))
            try:
                s.sendall(b"POST /hooks/github HTTP/1.1\r\n")
                while not stop.is_set():
                    s.sendall(b"X")  # one byte, well inside the 10 s per-read timeout
                    _t.sleep(0.2)
            except OSError:
                pass  # the deadline closed us
            finally:
                s.close()

        trick = [threading.Thread(target=trickle, daemon=True) for _ in range(2)]
        for th in trick:
            th.start()
        _t.sleep(1.6)  # past the deadline: both slots must be free again
        try:
            self.assertEqual(202, self.post(delivery("pull_request.closed"))[0])
        finally:
            stop.set()
        self.assertEqual({"pending": 1}, self.spool.counts())
        self.assertGreaterEqual(self.metrics.counts.get("deadline", 0), 2)

    def test_deadline_line_names_the_delivery_only_when_well_formed(self):
        import socket
        import time as _t
        from unittest import mock
        guid = "71b7c51a-ffe5-11f1-8583-5c94eceec248"
        start = b"POST /hooks/github HTTP/1.1\r\nHost: x\r\n"
        cases = {
            "body missing": (start + b"X-GitHub-Event: push\r\nX-GitHub-Delivery: " + guid.encode()
                             + b"\r\nContent-Length: 10\r\n\r\n", "push", guid),
            "malformed ids": (start + b"X-GitHub-Event: push=1 x\r\nX-GitHub-Delivery: a b\r\n"
                              b"Content-Length: 10\r\n\r\n", "-", "-"),
            "no ids": (start + b"Content-Length: 10\r\n\r\n", "-", "-"),
            "headers not finished": (start + b"X-GitHub-Delivery: " + guid.encode() + b"\r\n", "-", guid),
            "id cut short": (start + b"X-GitHub-Event: push\r\nX-GitHub-Delivery: " + guid[:20].encode(), "push", "-"),
            "event cut short": (start + b"X-GitHub-Delivery: " + guid.encode() + b"\r\nX-GitHub-Event: pus", "-", guid),
            "nothing sent": (b"", "-", "-"),
        }
        for name, (sent, event, delivery_id) in cases.items():
            with self.subTest(name), mock.patch("sys.stderr") as err:
                self.restart(deadline=0.3)
                with socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5) as client:
                    client.sendall(sent)
                    self.assertEqual(b"", client.recv(1))  # cut without an answer
                end = _t.monotonic() + 5
                while not err.write.called and _t.monotonic() < end:
                    _t.sleep(0.01)
                err.write.assert_called_once_with(
                    f"github-ingress verdict=deadline status=- event={event} delivery={delivery_id} ids=unverified\n")
                self.assertEqual({}, self.spool.counts())

    def test_slow_body_is_cut_at_the_deadline_and_spools_nothing(self):
        import socket
        import time as _t
        self.restart(deadline=0.5)
        rec = delivery("pull_request.closed")
        body = body_bytes(rec)
        sig = "sha256=" + hmac.new(SECRET, body, hashlib.sha256).hexdigest()
        head = (f"POST /hooks/github HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                f"X-GitHub-Event: pull_request\r\nX-GitHub-Delivery: {rec['headers']['X-GitHub-Delivery']}\r\n"
                f"X-Hub-Signature-256: {sig}\r\nContent-Length: {len(body)}\r\n\r\n").encode()
        s = socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5)
        s.sendall(head + body[:10])
        _t.sleep(1.0)
        try:
            s.sendall(body[10:])
            reply = s.recv(100)
        except OSError:
            reply = b""
        s.close()
        self.assertEqual(b"", reply, "a request past its deadline gets no answer")
        self.assertEqual({}, self.spool.counts())
        self.assertEqual(1, self.metrics.counts["deadline"])

    def test_spool_failure_logs_only_sqlite_name_as_diagnostic(self):
        rec = delivery("pull_request.closed")
        failure = sqlite3.OperationalError("private diagnostic")
        failure.not_stored = True
        failure.sqlite_errorname = "SQLITE_BUSY"
        with patch.object(gi.sys, "stderr", io.StringIO()) as err, patch.object(
                self.spool, "add", side_effect=failure):
            self.assertEqual(503, self.post(rec)[0])
        self.assertIn("insert failed: spool_error SQLITE_BUSY", err.getvalue())
        self.assertNotIn("private diagnostic", err.getvalue())
        self.assertNotIn(rec["headers"]["X-GitHub-Delivery"], err.getvalue())

    def test_a_failed_insert_is_counted_and_its_redelivery_is_accepted(self):
        rec = delivery("pull_request.closed")
        real = self.spool.add
        with patch.object(gi.sys, "stderr", io.StringIO()) as err, patch.object(
                self.spool, "add", side_effect=not_stored()):
            self.assertEqual(503, self.post(rec)[0])
        self.assertEqual({}, self.spool.counts())
        self.assertEqual({"spool_error": 1}, self.metrics.counts)
        self.assertIn("insert failed: spool_error OperationalError", err.getvalue())
        # GitHub's redelivery keeps the delivery ID and the body.
        self.assertEqual(real, self.spool.add)
        self.assertEqual(202, self.post(rec)[0])
        self.assertEqual({"pending": 1}, self.spool.counts())
        # The protection against a stored body under a new ID is unchanged.
        fresh = copy.deepcopy(rec)
        fresh["headers"]["X-GitHub-Delivery"] = "11111111-2222-3333-4444-555555555555"
        self.assertEqual(409, self.post(fresh)[0])
        self.assertEqual({"spool_error": 1, "accepted": 1, "replay_body": 1}, self.metrics.counts)

    def test_a_spool_verdict_is_counted_once_wherever_the_deadline_falls(self):
        """The deadline can pass at any point while a failed insert is handled."""
        for verdict, failure in (("spool_error", not_stored()),
                                 ("spool_uncertain", sqlite3.OperationalError("disk I/O error"))):
            for point in ("never", "before the count", "after the count", "before the write", "after the write"):
                with self.subTest(verdict=verdict, deadline=point):
                    limiter = gi.RejectLimiter(burst=5, rate=0)
                    self.restart(limiter=limiter)
                    handler, done, seen = self.server.RequestHandlerClass, threading.Event(), []
                    spool_error, send, finish = handler._spool_error, handler._send, handler.finish
                    record = self.metrics.record

                    def handle_failure(request, *args):
                        seen.append(request)
                        if point == "before the count":
                            request._expire()
                        spool_error(request, *args)

                    def count(name, *args):
                        record(name, *args)
                        if point == "after the count":
                            seen[0]._expire()

                    def answer(request, *args):
                        if point == "before the write":
                            request._expire()
                        send(request, *args)
                        if point == "after the write":
                            request._expire()

                    def finished(request):
                        finish(request)
                        done.set()

                    rec = delivery("pull_request.closed")
                    with patch.object(self.spool, "add", side_effect=failure), \
                            patch.object(handler, "_spool_error", handle_failure), \
                            patch.object(handler, "_send", answer), patch.object(handler, "finish", finished), \
                            patch.object(self.metrics, "record", count), \
                            patch.object(gi.sys, "stderr", io.StringIO()) as err:
                        try:
                            code = self.post(rec)[0]
                        except (http.client.HTTPException, OSError):
                            code = None
                        self.assertTrue(done.wait(5))
                    self.assertEqual({verdict: 1}, self.metrics.counts)  # once, and no deadline verdict
                    self.assertEqual(5.0, limiter.tokens)
                    status = "503" if point == "never" else "-"
                    lines = [line for line in err.getvalue().splitlines() if "verdict=" in line]
                    self.assertEqual(1, len(lines), lines)
                    self.assertIn(f"verdict={verdict} status={status} ", lines[0])
                    self.assertIn(f"insert failed: {verdict} OperationalError", err.getvalue())
                    if point != "after the write":  # there the client may still have read it
                        self.assertEqual(503 if point == "never" else None, code)

    def test_an_uncertain_commit_keeps_the_replay_protection(self):
        """The commit lands and then reports an error: stored, but the caller cannot know."""
        rec = delivery("pull_request.closed")
        conn = self.spool.conn

        class LateFailure:
            def __getattr__(self, name):
                return getattr(conn, name)

            def execute(self, sql, *args):
                if sql == "ROLLBACK":
                    return None  # nothing left to roll back
                result = conn.execute(sql, *args)
                if sql == "COMMIT":
                    raise sqlite3.OperationalError("disk I/O error")
                return result

        with patch.object(self.spool, "conn", LateFailure()), patch.object(gi.sys, "stderr", io.StringIO()):
            self.assertEqual(503, self.post(rec)[0])
        self.assertEqual({"spool_uncertain": 1}, self.metrics.counts)
        self.assertEqual({"pending": 1}, self.spool.counts())
        fresh = copy.deepcopy(rec)
        fresh["headers"]["X-GitHub-Delivery"] = "11111111-2222-3333-4444-555555555555"
        self.assertEqual([409, 409], [self.post(rec)[0], self.post(fresh)[0]])
        self.assertEqual({"spool_uncertain": 1, "replay": 1, "replay_body": 1}, self.metrics.counts)
        self.assertEqual({"pending": 1}, self.spool.counts())

    def test_a_concurrent_duplicate_neither_stores_nor_frees_the_body(self):
        """A second copy during a slow insert is refused and leaves the first claim alone."""
        for fails in (False, True):
            with self.subTest(first_insert_fails=fails):
                self.restart()
                rec, real = delivery("pull_request.closed"), self.spool.add
                entered, go, codes = threading.Event(), threading.Event(), []

                def slow(*args, **kwargs):
                    entered.set()
                    go.wait(4)
                    if fails:
                        raise not_stored()
                    return real(*args, **kwargs)

                with patch.object(self.spool, "add", side_effect=slow), patch.object(gi.sys, "stderr", io.StringIO()):
                    first = threading.Thread(target=lambda: codes.append(self.post(rec)[0]))
                    first.start()
                    self.assertTrue(entered.wait(4))
                    self.assertEqual([409, 409], [self.post(rec)[0], self.post(rec)[0]])
                    go.set()
                    first.join()
                self.assertEqual([503 if fails else 202], codes)
                self.assertEqual({} if fails else {"pending": 1}, self.spool.counts())
                self.assertEqual(202 if fails else 409, self.post(rec)[0])
                self.assertEqual({"pending": 1}, self.spool.counts())

    def test_only_the_owner_of_a_claim_can_release_it(self):
        clock = [0.0]
        seen = gi.SeenBodies(ttl=10, clock=lambda: clock[0])
        first = seen.reserve(b"a")
        clock[0] = 11.0  # the first claim expired; another request reserved the body
        second = seen.reserve(b"a")
        seen.release(b"a", first)
        self.assertFalse(seen.check_and_add(b"a"))
        seen.release(b"a", second)
        self.assertTrue(seen.check_and_add(b"a"))

    def test_failed_inserts_do_not_spend_the_rejection_budget(self):
        self.restart(limiter=gi.RejectLimiter(burst=2, rate=0))
        rec = delivery("pull_request.closed")
        with patch.object(gi.sys, "stderr", io.StringIO()), patch.object(
                self.spool, "add", side_effect=not_stored()):
            self.assertEqual([503] * 5, [self.post(rec)[0] for _ in range(5)])
        self.assertEqual(202, self.post(rec)[0])

    def test_a_real_lock_longer_than_the_deadline_is_counted_once(self):
        """The writer lock outlasts both the deadline and SQLite's bounded wait."""
        import time as _t
        with tempfile.TemporaryDirectory() as tmp:
            self.restart(deadline=2.0)
            path = str(Path(tmp) / "spool.db")
            shared = gi.Spool(path)
            shared.conn.execute("PRAGMA busy_timeout=3000")
            holder = gi.Spool(path)
            rec = delivery("pull_request.closed")
            with patch.object(self.spool, "conn", shared.conn), patch.object(gi.sys, "stderr", io.StringIO()) as err:
                holder.conn.execute("BEGIN IMMEDIATE")
                with self.assertRaises((http.client.HTTPException, OSError)):
                    self.post(rec)
                end = _t.monotonic() + 10
                while not self.metrics.counts and _t.monotonic() < end:
                    _t.sleep(0.02)
                _t.sleep(0.1)  # a second verdict would arrive now
                holder.conn.execute("ROLLBACK")
                self.assertEqual({"spool_error": 1}, self.metrics.counts)
                self.assertIn("verdict=spool_error status=- ", err.getvalue())
                expected = "SQLITE_BUSY" if sys.version_info >= (3, 11) else "OperationalError"
                self.assertIn(f"insert failed: spool_error {expected}", err.getvalue())
                self.assertNotIn("Traceback", err.getvalue())
                self.assertNotIn(rec["body"]["repository"]["node_id"], err.getvalue())  # no payload
                self.assertEqual({}, self.spool.counts())
                self.assertEqual(202, self.post(rec)[0])
                self.assertEqual({"pending": 1}, self.spool.counts())
            shared.conn.close()
            holder.conn.close()

    def test_captured_body_with_a_fresh_delivery_id_is_refused(self):
        rec = delivery("pull_request.closed")
        self.assertEqual(202, self.post(rec)[0])
        fresh = copy.deepcopy(rec)
        fresh["headers"]["X-GitHub-Delivery"] = "11111111-2222-3333-4444-555555555555"
        self.assertEqual(409, self.post(fresh)[0])
        self.assertEqual(b"", self.last_raw)
        self.assertEqual({"pending": 1}, self.spool.counts())
        self.assertEqual(1, self.metrics.counts["replay_body"])

    def test_seen_bodies_is_bounded_and_expires(self):
        clock = [0.0]
        seen = gi.SeenBodies(limit=2, ttl=10, clock=lambda: clock[0])
        self.assertTrue(seen.check_and_add(b"a"))
        self.assertFalse(seen.check_and_add(b"a"))
        self.assertTrue(seen.check_and_add(b"b"))
        self.assertTrue(seen.check_and_add(b"c"))  # evicts the oldest past the limit on next call
        self.assertTrue(seen.check_and_add(b"d"))
        self.assertLessEqual(len(seen.seen), 3)
        clock[0] = 100.0
        self.assertTrue(seen.check_and_add(b"d"), "expired digests are forgotten")

    def test_verdict_log_has_no_body_or_header_values(self):
        import io
        from contextlib import redirect_stderr
        rec = delivery("pull_request.closed")
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.post(rec, secret=b"bad")
            self.post(rec, extra={"X-GitHub-Delivery": "evil/../line"}, secret=None)
            self.post(rec)
        log = buf.getvalue()
        self.assertIn("verdict=signature status=401 event=- delivery=-", log)
        self.assertIn("verdict=accepted status=202 event=pull_request delivery=00000000-0000-0000-0000-00005eed0002", log)
        self.assertNotIn("sha256=", log)
        self.assertNotIn("full_name", log)
        self.assertNotIn("evil", log)


class SplitDrainTests(unittest.TestCase):
    def test_group_shared_spool_is_0660_and_never_world_readable(self):
        import os, stat
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "spool.db")
            gi.Spool(path, group_shared=True).add("d1", "push", delivery("push")["body"])
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(path + suffix):
                    self.assertEqual(0o660, stat.S_IMODE(os.stat(path + suffix).st_mode), suffix)

    def _foreign_spool(self, tmp: str, perms: int) -> str:
        """A spool the receiver created, as the drain (another uid) sees it."""
        import os
        path = str(Path(tmp) / "spool.db")
        gi.Spool(path, group_shared=True).add("d1", "push", delivery("push")["body"])
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(path + suffix):
                os.chmod(path + suffix, perms)
        return path

    def test_drain_opens_a_foreign_owned_0660_spool_without_chmod(self):
        # aegis-w9e: the drain (chaski) crash-looped on chmod EPERM of the
        # receiver-owned spool. A non-owner must verify, not chmod.
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            path = self._foreign_spool(tmp, 0o660)
            with mock.patch.object(gi.os, "geteuid", return_value=os.geteuid() + 1), \
                 mock.patch.object(gi.os, "chmod", side_effect=PermissionError("EPERM")) as chmod:
                spool = gi.Spool(path, group_shared=True)
                self.assertEqual(1, spool.pending())
            chmod.assert_not_called()

    def test_drain_refuses_a_foreign_owned_world_readable_spool(self):
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            path = self._foreign_spool(tmp, 0o666)
            with mock.patch.object(gi.os, "geteuid", return_value=os.geteuid() + 1):
                with self.assertRaisesRegex(PermissionError, "expected 0660"):
                    gi.Spool(path, group_shared=True)

    def test_drain_refuses_a_foreign_owned_spool_that_is_not_group_shared(self):
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            path = self._foreign_spool(tmp, 0o660)
            with mock.patch.object(gi.os, "geteuid", return_value=os.geteuid() + 1):
                with self.assertRaisesRegex(PermissionError, "owned by another user"):
                    gi.Spool(path)

    def test_spool_path_that_is_a_symlink_is_refused(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            real = self._foreign_spool(tmp, 0o660)
            link = str(Path(tmp) / "link.db")
            os.symlink(real, link)
            with self.assertRaisesRegex(PermissionError, "not a regular file"):
                gi.Spool(link, group_shared=True)
            # A dangling link is refused BEFORE anything is created through it.
            target = Path(tmp) / "never-created.db"
            dangling = str(Path(tmp) / "dangling.db")
            os.symlink(target, dangling)
            with self.assertRaisesRegex(PermissionError, "not a regular file"):
                gi.Spool(dangling, group_shared=True)
            self.assertFalse(target.exists())

    def test_owner_still_tightens_a_loose_spool_to_0660(self):
        import os, stat
        with tempfile.TemporaryDirectory() as tmp:
            path = self._foreign_spool(tmp, 0o666)
            gi.Spool(path, group_shared=True)
            self.assertEqual(0o660, stat.S_IMODE(os.stat(path).st_mode))

    def test_no_drain_receiver_never_writes_and_drain_cli_does(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "spool.db")
            spool = gi.Spool(path)
            spool.add("00000000-0000-0000-0000-00005eed0007", "push", delivery("push")["body"])
            out = subprocess.run([sys.executable, str(ROOT / "scripts/github_ingress.py"), "drain",
                                  "--spool", path, "--actor", "tester", "--repo", "someone/else"],
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(0, out.returncode, out.stderr)
            self.assertEqual({"foreign": 1}, json.loads(out.stdout.strip().splitlines()[-1]))


class FakeTransport:
    """Serves the recorded poll fixtures; counts requests; ETag 304 on repeat."""

    def __init__(self, remaining: int = 4000):
        self.remaining = remaining
        self.calls: list[str] = []
        self.files = {
            "/repos/intigraph/camayoc": "repo.json",
            "/repos/intigraph/camayoc/events?per_page=100": "events-page.json",
            "/repos/intigraph/camayoc/actions/runs?per_page=20": "runs-page.json",
            "/repos/intigraph/camayoc/pulls?state=open&per_page=100": "pulls-open.json",
            "/repos/intigraph/camayoc/pulls/177": "pull-177.json",
            "/repos/intigraph/camayoc/pulls/172": "pull-172.json",
        }

    overrides: dict  # path -> list of (status, headers, body), served first, once each

    def get(self, path, etag=None):
        self.calls.append(path)
        queued = getattr(self, "overrides", {}).get(path)
        if queued:
            return queued.pop(0)
        if path == "/rate_limit":
            return 200, {}, json.dumps({"resources": {"core": {"remaining": self.remaining}}}).encode()
        name = self.files.get(path)
        if name is None:
            return 404, {}, b'{"message": "Not Found"}'
        tag = 'W/"' + hashlib.sha256(name.encode()).hexdigest()[:16] + '"'
        if etag == tag:
            return 304, {"x-poll-interval": "60"}, b""
        return 200, {"etag": tag, "x-poll-interval": "60"}, (POLL / name).read_bytes()


class PollerTests(unittest.TestCase):
    def poller(self, transport, spool=None, **kw):
        return gi.Poller(spool or gi.Spool(":memory:"), transport, ["intigraph/camayoc"], **kw)

    def test_cycle_hydrates_spools_and_then_304s(self):
        t = FakeTransport()
        p = self.poller(t)
        first = p.cycle(now=1000)
        self.assertNotIn("skipped", first)
        # 2 PR, 2 push, 2 review, 2 comment events and 1 run; DeleteEvent is not mapped;
        # plus one open-list sighting (aegis-xxoa.5).
        self.assertEqual(10, first["accepted"])
        # Hydration: each object once per cycle, though two events name PR 177.
        self.assertEqual(1, t.calls.count("/repos/intigraph/camayoc/pulls/177"))
        self.assertIn("/repos/intigraph/camayoc/pulls/140", t.calls)  # recorded 404: stays trimmed
        self.assertEqual({"pending": 10}, p.spool.counts())
        second = p.cycle(now=1100)
        self.assertEqual(3, second["not_modified"])  # events, open list, runs
        self.assertNotIn("accepted", second)
        drained = gi.drain_once(p.spool, actor="t", writer=Collect(), repos={"intigraph/camayoc"}, now=1200)
        self.assertEqual(0, drained.get("retry", 0))
        self.assertGreaterEqual(drained["written"], 6)

    def test_429_ends_the_cycle_and_backs_off_until_retry_after(self):
        t = FakeTransport()
        t.overrides = {"/repos/intigraph/camayoc/events?per_page=100": [(429, {"retry-after": "120"}, b"")]}
        spool = gi.Spool(":memory:")
        receipt = self.poller(t, spool).cycle(now=1000)
        self.assertEqual(1120, receipt["rate_limited"])
        self.assertNotIn("/repos/intigraph/camayoc/actions/runs?per_page=20", t.calls)  # cycle ended at once
        calls = len(t.calls)
        self.assertIn("backoff", self.poller(t, spool).cycle(now=1100)["skipped"])
        self.assertEqual(calls, len(t.calls))  # not even /rate_limit during the backoff
        later = self.poller(t, spool).cycle(now=1121)
        self.assertNotIn("skipped", later)
        self.assertEqual(10, later["accepted"])  # 9 events + the open-list sighting of PR 177
        self.assertEqual(0, spool.get_state("backoff_n"))

    def test_403_with_spent_quota_waits_for_the_reset_and_otherwise_doubles(self):
        t = FakeTransport()
        t.overrides = {"/repos/intigraph/camayoc": [(403, {"x-ratelimit-remaining": "0",
                                                           "x-ratelimit-reset": "5000"}, b"")]}
        spool = gi.Spool(":memory:")
        self.assertEqual(5000, self.poller(t, spool).cycle(now=1000)["rate_limited"])
        t.overrides = {"/repos/intigraph/camayoc": [(403, {}, b""), (403, {}, b"")]}
        self.assertEqual(5000 + 120, self.poller(t, spool).cycle(now=5000)["rate_limited"])  # 60 * 2**1
        self.assertEqual(5120 + 240, self.poller(t, spool).cycle(now=5120)["rate_limited"])

    def test_transient_hydration_failure_stays_retryable(self):
        t = FakeTransport()
        t.overrides = {"/repos/intigraph/camayoc/pulls/177": [(502, {}, b"")]}
        spool = gi.Spool(":memory:")
        p = self.poller(t, spool)
        receipt = p.cycle(now=1000)
        self.assertEqual(2, receipt["hydration_retry"])  # both PR 177 events
        rows = spool.conn.execute("SELECT state, attempts, reason FROM deliveries WHERE state='hydrate'").fetchall()
        self.assertEqual(2, len(rows))
        self.assertTrue(all(r[1] == 1 and "HTTP 502" in r[2] for r in rows), rows)
        gi.drain_once(spool, actor="t", writer=Collect(), now=1000)  # drain never touches 'hydrate'
        self.assertEqual(2, spool.conn.execute("SELECT COUNT(*) FROM deliveries WHERE state='hydrate'").fetchone()[0])
        self.assertEqual(0, spool.conn.execute(
            "SELECT COUNT(*) FROM deliveries WHERE state='quarantined' AND reason LIKE '%PR_%'").fetchone()[0])
        p.cycle(now=1100)  # past the 10 s backoff: fetch succeeds
        self.assertEqual(0, spool.conn.execute("SELECT COUNT(*) FROM deliveries WHERE state='hydrate'").fetchone()[0])
        writer = Collect()
        gi.drain_once(spool, actor="t", writer=writer, now=1200)
        kinds = {activity(b)["githubEventKind"] for b in writer.bodies}
        self.assertTrue({"pull_request.opened", "pull_request.closed"} <= kinds, kinds)

    def test_spent_budget_leaves_hydration_pending_not_quarantined(self):
        spool = gi.Spool(":memory:")
        # rate_limit is free; repo, events, runs = 3; one hydration fits, the rest wait.
        receipt = self.poller(FakeTransport(), spool, budget_per_hour=4).cycle(now=10)
        self.assertTrue(receipt["over_budget"])
        waiting = spool.conn.execute("SELECT COUNT(*) FROM deliveries WHERE state='hydrate'").fetchone()[0]
        self.assertGreaterEqual(waiting, 1)
        gi.drain_once(spool, actor="t", writer=Collect(), now=11)
        self.assertEqual(waiting, spool.conn.execute(
            "SELECT COUNT(*) FROM deliveries WHERE state='hydrate'").fetchone()[0])
        self.poller(FakeTransport(), spool, budget_per_hour=50).cycle(now=3600 * 2)  # next hour
        self.assertEqual(0, spool.conn.execute("SELECT COUNT(*) FROM deliveries WHERE state='hydrate'").fetchone()[0])

    def test_webhook_and_poll_of_one_change_write_once(self):
        spool = gi.Spool(":memory:")
        rec = delivery("pull_request.closed")
        spool.add(rec["headers"]["X-GitHub-Delivery"], "pull_request", rec["body"], now=0)
        self.poller(FakeTransport(), spool).cycle(now=1)
        writer = Collect()
        counts = gi.drain_once(spool, actor="t", writer=writer, repos={"intigraph/camayoc"}, now=2)
        closed = [b for b in writer.bodies if activity(b)["githubEventKind"] == "pull_request.closed"]
        self.assertEqual(1, len(closed))
        self.assertGreaterEqual(counts["duplicate"], 1)
        self.assertEqual("2026-10-27T18:56:18Z", activity(closed[0])["occurredAt"])

    def test_poll_keeps_the_events_state_not_the_hydrated_one(self):
        spool = gi.Spool(":memory:")
        self.poller(FakeTransport(), spool).cycle(now=1)
        writer = Collect()
        gi.drain_once(spool, actor="t", writer=writer, now=2)
        opened = [activity(b) for b in writer.bodies if activity(b)["githubEventKind"] == "pull_request.opened"]
        self.assertEqual(1, len(opened))
        self.assertEqual(("open", False), (opened[0]["githubState"], opened[0]["githubMerged"]))
        self.assertNotIn("githubDraft", opened[0])

    def test_budget_and_reserve(self):
        t = FakeTransport(remaining=900)
        receipt = self.poller(t, reserve=1000).cycle(now=1)
        self.assertEqual("below reserve", receipt["skipped"])
        self.assertEqual(["/rate_limit"], t.calls)
        t = FakeTransport()
        receipt = self.poller(t, budget_per_hour=2).cycle(now=1)
        self.assertTrue(receipt["over_budget"])
        self.assertEqual(2, receipt["requests"])

    def test_only_a_real_404_is_quarantined(self):
        spool = gi.Spool(":memory:")
        self.poller(FakeTransport(), spool).cycle(now=1)
        gi.drain_once(spool, actor="t", writer=Collect(), now=2)
        rows = spool.conn.execute("SELECT id, reason FROM deliveries WHERE state='quarantined'").fetchall()
        self.assertEqual(1, len(rows), rows)  # the review on PR 140, whose fetch was a recorded 404
        self.assertEqual("invalid pull_request", rows[0][1])


OPEN_LIST = "/repos/intigraph/camayoc/pulls?state=open&per_page=100"


def observed(writer: "Collect") -> list[dict]:
    return [activity(b) for b in writer.bodies if activity(b)["githubEventKind"] == "pull_request.observed"]


class OpenPullRequestSweepTests(unittest.TestCase):
    """aegis-xxoa.5: a quiet open PR is recorded, and a vanished one is resolved."""

    def poller(self, transport, spool):
        return gi.Poller(spool, transport, ["intigraph/camayoc"])

    def quiet(self) -> FakeTransport:
        """Only the open list carries PR 177: no events, no runs."""
        t = FakeTransport()
        empty = (200, {}, b"[]")
        t.overrides = {"/repos/intigraph/camayoc/events?per_page=100": [empty, empty],
                       "/repos/intigraph/camayoc/actions/runs?per_page=20": [(200, {}, b'{"workflow_runs": []}')] * 2}
        return t

    def test_a_quiet_open_pr_is_recorded_once(self):
        spool, t = gi.Spool(":memory:"), self.quiet()
        p = self.poller(t, spool)
        p.cycle(now=1)
        writer = Collect()
        gi.drain_once(spool, actor="t", writer=writer, now=2)
        seen = observed(writer)
        self.assertEqual(1, len(seen))
        self.assertEqual(("open", False), (seen[0]["githubState"], seen[0]["githubMerged"]))
        self.assertEqual("2026-10-27T18:50:00Z", seen[0]["occurredAt"])
        self.assertNotIn("githubActorLogin", seen[0])  # a sighting has no actor
        self.assertEqual(1, len(spool.open_prs("intigraph/camayoc")))
        # The list unchanged (304), then re-served without an ETag: no new record either way.
        p.cycle(now=100)
        t.overrides[OPEN_LIST] = [(200, {}, (POLL / "pulls-open.json").read_bytes())]
        p.cycle(now=200)
        again = Collect()
        gi.drain_once(spool, actor="t", writer=again, now=201)
        self.assertEqual([], observed(again))

    def test_a_pr_gone_from_the_list_is_fetched_and_recorded_as_it_is(self):
        spool, t = gi.Spool(":memory:"), self.quiet()
        p = self.poller(t, spool)
        p.cycle(now=1)
        gi.drain_once(spool, actor="t", writer=Collect(), now=2)
        t.overrides[OPEN_LIST] = [(200, {}, b"[]")]
        p.cycle(now=100)
        self.assertEqual(1, t.calls.count("/repos/intigraph/camayoc/pulls/177"))
        writer = Collect()
        gi.drain_once(spool, actor="t", writer=writer, now=101)
        seen = observed(writer)
        self.assertEqual(1, len(seen))
        self.assertEqual(("closed", True), (seen[0]["githubState"], seen[0]["githubMerged"]))
        self.assertEqual("24091efeed09250206b3f3295bc7a31867c5b2c2", seen[0]["githubMergeCommitSha"])
        self.assertEqual({}, spool.open_prs("intigraph/camayoc"))

    def test_a_full_page_never_presumes_a_pr_closed(self):
        spool, t = gi.Spool(":memory:"), self.quiet()
        p = self.poller(t, spool)
        p.cycle(now=1)
        other = json.loads((POLL / "pulls-open.json").read_text())
        other[0].update(node_id="PR_other", number=999, url="https://api.github.com/repos/intigraph/camayoc/pulls/999")
        t.overrides[OPEN_LIST.replace("per_page=100", "per_page=1")] = [(200, {}, json.dumps(other).encode())]
        old = gi.OPEN_PAGE
        gi.OPEN_PAGE = 1
        try:
            receipt = p.cycle(now=100)
        finally:
            gi.OPEN_PAGE = old
        self.assertEqual(["intigraph/camayoc"], receipt["truncated"])
        self.assertNotIn("/repos/intigraph/camayoc/pulls/177", t.calls)  # no gone-fetch
        self.assertIn("PR_kwDOTvaTnM8AAAABLF8ZkA", spool.open_prs("intigraph/camayoc"))  # memory kept

    def test_a_failed_list_changes_nothing(self):
        spool, t = gi.Spool(":memory:"), self.quiet()
        p = self.poller(t, spool)
        p.cycle(now=1)
        t.overrides[OPEN_LIST] = [(502, {}, b"bad gateway")]
        receipt = p.cycle(now=100)
        self.assertTrue(any("pulls?state=open" in e for e in receipt["errors"]))
        self.assertNotIn("/repos/intigraph/camayoc/pulls/177", t.calls)
        self.assertEqual(1, len(spool.open_prs("intigraph/camayoc")))


class MergeabilityObservationTests(unittest.TestCase):
    quiet = OpenPullRequestSweepTests.quiet

    def poller(self, transport, spool):
        return gi.Poller(spool, transport, ["intigraph/camayoc"], observe_mergeability=True)

    def details(self, transport, **fields):
        pr = json.loads((POLL / "pulls-open.json").read_text())[0]
        pr.update(mergeable=False, mergeable_state="dirty", **fields)
        pr["base"]["sha"] = "a" * 40
        path = "/repos/intigraph/camayoc/pulls/177"
        transport.overrides[path] = [(200, {}, json.dumps(pr).encode())]
        return pr

    def test_detail_snapshot_survives_redaction_and_has_observation_time(self):
        spool, t = gi.Spool(":memory:"), self.quiet()
        self.details(t)
        self.poller(t, spool).cycle(now=1000)
        writer = Collect()
        gi.drain_once(spool, actor="t", writer=writer, now=1001)
        seen = observed(writer)
        self.assertEqual(1, len(seen))
        self.assertIs(False, seen[0]["githubMergeable"])
        self.assertEqual("dirty", seen[0]["githubMergeableState"])
        self.assertEqual("a" * 40, seen[0]["githubBaseSha"])
        self.assertEqual("1970-01-01T00:16:40Z", seen[0]["occurredAt"])

    def test_unchanged_list_rechecks_detail_and_does_not_reemit_unchanged_snapshot(self):
        spool, t = gi.Spool(":memory:"), self.quiet()
        p = self.poller(t, spool)
        self.details(t)
        p.cycle(now=1000)
        gi.drain_once(spool, actor="t", writer=Collect(), now=1001)
        self.details(t)
        p.cycle(now=1100)
        writer = Collect()
        gi.drain_once(spool, actor="t", writer=writer, now=1101)
        self.assertEqual([], observed(writer))
        pr = self.details(t)
        pr["base"]["sha"] = "b" * 40
        pr["mergeable"], pr["mergeable_state"] = True, "clean"
        t.overrides["/repos/intigraph/camayoc/pulls/177"] = [(200, {}, json.dumps(pr).encode())]
        p.cycle(now=1200)
        gi.drain_once(spool, actor="t", writer=writer, now=1201)
        self.assertEqual(1, len(observed(writer)))
        self.assertEqual("b" * 40, observed(writer)[0]["githubBaseSha"])
        self.assertIs(True, observed(writer)[0]["githubMergeable"])

    def test_detail_unknown_does_not_become_clean(self):
        spool, t = gi.Spool(":memory:"), self.quiet()
        pr = self.details(t)
        pr["mergeable"], pr["mergeable_state"] = None, "unknown"
        t.overrides["/repos/intigraph/camayoc/pulls/177"] = [(200, {}, json.dumps(pr).encode())]
        self.poller(t, spool).cycle(now=1000)
        writer = Collect()
        gi.drain_once(spool, actor="t", writer=writer, now=1001)
        self.assertNotIn("githubMergeable", observed(writer)[0])
        self.assertEqual("unknown", observed(writer)[0]["githubMergeableState"])

    def test_returning_state_is_a_new_observation_across_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'spool.db')
            writer = Collect()
            for index, mergeable in enumerate((False, True, False, False)):
                spool, t = gi.Spool(path), self.quiet()
                pr = self.details(t)
                pr['mergeable'] = mergeable
                pr['mergeable_state'] = 'clean' if mergeable else 'dirty'
                t.overrides['/repos/intigraph/camayoc/pulls/177'] = [(200, {}, json.dumps(pr).encode())]
                self.poller(t, spool).cycle(now=1000 + index * 100)
                gi.drain_once(spool, actor='t', writer=writer, now=1001 + index * 100)
                spool.conn.close()
            states = observed(writer)
            self.assertEqual([False, True, False], [p['githubMergeable'] for p in states])
            self.assertEqual('1970-01-01T00:20:00Z', states[-1]['occurredAt'])
            self.assertEqual(3, len({p['githubActivityKey'] for p in states}))

    def test_pending_observation_retries_byte_identically_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'spool.db')
            spool, t = gi.Spool(path), self.quiet()
            self.details(t)
            self.poller(t, spool).cycle(now=1000)
            attempts = []
            def fail(body):
                attempts.append(body)
                raise OSError('fixture unavailable')
            gi.drain_once(spool, actor='t', writer=fail, now=1001)
            spool.conn.close()
            spool, t = gi.Spool(path), self.quiet()
            self.details(t)
            self.poller(t, spool).cycle(now=1100)
            self.assertEqual(1, spool.pending())
            writer = Collect()
            gi.drain_once(spool, actor='t', writer=writer, now=1101)
            self.assertEqual(attempts, writer.bodies)
            spool.conn.close()

    def test_cursor_failure_rolls_back_queued_observation(self):
        spool = gi.Spool(':memory:')
        payload = delivery('pull_request.opened')['body']
        spool.conn.executescript("CREATE TRIGGER reject_cursor BEFORE INSERT ON pr_observations "
                                 "BEGIN SELECT RAISE(ABORT, 'fixture failure'); END;")
        with self.assertRaises(sqlite3.IntegrityError):
            spool.observe_pr('example/project', 'PR_fixture', 'a' * 64, payload, 1000)
        self.assertEqual(0, spool.pending())
        self.assertEqual(0, spool.conn.execute('SELECT COUNT(*) FROM pr_observations').fetchone()[0])
        spool.conn.execute('DROP TRIGGER reject_cursor')
        self.assertEqual('accepted', spool.observe_pr('example/project', 'PR_fixture', 'a' * 64, payload, 1000))
        self.assertEqual('duplicate', spool.observe_pr('example/project', 'PR_fixture', 'a' * 64, payload, 1100))
        self.assertEqual(1, spool.pending())

    def test_detail_identity_mismatch_writes_no_sighting(self):
        spool, t = gi.Spool(":memory:"), self.quiet()
        pr = self.details(t)
        pr["node_id"] = "PR_other"
        t.overrides["/repos/intigraph/camayoc/pulls/177"] = [(200, {}, json.dumps(pr).encode())]
        receipt = self.poller(t, spool).cycle(now=1000)
        self.assertTrue(any("identity unknown" in x for x in receipt["errors"]))
        writer = Collect()
        gi.drain_once(spool, actor="t", writer=writer, now=1001)
        self.assertEqual([], observed(writer))

    def test_detail_uses_existing_budget_and_rate_backoff(self):
        spool, t = gi.Spool(":memory:"), self.quiet()
        p = gi.Poller(spool, t, ["intigraph/camayoc"], budget_per_hour=3, observe_mergeability=True)
        receipt = p.cycle(now=1000)
        self.assertTrue(receipt["over_budget"])
        self.assertNotIn("/repos/intigraph/camayoc/pulls/177", t.calls)
        self.assertEqual(3, receipt["requests"])
        spool, t = gi.Spool(":memory:"), self.quiet()
        t.overrides["/repos/intigraph/camayoc/pulls/177"] = [(429, {"retry-after": "120"}, b"")]
        p = self.poller(t, spool)
        self.assertEqual(1120, p.cycle(now=1000)["rate_limited"])
        calls = list(t.calls)
        p.cycle(now=1100)
        self.assertEqual(calls, t.calls)

    def test_duplicate_or_malformed_list_never_replaces_last_complete_roster(self):
        for malformed in ('duplicate', 'malformed'):
            with self.subTest(malformed=malformed):
                spool, t = gi.Spool(":memory:"), self.quiet()
                old = {'PR_retained': ('https://api.github.com/repos/intigraph/camayoc/pulls/999', 999, 'old')}
                spool.set_open_prs('intigraph/camayoc', old)
                pr = self.details(t)
                page = [pr, pr if malformed == 'duplicate' else None]
                t.overrides['/repos/intigraph/camayoc/pulls?state=open&per_page=100'] = [
                    (200, {}, json.dumps(page).encode())]
                receipt = self.poller(t, spool).cycle(now=1000)
                self.assertIn('intigraph/camayoc', receipt['truncated'])
                self.assertEqual(old, spool.open_prs('intigraph/camayoc'))


class SpoolPrivacyTests(unittest.TestCase):
    def test_spool_files_are_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "spool.db")
            spool = gi.Spool(path)
            spool.add("d1", "push", delivery("push")["body"])
            for suffix in ("", "-wal", "-shm"):
                if Path(path + suffix).exists():
                    self.assertEqual(0o600, Path(path + suffix).stat().st_mode & 0o777, suffix)
            self.assertTrue(Path(path).exists())

    def test_bodies_are_stripped_before_they_touch_disk(self):
        push = copy.deepcopy(delivery("push")["body"])
        push["pusher"] = {"name": "scbrown", "email": "someone@example.invalid"}
        push["commits"] = [{"id": "1" * 40, "message": "secret plans",
                            "author": {"email": "someone@example.invalid"}}]
        push["head_commit"] = push["commits"][0]
        comment = copy.deepcopy(delivery("issue_comment.created")["body"])
        run = copy.deepcopy(delivery("workflow_run.completed")["body"])
        run["workflow_run"]["head_commit"] = {"author": {"email": "someone@example.invalid"}, "message": "m"}
        spool = gi.Spool(":memory:")
        spool.add("p", "push", push)
        spool.add("c", "issue_comment", comment)
        spool.add("w", "workflow_run", run)
        stored = " ".join(r[0].decode() for r in spool.conn.execute("SELECT body FROM deliveries"))
        for leaked in ("@example.invalid", "secret plans", "commits", "head_commit", "pusher", "Landed",
                       "Thanks", "Tracking"):
            self.assertNotIn(leaked, stored)
        self.assertIn("@donna-box", stored)  # the mention survives as itself
        # and the stripped spool still maps to the same records as the raw payloads
        writer = Collect()
        gi.drain_once(spool, actor="t", writer=writer)
        raw = [gi.episode_for(e, p, actor="t")[0] for e, p in
               (("push", push), ("issue_comment", comment), ("workflow_run", run))]
        # The drain asserts the (one, unchanged) repository node once (aegis-xxoa.5.1);
        # every other byte of each body is what the raw payload maps to.
        def no_repo(b):
            return json.dumps(dict(b, nodes=[n for n in b["nodes"] if n["type"] != "GitHubRepository"]),
                              sort_keys=True)
        self.assertEqual(sorted(no_repo(b) for b in raw), sorted(no_repo(b) for b in writer.bodies))
        self.assertEqual(1, sum(n["type"] == "GitHubRepository" and "description" in n
                                for b in writer.bodies for n in b["nodes"]))

    def test_retention_covers_investigation(self):
        self.assertGreaterEqual(gi.RETAIN_DAYS, 14)
        spool = gi.Spool(":memory:")
        spool.add("d1", "push", delivery("push")["body"], now=0)
        gi.drain_once(spool, actor="t", writer=Collect(), now=1)
        self.assertEqual(0, spool.purge(gi.RETAIN_DAYS, now=gi.RETAIN_DAYS * 86400 - 10))
        self.assertEqual(1, spool.purge(gi.RETAIN_DAYS, now=gi.RETAIN_DAYS * 86400 + 10))
        self.assertTrue(spool.activity_written(gi.episode_for("push", delivery("push")["body"], actor="t")[1]))


@requires_quipu_github_server
class RepositoryReferenceHttpTests(unittest.TestCase):
    def test_rename_replaces_only_changed_repository_fields(self):
        import planes
        from test_memory_write_safe_profiles import lab

        with lab(base_ns=ONT, server=QUIPU_GITHUB_SERVER) as post:
            self.assertEqual(200, post("/shapes", {"action": "load", "name": "github-test",
                             "turtle": (ROOT / "shapes/github.shapes.ttl").read_text()})[0])
            self.assertEqual(200, post("/graph/create", {"graph": GRAPH})[0])
            writer = gi.Writer()
            writer.ensured.add(GRAPH)
            spool = gi.Spool(":memory:")

            def send(path, body, *, client, form=False):
                status, result = post(path, body, form=form)
                self.assertEqual(200, status, result)
                return result

            def snapshot():
                with sqlite3.connect(post.db_path) as db:
                    return set(db.execute(
                        "SELECT e.iri, a.iri, hex(f.v), f.tx FROM facts f "
                        "JOIN terms e ON e.id=f.e JOIN terms a ON a.id=f.a WHERE f.valid_to IS NULL"))

            first = delivery("issue_comment.created")["body"]
            second = delivery("pull_request.opened")["body"]
            name = "intigraph/renamed"
            url = "https://github.com/" + name
            second["repository"].update(full_name=name, html_url=url)
            repo = ONT + gi.node_name(first["repository"]["node_id"])
            with patch.object(planes, "_post", send), patch.dict(os.environ, QUIPU_BASE_NS=ONT):
                spool.add("first", "issue_comment", first, now=0)
                self.assertEqual({"written": 1}, gi.drain_once(spool, actor="tester", writer=writer, now=1))
                before = snapshot()
                spool.add("second", "pull_request", second, now=2)
                self.assertEqual({"written": 1}, gi.drain_once(spool, actor="tester", writer=writer, now=3),
                                 list(spool.conn.execute("SELECT reason FROM deliveries")))
                after = snapshot()

            changed = {ONT + "githubUrl", ONT + "githubFullName", "http://www.w3.org/2000/01/rdf-schema#comment"}
            self.assertEqual({row for row in before if row[0] == repo and row[1] in changed}, before - after)
            added = [row for row in after - before if row[0] == repo]
            self.assertCountEqual(changed, [row[1] for row in added])
            self.assertEqual(1, len({row[3] for row in added}))
            status, result = post("/query", {"query": f"PREFIX a: <{ONT}> SELECT ?name ?url ?activity WHERE {{ "
                                   f"GRAPH <{GRAPH}> {{ <{repo}> a:githubFullName ?name ; a:githubUrl ?url . "
                                   f"?activity a a:GitHubActivity ; a:inGitHubRepository <{repo}> . }} }}"})
            self.assertEqual(200, status, result)
            self.assertEqual([(name, url)] * 2, [(r["name"], r["url"]) for r in result["rows"]])


    def test_label_removal_preserves_subjects_and_provenance(self):
        from test_memory_write_safe_profiles import lab
        with lab(base_ns=ONT, server=QUIPU_GITHUB_SERVER) as post:
            self.assertEqual(200, post("/shapes", {"action": "load", "name": "github-test",
                             "turtle": (ROOT / "shapes/github.shapes.ttl").read_text()})[0])
            self.assertEqual(200, post("/graph/create", {"graph": GRAPH})[0])

            def rows(pattern):
                status, result = post("/query", {"query": f"PREFIX a: <{ONT}> SELECT * WHERE {{ GRAPH <{GRAPH}> {{ {pattern} }} }}"})
                self.assertEqual(200, status, result)
                return result["rows"]

            membership = "?pr a a:GitHubPullRequest ; a:githubLabel a:github.LA_review ."
            for action in ("labeled", "unlabeled"):
                body, _ = gi.episode_for("pull_request", label_delivery(action), actor="tester")
                status, result = post("/episode", body)
                self.assertEqual(200, status, result)
                self.assertNotEqual(False, result.get("conforms"), result)
                self.assertTrue(rows(membership))
            for count in (1, 0):
                status, result = post("/update", gi.label_retraction(body), form=True)
                self.assertEqual(200, status, result)
                self.assertEqual(count, result["retracted"])
                self.assertFalse(rows(membership))
            for cls in ("GitHubBranch", "GitHubLabel"):
                self.assertTrue(rows(f"?subject a a:{cls} ; <http://www.w3.org/ns/prov#wasGeneratedBy> ?episode ."))


    def test_edge_only_references_keep_repository_rows_flat(self):
        from test_memory_write_safe_profiles import lab
        with lab(base_ns="http://aegis.gastown.local/ontology/", server=QUIPU_GITHUB_SERVER) as post:
            self.assertEqual(200, post("/shapes", {"action": "load", "name": "github-test",
                             "turtle": (ROOT / "shapes/github.shapes.ttl").read_text()})[0])
            self.assertEqual(200, post("/graph/create", {"graph": GRAPH})[0])
            spool = gi.Spool(":memory:")
            repo_iri = "http://aegis.gastown.local/ontology/github.R_kgDOTvaTnA"
            # The same well-formed endpoint must fail before its first assertion.
            missing, _ = gi.episode_for("issue_comment", delivery("issue_comment.created")["body"],
                                        actor="tester")
            missing["nodes"] = [n for n in missing["nodes"] if n["type"] != "GitHubRepository"]
            status, error = post("/episode", missing)
            self.assertEqual(400, status, error)
            self.assertIn("Class constraint", error)
            self.assertIn("GitHubRepository", error)

            snapshots = []
            bodies = []

            def write(body):
                status, result = post("/episode", body)
                self.assertEqual(200, status, result)
                self.assertNotEqual(False, result.get("conforms"), result)
                bodies.append(body)
                with sqlite3.connect(post.db_path) as db:
                    snapshots.append(db.execute(
                        "SELECT a.iri, hex(f.v), f.tx FROM facts f "
                        "JOIN terms e ON e.id=f.e JOIN terms a ON a.id=f.a "
                        "WHERE e.iri=? AND f.valid_to IS NULL "
                        "ORDER BY a.iri, f.v, f.tx", (repo_iri,)).fetchall())
                    # Both activity and subject edges resolve to the exact IRI
                    # written by the first delivery, rather than a fresh stub.
                    for edge in body["edges"]:
                        if edge["relation"] != "inGitHubRepository":
                            continue
                        self.assertEqual("github.R_kgDOTvaTnA", edge["target"])
                        source_iri = "http://aegis.gastown.local/ontology/" + edge["source"]
                        status, result = post("/query", {"verbose": True, "query":
                            f"SELECT ?repo WHERE {{ GRAPH <{GRAPH}> {{ <{source_iri}> "
                            "<http://aegis.gastown.local/ontology/inGitHubRepository> ?repo } }"})
                        self.assertEqual(200, status, result)
                        self.assertEqual([{"repo": repo_iri}], result["rows"])

            for path in sorted(DELIVERIES.glob("*.json")):
                rec = json.loads(path.read_text())
                spool.add(rec["headers"]["X-GitHub-Delivery"], rec["headers"]["X-GitHub-Event"], rec["body"])
            def interrupt_second(body):
                if len(bodies) == 1:
                    raise TimeoutError("delivery interrupted")
                write(body)

            counts = gi.drain_once(spool, actor="tester", writer=interrupt_second, now=10)
            self.assertEqual({"written": 1, "retry": 7, "ignored": 1}, counts)
            counts = gi.drain_once(spool, actor="tester", writer=write, now=100)
            self.assertEqual({"written": 7}, counts,
                             list(spool.conn.execute("SELECT id, reason FROM deliveries")))
            self.assertEqual(8, len(snapshots))
            self.assertEqual(8, len(snapshots[0]))
            self.assertEqual(1, sum(row[0] == "http://www.w3.org/ns/prov#wasGeneratedBy"
                                    for row in snapshots[0]))
            self.assertTrue(all(rows == snapshots[0] for rows in snapshots[1:]))
            self.assertEqual(1, sum(n["type"] == "GitHubRepository"
                                    for body in bodies for n in body["nodes"]))


@requires_quipu
class QuipuRoundTripTests(unittest.TestCase):
    """The replayed episodes in a real store: shapes hold, re-ingest is a no-op,
    and the stored queries answer."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = str(Path(cls.tmp.name) / "s.db")
        subprocess.run([str(QUIPU), "graph", "create", GRAPH, "--db", cls.db], check=True, capture_output=True)
        _, cls.bodies = replay()
        cls.outputs = []
        for i, body in enumerate(cls.bodies + cls.bodies[:1]):
            path = Path(cls.tmp.name) / f"ep{i}.json"
            path.write_text(json.dumps(body))
            out = subprocess.run([str(QUIPU), "episode", str(path), "--db", cls.db,
                                  "--timestamp", "2026-10-28T00:00:00Z",
                                  "--base-ns", "http://aegis.gastown.local/ontology/"],
                                 capture_output=True, text=True, check=True)
            cls.outputs.append(out.stdout)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def read(self, sparql: str) -> str:
        return subprocess.run([str(QUIPU), "read", sparql, "--db", self.db], capture_output=True, text=True,
                              check=True).stdout

    def test_episode_hash_matches_store(self):
        for body in self.bodies:
            iri = gi._base_ns() + "episode_" + body["name"].replace(":", "_")
            out = self.read(f"SELECT ?hash WHERE {{ GRAPH <{GRAPH}> {{ "
                            f"<{iri}> <{gi._base_ns()}contentHash> ?hash }} }}")
            self.assertIn(gi.episode_content_hash(body), out)

    def test_exported_window_conforms_to_the_shapes(self):
        ttl = subprocess.run([str(QUIPU), "export", "--graph", GRAPH, "--format", "turtle", "--db", self.db],
                             capture_output=True, text=True, check=True).stdout
        data = Path(self.tmp.name) / "window.ttl"
        data.write_text(ttl)
        out = subprocess.run([str(QUIPU), "validate", "--shapes", str(ROOT / "shapes/github.shapes.ttl"),
                              "--data", str(data)], capture_output=True, text=True)
        self.assertTrue(out.stdout.lstrip().startswith("valid"), out.stdout + out.stderr)
        self.assertEqual(8, ttl.count("aegis:GitHubActivity") or ttl.count("GitHubActivity>"))

    def test_repository_metadata_is_not_repeated_and_edges_survive(self):
        """Only changed metadata includes a node; edges keep its stable IRI."""
        full_nodes = [n for body in self.bodies for n in body["nodes"]
                      if n["type"] == "GitHubRepository"]
        self.assertEqual(1, len(full_nodes))
        for body in self.bodies[1:]:
            self.assertFalse(any(n["type"] == "GitHubRepository" for n in body["nodes"]))
        out = self.read("SELECT ?name WHERE { GRAPH ?g { <http://aegis.gastown.local/ontology/github.R_kgDOTvaTnA> "
                        "<http://aegis.gastown.local/ontology/githubFullName> ?name } }")
        self.assertIn('"intigraph/camayoc"', out)
        self.assertIn("1 results", out)

    def test_reingest_writes_nothing(self):
        self.assertIn("0 facts (tx 0)", self.outputs[-1])

    def stored(self, name: str, **params: str) -> str:
        template = json.loads((ROOT / "queries" / f"{name}.json").read_text())["template"]
        template = template.replace("{githubGraph}", GRAPH)
        for key, value in params.items():
            template = template.replace("{" + key + "}", value)
        return self.read(template)

    def test_stored_queries_answer(self):
        state = self.stored("camayoc_github_pr_current_state_v2",
                            pr="http://aegis.gastown.local/ontology/github.PR_kwDOTvaTnM8AAAABLF8ZkA")
        self.assertIn('"pull_request.closed"', state)
        self.assertIn("1 results", state)
        absent = self.stored("camayoc_github_pr_current_state_v2",
                             pr="http://aegis.gastown.local/ontology/github.PR_kwDOAbsentAbsent0000")
        self.assertIn("0 results", absent)
        ci = self.stored("camayoc_github_default_branch_ci", repo="intigraph/camayoc", branch="main")
        self.assertIn('"ci"\t"success"', ci)
        threads = self.stored("camayoc_github_participating_threads", login="donna-box")
        self.assertIn("github.PR_kwDOTvaTnM8AAAABKYAZcg", threads)
        self.assertIn("1 results", threads)


ONT = "http://aegis.gastown.local/ontology/"


def rows(out: str) -> list[list[str]]:
    """The data rows of `quipu read` output (after the dashed rule, before the count)."""
    lines = out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("---")) + 1
    return [line.split("\t") for line in lines[start:] if line.strip() and not line.endswith("results")]


@requires_order_cli
class LatestActivityOrderTests(unittest.TestCase):
    """Current state is the latest activity by GitHub event INSTANT, whatever the
    ingest order, the UTC offset or the fractional seconds; ties are deterministic."""

    REPO = ONT + "github.R_kgDOTvaTnA"

    @classmethod
    def pr_event(cls, action, node, number, head, draft, state, when, merged=False):
        body = copy.deepcopy(delivery("pull_request.opened")["body"])
        body["action"] = action
        pr = body["pull_request"]
        pr.update({"node_id": node, "number": number, "id": 900000 + number, "draft": draft,
                   "state": state, "merged": merged, "created_at": when, "updated_at": when,
                   "closed_at": when if state == "closed" else None})
        pr["html_url"] = pr["html_url"].rsplit("/", 1)[0] + f"/{number}"
        pr["head"]["sha"] = head
        return gi.episode_for("pull_request", body, actor="tester")[0]

    @classmethod
    def setUpClass(cls):
        h = lambda c: c * 40
        e = cls.pr_event
        A, B, C, D = (f"PR_kwDOTvaTnM8AAAAOrder{x}" for x in "ABCD")
        # Each list is in INGEST order: newest or out-of-order first, oldest LAST.
        cls.episodes = [
            # A: the synchronize is the latest instant (11:10Z) but sorts FIRST lexically.
            e("synchronize", A, 9001, h("2"), False, "open", "2026-10-28T06:10:00-05:00"),
            e("edited", A, 9001, h("1"), False, "open", "2026-10-28T11:09:59.5Z"),
            e("ready_for_review", A, 9001, h("1"), False, "open", "2026-10-28T10:05:00Z"),
            e("opened", A, 9001, h("1"), True, "open", "2026-10-28T10:00:00Z"),
            # B: closed, the closing activity ingested first.
            e("closed", B, 9002, h("b"), False, "closed", "2026-10-28T10:20:00Z"),
            e("opened", B, 9002, h("b"), False, "open", "2026-10-28T10:00:00Z"),
            # C: a fractional second is later than the whole second (lexically it is earlier).
            e("edited", C, 9003, h("c"), True, "open", "2026-10-28T10:00:00.5Z"),
            e("opened", C, 9003, h("a"), False, "open", "2026-10-28T10:00:00Z"),
            # D: two activities at one instant.
            e("opened", D, 9004, h("d"), False, "open", "2026-10-28T10:00:00Z"),
            e("edited", D, 9004, h("e"), False, "open", "2026-10-28T10:00:00Z"),
        ]
        cls.nodes = dict(zip("ABCD", (A, B, C, D)))
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = str(Path(cls.tmp.name) / "s.db")
        subprocess.run([str(QUIPU_ORDER), "graph", "create", GRAPH, "--db", cls.db], check=True, capture_output=True)
        for i, body in enumerate(cls.episodes):
            path = Path(cls.tmp.name) / f"ep{i}.json"
            path.write_text(json.dumps(body))
            subprocess.run([str(QUIPU_ORDER), "episode", str(path), "--db", cls.db,
                            "--timestamp", f"2026-10-28T12:00:{i:02d}Z",
                            "--base-ns", ONT], capture_output=True, text=True, check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def stored(self, name: str, **params: str) -> str:
        template = json.loads((ROOT / "queries" / f"{name}.json").read_text())["template"]
        template = template.replace("{githubGraph}", GRAPH)
        for key, value in params.items():
            template = template.replace("{" + key + "}", value)
        out = subprocess.run([str(QUIPU_ORDER), "read", template, "--db", self.db],
                             capture_output=True, text=True, check=True).stdout
        return out

    def current(self, pr: str) -> list[str]:
        got = rows(self.stored("camayoc_github_pr_current_state_v2", pr=ONT + "github." + self.nodes[pr]))
        self.assertEqual(1, len(got), got)
        return got[0]

    def test_latest_by_instant_not_ingest_or_lexical_order(self):
        kind, at, state = self.current("A")[:3]
        self.assertEqual(('"pull_request.synchronize"', '"open"'), (kind, state))
        self.assertIn("2" * 40, self.current("A")[4])

    def test_fractional_second_is_later(self):
        self.assertEqual('"pull_request.edited"', self.current("C")[0])
        self.assertIn("c" * 40, self.current("C")[4])

    def test_closed_pr_reads_closed(self):
        self.assertEqual(('"pull_request.closed"', '"closed"'), (self.current("B")[0], self.current("B")[2]))

    def test_tie_is_deterministic(self):
        first = self.current("D")
        for _ in range(3):
            self.assertEqual(first, self.current("D"))

    def test_history_alone_is_incomplete(self):
        got = rows(self.stored("camayoc_github_open_pr_states", repo=self.REPO))
        self.assertEqual(1, len(got))
        self.assertIn("-1", got[0][1])


if __name__ == "__main__":
    unittest.main()
