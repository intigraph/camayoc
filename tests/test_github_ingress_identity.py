"""Results of different runs, workflows and jobs that share a name all reach the writer.

Synthetic spool and fake writers only: no network, no Quipu.
"""
from __future__ import annotations

import copy
import itertools
import json
import unittest

import test_github_ingress_passed_checks as shared
from test_github_ingress_passed_checks import CHECK, NOW, RUN, Store, check, gi, iso, workflow

ACTIONS = gi._ACTIONS_APP_ID


class Bodies(Store):
    def __init__(self, *faults):
        super().__init__(*faults)
        self.nodes = []

    def __call__(self, body):
        super().__call__(body)
        self.nodes += body["nodes"]

    def results(self, event):
        return sorted((n["properties"]["occurredAt"], n["properties"].get("githubConclusion"))
                      for n in self.nodes if n["properties"].get("githubEventKind") == f"{event}.completed")

    def entities(self, cls):
        return {n["name"] for n in self.nodes if n["type"] == cls}


class IdentityCase(unittest.TestCase):
    add, drain = shared.PassedChecks.add, shared.PassedChecks.drain

    def setUp(self):
        shared.PassedChecks.setUp(self)
        self.drain(NOW - 20 * 86400)  # the first delivery of the spool
        self.store = Bodies()


class Coalescing(IdentityCase):
    def test_two_workflows_with_one_check_name_both_arrive_in_either_order(self):
        failed = check("CR_1", "failure", at=NOW, run=101)
        passed = check("CR_2", at=NOW + 60, run=202)
        for app in ({"id": ACTIONS}, None):
            for rows in itertools.permutations((failed, passed)):
                with self.subTest(app=app, first=rows[0]["check_run"]["conclusion"]):
                    self.setUp()
                    for i, body in enumerate(rows):
                        body = copy.deepcopy(body)
                        body["check_run"]["app"] = app
                        self.add(str(i), body, now=NOW + 100 + i)
                    self.assertEqual({"written": 2}, self.drain(NOW + 200))
                    self.assertEqual([(iso(NOW), "failure"), (iso(NOW + 60), "success")],
                                     self.store.results("check_run"))
                    self.assertEqual(2, len(self.store.entities("GitHubCheckRun")))

    def test_a_rerun_emits_the_failure_the_pass_and_the_attempt_that_links_them(self):
        self.add("run-1", workflow(1, conclusion="failure"))
        self.add("job-1", check("CR_1", "failure", at=NOW, run=1))
        second = workflow(1, conclusion="success")
        second["workflow_run"].update(run_attempt=2, run_started_at=iso(NOW + 30), updated_at=iso(NOW + 90))
        self.add("run-2", second)
        self.add("job-2", check("CR_2", at=NOW + 60, run=1))
        self.assertEqual({"written": 4}, self.drain(NOW + 100))
        self.assertEqual(["failure", "success"], [c for _, c in self.store.results("check_run")])
        starts = {n["properties"]["githubRunAttempt"]: n["properties"]["githubRunStartedAt"]
                  for n in self.store.nodes if "githubRunAttempt" in n["properties"]}
        self.assertEqual(iso(NOW + 30), starts[2])
        self.assertEqual(1, len(self.store.entities("GitHubWorkflowRun")))

    def test_a_manual_pass_never_replaces_a_failed_push(self):
        for failed_first in (True, False):
            self.setUp()
            push, manual = workflow(1, conclusion="failure"), workflow(2, NOW, conclusion="success")
            push["workflow_run"]["event"], manual["workflow_run"]["event"] = "push", "workflow_dispatch"
            for i, body in enumerate((push, manual) if failed_first else (manual, push)):
                self.add(str(i), body)
            self.assertEqual({"written": 2}, self.drain())

    def test_every_other_conclusion_is_kept_even_within_one_check(self):
        for conclusion in sorted(gi._CONCLUSIONS - gi._CHECK_PASSED):
            with self.subTest(conclusion=conclusion):
                self.setUp()
                self.add("bad", check("CR_1", conclusion, at=NOW, app={"id": 7}))
                self.add("pass", check("CR_1", at=NOW + 60, app={"id": 7}))
                self.assertEqual({"written": 2}, self.drain(NOW + 100))

    def test_the_pending_state_of_one_attempt_is_still_replaced(self):
        self.add("asked", workflow(1))
        self.add("done", workflow(1, NOW, conclusion="success"))
        self.assertEqual({"superseded": 1, "written": 1}, self.drain())
        self.setUp()
        self.add("done", workflow(1, NOW, conclusion="success"))
        again = workflow(1)
        again["workflow_run"]["run_attempt"] = 2
        self.add("again", again)
        self.assertEqual({"written": 2}, self.drain())

    def test_an_index_built_by_name_is_rebuilt_before_anything_is_dropped(self):
        self.add("bad", check("CR_1", "failure", at=NOW, run=101))
        self.add("pass", check("CR_2", at=NOW + 60, run=202))
        db = self.spool.conn
        db.execute("UPDATE run_config SET scope='indexed by name'")
        db.execute("UPDATE run_index SET dirty=0, identity='same', stamp=id")
        db.execute("INSERT INTO run_groups(identity) VALUES('same')")
        self.assertEqual({"written": 2}, self.drain(NOW + 100))

    def test_a_retried_failure_is_sent_once_more_beside_its_later_pass(self):
        self.add("bad", check("CR_1", "failure", at=NOW, run=101))
        self.assertEqual(1, self.drain(writer=Store(OSError("down")))["retry"])
        self.add("pass", check("CR_2", at=NOW + 60, run=202))
        self.add("pass-again", check("CR_2", at=NOW + 60, run=202))
        result = self.drain(NOW + 5000)
        self.assertEqual(2, result["written"])
        self.assertEqual(2, len(self.store.results("check_run")))

    def test_an_older_job_with_the_same_name_comes_back_with_the_failure(self):
        self.add("run", workflow(1))
        self.add("job-b", check("CR_b", at=NOW - 30, run=1))
        self.assertEqual(1, self.drain()["skipped"])
        self.add("job-a", check("CR_a", "failure", at=NOW, run=1))
        self.assertEqual({"restored": 1, "written": 2}, self.drain(NOW + 10))
        self.assertEqual([(iso(NOW - 30), "success"), (iso(NOW), "failure")], self.store.results("check_run"))


class Fields(unittest.TestCase):
    def props(self, body, kept=True):
        """(entity, activity) properties, through the receiver's redaction."""
        event = "check_run" if "check_run" in body else "workflow_run"
        out, _ = gi.episode_for(event, gi.redact(body) if kept else body, actor="t")
        activity, entity = out["nodes"][:2]
        return entity["properties"], activity["properties"]

    def run_body(self, **change):
        body = copy.deepcopy(RUN)
        body["workflow_run"].update(change)
        return body

    def test_identity_survives_redaction(self):
        pulls = [{"number": n, "title": "private", "base": {"repo": {"id": RUN["repository"]["id"], "name": "x"}}}
                 for n in (180, 9, 177)]
        body = self.run_body(event="pull_request", pull_requests=pulls)
        entity, activity = self.props(body)
        self.assertEqual((RUN["workflow_run"]["workflow_id"], "pull_request"),
                         (entity["githubWorkflowId"], entity["githubRunEvent"]))
        self.assertEqual(RUN["workflow_run"]["created_at"], activity["githubCreatedAt"])
        self.assertEqual(("9,177,180", RUN["workflow_run"]["run_started_at"]),
                         (activity["githubRunPullRequests"], activity["githubRunStartedAt"]))
        self.assertNotIn("private", json.dumps(gi.redact(body)))
        self.assertEqual(gi.redact(body), gi.redact(gi.redact(body)))
        self.assertEqual(ACTIONS, self.props(CHECK)[0]["githubAppId"])

    def test_only_the_activity_differs_between_attempts(self):
        """Seen on GitHub: approving a held run gave its second attempt a new created_at."""
        first, first_activity = self.props(self.run_body(created_at="2026-12-24T00:16:06Z"))
        second, second_activity = self.props(self.run_body(
            created_at="2026-12-24T00:18:18Z", run_attempt=2, run_started_at="2026-12-24T00:18:17Z",
            pull_requests=[{"number": 1, "base": {"repo": {"id": RUN["repository"]["id"]}}}]))
        self.assertEqual(first, second)
        self.assertNotEqual(first_activity["githubCreatedAt"], second_activity["githubCreatedAt"])

    def test_an_unclear_value_is_left_out_and_the_delivery_still_maps(self):
        mine = {"number": 1, "base": {"repo": {"id": RUN["repository"]["id"]}}}
        other = {"number": 2, "base": {"repo": {"id": 1}}}
        for change in (*({"pull_requests": v} for v in (
                           [], None, "x", [other], [mine, other], [mine, {}], [mine, None],
                           [{**mine, "number": True}], [{**mine, "number": 0}], [{**mine, "number": 2**63}])),
                       *({"event": v} for v in (None, "", "Push!", 5, "a" * 65)),
                       *({"run_started_at": v, "created_at": v} for v in (None, "soon", 5))):
            for kept in (True, False):
                with self.subTest(change=change, redacted=kept):
                    if change == {"pull_requests": "x"} and not kept:
                        continue  # never stored
                    entity, activity = self.props(self.run_body(**change), kept)
                    names = {"pull_requests": ["githubRunPullRequests"], "event": ["githubRunEvent"],
                             "created_at": ["githubCreatedAt", "githubRunStartedAt"]}
                    for name in itertools.chain(*(names.get(k, []) for k in change)):
                        self.assertNotIn(name, {**entity, **activity})
        for app in (None, {}, {"id": None}, {"id": True}, {"id": 0}, {"id": 2**63}, "x"):
            body = copy.deepcopy(CHECK)
            body["check_run"]["app"] = app
            self.assertNotIn("githubAppId", self.props(body)[0])
        body = self.run_body()
        del body["workflow_run"]["workflow_id"]
        self.assertNotIn("githubWorkflowId", self.props(body)[0])

    def test_a_row_stored_by_an_older_receiver_still_maps(self):
        body = gi.redact(self.run_body())
        del body["workflow_run"]["event"], body["workflow_run"]["pull_requests"]
        entity, _ = self.props(body)
        self.assertIn("githubWorkflowId", entity)
        self.assertNotIn("githubRunEvent", entity)


if __name__ == "__main__":
    unittest.main()
