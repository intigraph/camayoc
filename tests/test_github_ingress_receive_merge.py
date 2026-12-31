"""`serve --merge-superseded` frees spool places early and changes no written fact.

Synthetic spool, fake writers and a loopback receiver only: no network, no Quipu.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import hmac
import http.client
import io
import json
import random
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from pyoxigraph import Literal, NamedNode, Quad, Store as Graph

import test_github_ci_projection as projection
from test_github_ingress_passed_checks import BAD, DAY, FIXTURES, NOW, PUSH, ROOT, SHA, check, gi, iso, workflow

MAPPING, SHA256 = gi.load_mapping()
REPO = workflow()["repository"]["full_name"]
RULE = dict(actor="receiver", repos={REPO}, mapping=MAPPING, mapping_sha=SHA256)
NS = "http://aegis.gastown.local/ontology/"
OTHER_APP = {"app": {"id": 7}, "html_url": "https://example.com/build/1"}
PULL, COMMENT, RELEASE = (json.loads((FIXTURES / f"{name}.json").read_text())["body"]
                          for name in ("pull_request.closed", "issue_comment.created", "release.published"))


def event_of(body):
    return next((e for e in ("check_run", "workflow_run", "release", "comment", "pull_request")
                 if e in body), "push").replace("comment", "issue_comment")


def attempt(run, number, conclusion=None, at=NOW, **change):
    body = workflow(run, at, conclusion, name=change.pop("name", "CI"))
    body["workflow_run"].update({"run_attempt": number} | change)
    return body


def started(node, at=NOW, **change):
    """check_run.created of another app: the only in-flight state of that check."""
    body = check(node, None, at, **(OTHER_APP | change))
    body["action"] = "created"
    body["check_run"].update(status="queued", started_at=iso(at), completed_at=None)
    return body


class Recorder:
    """Keeps every written episode; can fail, or let deliveries arrive during a write.

    `judge` sees each body and may return (stored, fault): a write can fail with or
    without the store having taken it."""

    batch = True

    def __init__(self):
        self.bodies, self.faults, self.during, self.judge = [], [], None, None

    def __call__(self, body):
        during, self.during = self.during, None
        if during:
            during()
        if self.faults and (fault := self.faults.pop(0)):
            raise fault
        stored, fault = self.judge(body) if self.judge else (True, None)
        if stored:
            self.bodies.append(copy.deepcopy(body))
        if fault:
            raise fault


def answers(bodies):
    """What each reader that this repository can run answers from the written episodes."""
    graph, name = Graph(), NamedNode(gi.graph_iri())
    rows = []
    for body in bodies:
        nodes = {n["name"]: n for n in body["nodes"]}
        for n in body["nodes"]:
            subject = NamedNode(NS + n["name"])
            graph.add(Quad(subject, NamedNode("http://www.w3.org/1999/02/22-rdf-syntax-ns#type"),
                           NamedNode(NS + n["type"]), name))
            for key, value in n["properties"].items():
                for v in value if isinstance(value, list) else [value]:
                    graph.add(Quad(subject, NamedNode(NS + key), Literal(v), name))
        about = {e["source"]: e["target"] for e in body["edges"] if e["relation"] == "aboutGitHubEntity"}
        for e in body["edges"]:
            graph.add(Quad(NamedNode(NS + e["source"]), NamedNode(NS + e["relation"]),
                           NamedNode(NS + e["target"]), name))
        for n in body["nodes"]:
            p = n["properties"]
            if "githubStatus" in p:
                run = nodes[about[n["name"]]]
                rows.append(dict(a=n["name"], e=run["name"], etype=run["type"], kind=p["githubEventKind"],
                                 name=run["properties"]["githubName"], sha=p["commitSha"], base=p.get("githubBaseRef"),
                                 status=p["githubStatus"], conclusion=p.get("githubConclusion"),
                                 attempt=p.get("githubRunAttempt"), at=p["occurredAt"],
                                 ts=projection.ci.instant(p["occurredAt"]).timestamp()))
    params = {"repo": REPO, "branch": "main", "login": "stiwi", "number": str(PULL["pull_request"]["number"]),
              "pr": NS + gi.node_name(PULL["pull_request"]["node_id"]), "githubGraph": gi.graph_iri()}
    out = {}
    for path in sorted((ROOT / "queries").glob("camayoc_github_*.json")):
        query = json.loads(path.read_text())
        text = query["template"]
        for p in query["params"]:
            value = params[p["name"]]
            text = text.replace("{" + p["name"] + "}", NS + gi.node_name(PULL["repository"]["node_id"])
                                if p["name"] == "repo" and p["type"] == "iri" else value)
        out[query["name"]] = sorted(str(list(row)) for row in graph.query(text))
    out["ci state"] = {sha: projection.state([dict(r, sha=projection.HEAD) for r in rows if r["sha"] == sha], [])
                       for sha in {r["sha"] for r in rows}}
    out["red default branch"] = projection.failures(rows)
    return out


class Case(unittest.TestCase):
    def setUp(self):
        self.begin(True)

    def begin(self, on):
        self.on, self.store = on, Recorder()
        self.spool = gi.Spool(":memory:")
        self.addCleanup(self.spool.conn.close)
        self.spool.add("first", "ping", {}, now=NOW - 20 * DAY)
        self.drain(NOW - 20 * DAY)

    def receive(self, delivery, body, now=NOW, **kwargs):
        merged = []
        outcome = self.spool.add(delivery, event_of(body), body, now=now,
                                 **({"merge": RULE, "merged": merged} if self.on else {}), **kwargs)
        return outcome, merged

    def drain(self, now=NOW, **kwargs):
        with contextlib.redirect_stderr(io.StringIO()):
            return gi.drain_once(self.spool, actor="t", writer=self.store, now=now, **kwargs)

    def states(self):
        return dict(self.spool.conn.execute("SELECT id,state FROM deliveries WHERE id<>'first'"))

    def kept(self, *bodies):
        """Every order of arrival leaves every row waiting."""
        for rows in (bodies, bodies[::-1]):
            self.begin(True)
            for i, body in enumerate(rows):
                self.assertEqual(("accepted", []), self.receive(str(i), body))
            self.assertEqual({"pending"}, set(self.states().values()))


class Rule(Case):
    def test_a_waiting_state_gives_up_its_place_only_to_a_newer_one_that_arrives(self):
        for older, newer in ((workflow(1), workflow(1, NOW, "success")),
                             (started("CR_1", NOW - 60), check("CR_1", at=NOW, **OTHER_APP))):
            for first in ("older", "newer"):
                with self.subTest(event=event_of(older), first=first):
                    self.begin(True)
                    rows = [("older", older), ("newer", newer)]
                    for name, body in rows if first == "older" else rows[::-1]:
                        last = self.receive(name, body)
                    merges = first == "older"
                    self.assertEqual(("accepted", ["older"] if merges else []), last)
                    self.assertEqual({"older": "superseded" if merges else "pending", "newer": "pending"},
                                     self.states())
                    self.assertEqual({"superseded": 0 if merges else 1, "written": 1},
                                     {"superseded": 0} | self.drain())

    def test_the_superseded_row_names_the_rule_and_its_replacement_and_keeps_its_body(self):
        self.receive("older", workflow(1))
        before = self.spool.conn.execute("SELECT body FROM deliveries WHERE id='older'").fetchone()
        self.receive("newer", workflow(1, NOW, "success"))
        self.assertEqual((*before, "superseded at receive by delivery newer"), self.spool.conn.execute(
            "SELECT body,reason FROM deliveries WHERE id='older'").fetchone())

    def test_results_of_different_runs_that_share_a_name_are_kept(self):
        self.kept(workflow(1, NOW - 5, "success"), workflow(2, NOW, "success"))
        self.kept(attempt(1, 1, "success", workflow_id=11), attempt(1, 1, "success", NOW + 5, workflow_id=22))
        self.kept(attempt(1, 1, "success"), attempt(1, 2, None, NOW + 5))
        self.kept(check("CR_1", run=1), check("CR_2", at=NOW + 5, run=2))
        self.kept(check("CR_1", app={"id": 7}), check("CR_1", at=NOW + 5, app={"id": 8}))

    def test_a_result_that_did_not_pass_neither_replaces_nor_is_replaced(self):
        for conclusion in [*BAD, None, "surprise"]:
            with self.subTest(conclusion=conclusion):
                bad = attempt(1, 1, "failure", NOW)
                bad["workflow_run"]["conclusion"] = conclusion
                self.kept(workflow(1), bad)
                self.kept(bad, attempt(1, 1, "success", NOW + 5))
                self.kept(check("CR_1", conclusion), check("CR_1", at=NOW + 5))

    def test_a_missing_or_unclear_identity_is_kept(self):
        for change in ({"workflow_id": None}, {"workflow_id": 0}, {"workflow_id": "1"}, {"node_id": None},
                       {"name": None}, {"head_sha": "short"}, {"run_attempt": None}, {"updated_at": "yesterday"}):
            with self.subTest(change=change):
                self.kept(attempt(1, 1, None, NOW - 60, **change), attempt(1, 1, "success", **change))
                self.kept(workflow(1), attempt(1, 1, "success", **change))
        for app in ({}, {"id": 0}, "x"):
            with self.subTest(app=app):
                self.kept(check("CR_1", app=app), check("CR_1", at=NOW + 5, app=app))
                self.kept(check("CR_1", app=app), check("CR_1", at=NOW + 5, app={"id": 7}))

    def test_a_newer_state_that_has_not_passed_replaces_nothing(self):
        self.kept(started("CR_1", NOW - 60), started("CR_1", NOW))
        self.kept(workflow(1, NOW - 60), workflow(1, NOW))

    def test_a_passed_state_that_is_not_the_newest_replaces_nothing(self):
        for rows in ((NOW + 5, "success"), (None, None), (NOW, "success")), ((None, None), (NOW + 5, "success")):
            self.begin(True)
            merged = [self.receive(str(i), workflow(1, at, result) if result else workflow(1))[1]
                      for i, (at, result) in enumerate(rows)]
            self.assertEqual([] if len(rows) == 3 else ["0"], sum(merged, []))

    def test_equal_instants_and_repeat_requests_are_kept(self):
        self.kept(workflow(1, NOW, "success"), workflow(1, NOW, "success"))
        again = check("CR_1", None, NOW)
        again["action"] = "rerequested"
        again["check_run"]["status"] = "queued"
        self.kept(again, check("CR_1", at=NOW + 5))

    def test_every_other_event_is_kept(self):
        self.kept(PUSH, PULL, COMMENT, RELEASE)
        for name in ("star", "check_suite"):
            self.assertEqual("accepted", self.spool.add(name, name, {"action": "completed"}, now=NOW, merge=RULE))
        self.assertEqual({"pending"}, set(self.states().values()))

    def test_a_redelivery_changes_nothing(self):
        self.receive("older", workflow(1))
        self.receive("newer", workflow(1, NOW, "success"))
        before = self.spool.conn.execute("SELECT * FROM deliveries ORDER BY id").fetchall()
        for name, body in (("older", workflow(1)), ("newer", workflow(1, NOW, "success"))):
            self.assertEqual(("duplicate", []), self.receive(name, body))
        self.assertEqual(before, self.spool.conn.execute("SELECT * FROM deliveries ORDER BY id").fetchall())

    def test_rows_that_were_tried_or_settled_are_left_alone(self):
        self.receive("older", workflow(1))
        self.store.faults = [OSError("down")]
        self.assertEqual({"retry": 1}, self.drain())
        self.assertEqual(("accepted", []), self.receive("newer", workflow(1, NOW, "success")))
        self.assertEqual({"written": 2}, self.drain(NOW + 5000))
        self.assertEqual(("accepted", []), self.receive("newest", workflow(1, NOW + 60, "success")))
        self.assertEqual({"written", "pending"}, set(self.states().values()))

    def test_quarantined_rows_can_still_be_requeued_and_replayed(self):
        delivery = "00000000-0000-4000-8000-000000000001"
        self.receive(delivery, workflow(1))
        self.store.faults = [gi.EpisodeRefused("shape")]
        self.assertEqual({"refused": 1}, self.drain())
        self.receive("newer", workflow(1, NOW, "success"))
        self.assertEqual("quarantined", self.states()[delivery])
        self.assertEqual(1, self.spool.requeue("permanent refusal", ids=[delivery], apply=True)["moved"])
        self.assertEqual({"superseded": 1, "written": 1}, self.drain(NOW + 10))

    def test_a_failure_while_merging_stores_nothing_and_keeps_the_older_row(self):
        self.receive("older", workflow(1))
        with patch.object(self.spool, "_index_history", side_effect=sqlite3.OperationalError("disk")):
            with self.assertRaises(sqlite3.OperationalError) as caught:
                self.receive("newer", workflow(1, NOW, "success"))
        self.assertTrue(caught.exception.not_stored)
        self.assertEqual({"older": "pending"}, self.states())
        self.assertEqual(("accepted", ["older"]), self.receive("newer", workflow(1, NOW, "success")))

    def test_the_recruitment_inbox_still_gets_every_delivery(self):
        self.receive("older", workflow(1), verified_webhook=True)
        self.receive("newer", workflow(1, NOW, "success"), verified_webhook=True)
        self.assertEqual(2, self.spool.recruitment_pending())


class Equivalence(Case):
    def compare(self, play):
        """The same history with the rule off and on writes the same episodes in the same order."""
        written, states, early = [], [], 0
        for on in (False, True):
            self.begin(on)
            play()
            written.append(self.store.bodies)
            states.append(self.states())
            early += self.spool.conn.execute("SELECT COUNT(*) FROM deliveries WHERE reason LIKE ?",
                                             (f"%{gi.MERGED_AT_RECEIVE}%",)).fetchone()[0]
        self.assertEqual(*written)
        self.assertEqual(*map(answers, written))
        self.assertEqual(*states)  # and every delivery ends the same way
        return early, written[1]

    def history(self, rng):
        rows = [PUSH, PULL, COMMENT, RELEASE]
        for run in range(1, 9):
            at, name = NOW - 3000 + 100 * run, rng.choice(("CI", "build"))
            result = rng.choice((*["success", "skipped"] * 6, *BAD))
            rows += [attempt(run, 1, None, at, name=name), attempt(run, 1, result, at + 50, name=name),
                     started(f"CR_x{run}", at, name=name), check(f"CR_x{run}", result, at + 60, name=name, **OTHER_APP),
                     check(f"CR_a{run}", "success", at + 40, run=run, name=name)]
            if result in BAD:
                rows += [attempt(run, 2, "success", at + 90, name=name),
                         check(f"CR_b{run}", "success", at + 80, run=run, name=name)]
        for body in rows:
            for key in ("workflow_run", "check_run"):
                if key in body:
                    body[key]["head_sha"] = f"{rng.randrange(2) + 1:040x}"
                    body[key]["head_branch"] = "main"
        return rows

    def test_shuffled_histories_with_duplicates_drains_and_faults(self):
        early = 0
        for seed in range(25):
            rng = random.Random(seed)
            rows = [(f"d{i:03}", body) for i, body in enumerate(self.history(rng))]
            rows += rng.sample(rows, 6)  # the same IDs again
            rows += [(f"x{name}", body) for name, body in rng.sample(rows[:40], 6)]  # the same bodies, new IDs
            if seed:  # seed 0 keeps the order GitHub sends
                rng.shuffle(rows)
            steps = [(name, body, rng.random() < 0.03, rng.choice((None, None, OSError("down"))),
                      rng.randrange(3, 60)) for name, body in rows]

            def play():
                for i, (name, body, drains, fault, limit) in enumerate(steps):
                    self.receive(name, body, NOW + i)
                    if drains:
                        self.store.faults = [fault]
                        self.drain(NOW + i, batch_limit=limit)
                for i in range(1, 9):
                    self.drain(NOW + 5000 * i)
                self.assertEqual(0, self.spool.pending())

            with self.subTest(seed=seed):
                merged, bodies = self.compare(play)
                early += merged
                self.assertTrue(answers(bodies)["camayoc_github_default_branch_ci"])
        self.assertGreater(early, 40)

    def test_a_late_failure_brings_back_the_same_passes(self):
        def play():
            self.receive("asked", workflow(1))
            self.receive("job-1", check("CR_1", at=NOW - 30, run=1))
            self.receive("job-2", check("CR_1", at=NOW - 20, run=1))
            self.receive("done", workflow(1, NOW, "success"))
            self.assertEqual(1, self.drain()["skipped"])
            self.receive("late", check("CR_0", "failure", NOW - 40, run=1), NOW + 5)
            self.assertEqual(1, self.drain(NOW + 5)["restored"])

        merged, bodies = self.compare(play)
        self.assertEqual(2, merged)
        self.assertEqual({"success", "failure"}, {
            n["properties"]["githubConclusion"] for b in bodies for n in b["nodes"]
            if n["properties"].get("githubEventKind") == "check_run.completed"})

    PAIRS = {"workflow_run": lambda: (workflow(1), workflow(1, NOW, "success")),
             "check_run": lambda: (started("CR_1", NOW - 60), check("CR_1", at=NOW, **OTHER_APP))}

    def moments(self, verdicts, expected):
        """The older state arrives before, during and after the write of the newer one.

        `verdicts` answers the writes of the newer state in turn; the last one stays.
        `expected` is the CI state once every delivery is settled."""
        for event, pair in self.PAIRS.items():
            for moment in ("first", "before", "during", "after"):
                older, newer = pair()

                def play():
                    left = list(verdicts)

                    def judge(body):
                        kinds = {n["properties"].get("githubEventKind") for n in body["nodes"]}
                        if f"{event}.completed" not in kinds:
                            return True, None
                        return left.pop(0) if len(left) > 1 else left[0]

                    self.receive("green", check("CR_0", at=NOW - 90, name="lint", **OTHER_APP))
                    self.drain()
                    self.store.judge = judge
                    arrive = lambda: self.receive("older", older)  # noqa: E731
                    if moment == "first":
                        arrive()
                    self.receive("newer", newer)
                    if moment == "before":
                        arrive()
                    elif moment == "during":
                        self.store.during = arrive
                    self.drain()
                    if moment == "after":
                        arrive()
                    for i in range(1, 5):
                        self.drain(NOW + 5000 * i)
                    self.assertEqual(0, self.spool.pending())

                with self.subTest(event=event, moment=moment):
                    merged, bodies = self.compare(play)
                    self.assertEqual(moment == "first", bool(merged))
                    written = moment in ("during", "after")
                    self.assertEqual({SHA: expected(written)}, {
                        sha: state[0] for sha, state in answers(bodies)["ci state"].items()})

    def test_an_older_state_around_a_write_that_succeeds(self):
        self.moments([(True, None)], lambda written: "green")

    def test_an_older_state_around_a_write_that_is_refused_for_good(self):
        refused = gi.EpisodeRefused("shape")
        self.moments([(False, refused)], lambda written: "pending" if written else "green")

    def test_an_older_state_around_a_write_that_times_out_and_is_repeated(self):
        for stored in (False, True):
            with self.subTest(stored=stored):
                self.moments([(stored, TimeoutError("timed out")), (True, None)], lambda written: "green")

    def test_a_request_that_arrives_while_its_refused_result_is_sent_is_written(self):
        """The result never reaches the store, so the run must read as pending, not green."""
        def play():
            self.receive("check", check("CR_1", at=NOW - 90, run=1))
            self.drain()
            self.receive("done", workflow(1, NOW, "success"))
            self.store.during = lambda: self.receive("asked", workflow(1))
            self.store.judge = lambda body: (False, gi.EpisodeRefused("shape")) if any(
                n["properties"].get("githubEventKind") == "workflow_run.completed" for n in body["nodes"]
            ) else (True, None)
            for i in range(5):
                self.drain(NOW + 5000 * i)
            self.assertEqual({"check": "written", "done": "quarantined", "asked": "written"}, self.states())

        merged, bodies = self.compare(play)
        self.assertEqual(0, merged)
        self.assertEqual("pending", answers(bodies)["ci state"][SHA][0])

    def test_a_newer_state_that_arrives_during_a_write_does_not_change_its_outcome(self):
        for fault, settled in ((None, "written"), (OSError("down"), "written"),
                               (gi.EpisodeRefused("shape"), "quarantined")):
            for event, pair in self.PAIRS.items():
                older, newer = pair()

                def play():
                    self.receive("older", older)
                    self.store.faults = [fault]
                    self.store.during = lambda: self.receive("newer", newer)
                    self.drain()
                    self.drain(NOW + 5000)
                    self.assertEqual({"older": settled, "newer": "written"}, self.states())

                with self.subTest(event=event, fault=fault):
                    self.compare(play)

    def test_the_first_creation_time_of_a_merged_run_still_counts(self):
        """A run held for approval gets a later creation time. It must not look provably clean."""
        created = NOW - 21 * DAY  # before the first delivery of this spool

        def play():
            self.receive("push", PUSH)
            self.receive("pass", check("CR_1", run=1))
            self.drain()  # judged once: the history of this spool is known from here on
            self.receive("asked", workflow(1, created))
            self.receive("done", workflow(1, NOW, "success"))
            self.receive("pass-2", check("CR_2", at=NOW + 5, run=1))
            self.assertNotIn("skipped", self.drain(NOW + 10))

        self.compare(play)


class Receiver(unittest.TestCase):
    SECRET = b"receive-merge"

    def serve(self, spool, **options):
        self.log, self.metrics = io.StringIO(), gi.Metrics(self.path)
        server = gi.LimitedServer(("127.0.0.1", 0), gi.make_handler(
            spool, self.SECRET, {REPO}, "/h", threading.Event(), metrics=self.metrics, **options))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "ingress.prom"

    def play(self, **options):
        """Post one history; return the answers, the states and the metrics file."""
        spool = gi.Spool(":memory:")
        self.addCleanup(spool.conn.close)
        port, replies = self.serve(spool, **options), []
        posts = [(f"{i:08x}-0000-4000-8000-000000000000", body) for i, body in enumerate(
            (workflow(1), workflow(1, NOW, "success"), PUSH, workflow(2), workflow(2, NOW, "failure")))]
        with contextlib.redirect_stderr(self.log):
            for name, body in [*posts, posts[0]]:
                raw = json.dumps(body).encode()
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("POST", "/h", raw, {
                    "X-GitHub-Event": event_of(body), "X-GitHub-Delivery": name, "Content-Type": "application/json",
                    "X-Hub-Signature-256": "sha256=" + hmac.new(self.SECRET, raw, hashlib.sha256).hexdigest()})
                reply = conn.getresponse()
                replies.append((reply.status, reply.read()))
                conn.close()
        rows = spool.conn.execute("SELECT id,event,body,state,attempts,next_at,reason FROM deliveries "
                                  "ORDER BY id").fetchall()
        return replies, rows, self.path.read_text(), self.log.getvalue()

    def test_off_by_default(self):
        with patch.object(gi.Spool, "_merge", side_effect=AssertionError("must not run")):
            _, rows, metrics, log = self.play()
        self.assertEqual([("pending", None)] * 5, [(r[3], r[6]) for r in rows])
        self.assertNotIn("merged", metrics + log)

    def test_github_gets_the_same_answers_and_each_merge_is_recorded(self):
        off, on = self.play(), self.play(merge_superseded=True)
        self.assertEqual(off[0], on[0])
        self.assertEqual([202] * 5 + [409], [status for status, _ in on[0]])
        self.assertEqual(["superseded", "pending", "pending", "pending", "pending"], [r[3] for r in on[1]])
        self.assertEqual([r[:3] for r in off[1]], [r[:3] for r in on[1]])
        self.assertIn('camayoc_github_ingress_merged_total{event="workflow_run"} 1\n', on[2])
        self.assertIn("github-ingress merged rule=superseded_run_state event=workflow_run "
                      f"delivery={on[1][0][0]}\n", on[3])

    def test_the_option_is_off_unless_named(self):
        seen = []

        def stop(*args, **kwargs):
            seen.append(kwargs["merge_superseded"])
            raise KeyboardInterrupt

        for extra in ([], ["--merge-superseded"]):
            with patch.object(gi, "make_handler", stop), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(KeyboardInterrupt):
                gi.main(["serve", "--no-drain", "--spool", ":memory:", "--secret-file", "/dev/null",
                         "--repo", REPO, "--actor", "t", *extra])
        self.assertEqual([False, True], seen)


if __name__ == "__main__":
    unittest.main()
