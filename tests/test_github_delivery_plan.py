"""Partition synthetic deliveries from the production mapper, entirely offline."""

import sys
import unittest
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import github_ingress as ingress
from github_delivery_plan import Refused, Watch, plan_delivery

BASE = Watch("R_base", "example/widget")
FORK = Watch("R_fork", "other/widget")
WHEN = "2026-01-02T03:04:05Z"


def repo(watch):
    return dict(node_id=watch.node_id, full_name=watch.full_name)


def delivery(base=BASE, head=FORK):
    return dict(repository=repo(base), action="opened", pull_request=dict(
        number=7, node_id="PR_test", created_at=WHEN, state="open",
        base=dict(ref="main", repo=repo(base)),
        head=dict(ref="topic", sha="a" * 40, repo=repo(head) if head else None)))


def mapped(payload):
    return ingress.episode_for("pull_request", payload, actor="example")[0]


class DeliveryPlanTests(unittest.TestCase):
    def setUp(self):
        self.payload = delivery()
        self.body = mapped(self.payload)
        # Independently observe the branch on the fork, including a deletion.
        push = dict(repository=repo(FORK), ref="refs/heads/topic",
                    before="a" * 40, after="0" * 40, deleted=True)
        self.delete = ingress.episode_for("push", push, actor="example", occurred_at=WHEN)[0]
        self.proof = {(n["name"], n["type"]) for n in self.delete["nodes"]
                      if n["type"] in {"GitHubBranch", "GitHubRepository"}}

    def plan(self, **changes):
        args = dict(body=self.body, payload=self.payload, authenticated_id=BASE.node_id,
                    watches=[BASE], admitted_types=self.proof)
        return plan_delivery(**dict(args, **changes))

    def test_fork_is_reference_only_even_when_watched(self):
        original = deepcopy(self.body)
        plan = self.plan()
        self.assertEqual(plan, self.plan(watches=[FORK, BASE]))
        self.assertEqual(self.body, original)
        self.assertEqual(len(original["nodes"]), 6)
        self.assertEqual(plan.fork.activity, original["nodes"][0]["name"])
        self.assertEqual(plan.fork.pull_request, "github.PR_test")
        self.assertEqual(plan.fork.repository, "github.R_fork")
        self.assertEqual(plan.fork.branch, self.delete["nodes"][-1]["name"])
        self.assertEqual(plan.episode["nodes"], original["nodes"][:4])
        self.assertEqual(plan.episode["edges"], [
            e for e in original["edges"] if e["source"] != plan.fork.branch])
        self.assertEqual(plan.episode["name"], original["name"])
        self.assertEqual(plan.episode["graph"], ingress.graph_iri() + "/repo/Ul9iYXNl")
        deletion = self.plan(body=self.delete, payload=dict(repository=repo(FORK)),
                             authenticated_id=FORK.node_id, watches=[BASE, FORK])
        self.assertNotEqual(plan.episode["graph"], deletion.episode["graph"])
        self.assertEqual(deletion.episode["nodes"], self.delete["nodes"])

    def test_existing_local_links_survive_without_foreign_subjects(self):
        link = dict(source=self.body["nodes"][0]["name"], target=self.delete["nodes"][-1]["name"],
                    relation="exampleHead")
        self.body["edges"].append(link)
        self.assertIn(link, self.plan().episode["edges"])

    def test_deleted_head_and_same_repository_preserve_mapper_output(self):
        for head, count in [(None, 4), (BASE, 5)]:
            payload = delivery(head=head)
            body = mapped(payload)
            plan = self.plan(body=body, payload=payload, admitted_types=())
            self.assertIsNone(plan.fork)
            self.assertEqual(len(plan.episode["nodes"]), count)
            self.assertEqual(dict(plan.episode, graph=body["graph"]), body)

    def test_rename_requires_fresh_authorization_and_preserves_identifiers(self):
        renamed = Watch(BASE.node_id, "new/widget")
        payload = delivery(renamed)
        body = mapped(payload)
        with self.assertRaises(Refused):
            self.plan(body=body, payload=payload)
        new = self.plan(body=body, payload=payload, watches=[renamed])
        self.assertEqual(new.episode["graph"], self.plan().episode["graph"])
        self.assertEqual(new.episode["edges"], self.plan().episode["edges"])
        self.assertEqual(new.fork, self.plan().fork)

    def test_opaque_id_is_encoded_directly(self):
        legacy = Watch("R_+/?=", BASE.full_name)
        payload = delivery(legacy, None)
        plan = self.plan(body=mapped(payload), payload=payload,
                         authenticated_id=legacy.node_id, watches=[legacy])
        self.assertEqual(plan.episode["graph"], ingress.graph_iri() + "/repo/Ul8rLz89")

    def test_missing_conflicting_or_ambiguous_identity(self):
        for watches in [[], [FORK], [BASE, BASE], [BASE, Watch("R_other", BASE.full_name)],
                        [BASE, Watch(BASE.node_id, "old/widget")]]:
            with self.assertRaises(Refused):
                self.plan(watches=watches)
        with self.assertRaises(Refused):
            self.plan(authenticated_id=FORK.node_id)
        for side, replacement in [("base", repo(FORK)), ("head", {"id": 2}),
                                  ("head", dict(node_id="R_other", full_name=BASE.full_name))]:
            payload = delivery()
            payload["pull_request"][side]["repo"] = replacement
            with self.assertRaises(Refused):
                self.plan(payload=payload, body=mapped(payload))

    def test_no_partial_result_for_unproven_types(self):
        for proof in [set(), *({pair} for pair in self.proof),
                      {(name, "GitHubIssue") for name, _ in self.proof}]:
            with self.assertRaisesRegex(Refused, "unproven"):
                self.plan(admitted_types=proof)

    def test_foreign_branch_cannot_be_reassigned_to_base(self):
        body = mapped(delivery(head=None))
        branch = self.body["nodes"][-1]
        body["nodes"].append(branch)
        body["edges"].append(dict(source=branch["name"], target="github.R_base",
                                  relation="inGitHubRepository"))
        with self.assertRaisesRegex(Refused, "branch does not belong"):
            self.plan(payload=delivery(head=None), body=body)

    def test_required_thread_must_resolve_to_correct_class(self):
        payload = dict(repository=repo(BASE), action="created",
                       issue=dict(number=7, node_id="I_test"),
                       comment=dict(node_id="C_test", created_at=WHEN))
        body = ingress.episode_for("issue_comment", payload, actor="example")[0]
        self.assertEqual(self.plan(body=body, payload=payload).episode["edges"], body["edges"])
        edge = next(e for e in body["edges"] if e["relation"] == "onGitHubThread")
        edge["target"] = "github.R_base"
        with self.assertRaisesRegex(Refused, "thread class"):
            self.plan(body=body, payload=payload)
        body["edges"].remove(edge)
        with self.assertRaisesRegex(Refused, "missing or unexpected thread"):
            self.plan(body=body, payload=payload)

    def test_missing_repository_or_elided_episode_is_refused(self):
        with self.assertRaises(Refused):
            self.plan(payload={})
        with self.assertRaises(Refused):
            self.plan(body=dict(self.body, nodes=self.body["nodes"][:2]))

    def test_cross_owner_and_ambiguous_mutations_refused(self):
        for source, target in [("github.PR_test", "github.R_fork"),
                               ("github.R_fork", "github.R_base")]:
            body = deepcopy(self.body)
            body["edges"].append(dict(source=source, target=target, relation="inGitHubRepository"))
            with self.assertRaises(Refused):
                self.plan(body=body)
        with self.assertRaises(Refused):
            self.plan(body=dict(self.body, graph="https://example.org/override"))
