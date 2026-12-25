"""Run the hold-gate workflow's own shell step against a stub `gh`.

The step is extracted from .github/workflows/hold-gate.yml verbatim, so these
cases exercise the exact script CI runs: red while any PR in scope carries the
hold label, green otherwise, and labels read live rather than from the payload.
"""
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/hold-gate.yml"

# The stub answers the three endpoints the step calls, from a JSON fixture. A
# GraphQL or compare call is answered by running the step's own --jq filter
# through the real jq over the fixture's response, so the filter itself is under
# test.
STUB = r"""#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
assert args[0] == "api", args
path = args[1]
fixture = json.load(open(os.environ["HOLD_GATE_FIXTURE"]))
with open(os.environ["HOLD_GATE_CALLS"], "a") as log:
    log.write(path + "\n")
if path == "graphql":
    if "graphql_fail" in fixture:
        sys.exit(fixture["graphql_fail"])
    fields = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("query="))
    after = fields.pop("after", "")
    assert fields == {"owner": "o", "name": "r", "branch": "main"}, fields
    # "graphql" is one response, or {"pages": {cursor: response}} where the
    # first page is keyed by "".
    answer = fixture["graphql"]
    # A list holds one answer per call; the last one repeats. None fails the call.
    if isinstance(answer, list):
        call = open(os.environ["HOLD_GATE_CALLS"]).read().split().count("graphql")
        answer = answer[min(call, len(answer)) - 1]
        if answer is None:
            sys.exit("502 Bad Gateway")
    if isinstance(answer, dict) and "pages" in answer:
        if after not in answer["pages"]:
            sys.exit("unknown cursor " + after)
        answer = answer["pages"][after]
    elif after:
        sys.exit("unexpected cursor " + after)
    jq = args[args.index("--jq") + 1]
    out = subprocess.run(["jq", "-r", jq], input=json.dumps(answer),
                         capture_output=True, text=True)
    sys.stdout.write(out.stdout)
    sys.exit(out.returncode)
elif "/compare/" in path:
    assert path == "repos/o/r/compare/" + os.environ["QUEUE_BASE"] + "..." + os.environ["QUEUE_HEAD"], path
    if "compare_fail" in fixture:
        sys.exit(fixture["compare_fail"])
    # A list holds one answer per call, as for the queue.
    answer = fixture["compare"]
    if isinstance(answer, list):
        call = open(os.environ["HOLD_GATE_CALLS"]).read().split().count(path)
        answer = answer[min(call, len(answer)) - 1]
        if answer is None:
            sys.exit("502 Bad Gateway")
    jq = args[args.index("--jq") + 1]
    out = subprocess.run(["jq", "-r", jq], input=json.dumps(answer),
                         capture_output=True, text=True)
    sys.stdout.write(out.stdout)
    sys.exit(out.returncode)
elif path.endswith("/labels"):
    number = path.split("/")[-2]
    if number not in fixture["labels"]:
        sys.exit("404 Not Found")
    names = fixture["labels"][number]
    # {"fail_first": n, "labels": [...]}: n failed calls, which print one label
    # of an unfinished page, then the labels.
    if isinstance(names, dict):
        if open(os.environ["HOLD_GATE_CALLS"]).read().split().count(path) <= names["fail_first"]:
            print("bug")
            sys.exit("502 Bad Gateway")
        names = names["labels"]
    for name in names:
        print(name)
else:
    sys.exit("unexpected endpoint " + path)
"""

HEAD = "b" * 40
BASE = "0" * 40
COMPARE = f"repos/o/r/compare/{BASE}...{HEAD}"


def queue(*entries, total=None, next_cursor=None):
    """A mergeQueue GraphQL page: entries are (position, head oid or None, PR)."""
    nodes = [{"position": pos, "headCommit": None if oid is None else {"oid": oid},
              "pullRequest": {"number": pr}}
             for pos, oid, pr in entries]
    count = len(nodes) if total is None else total
    return {"data": {"repository": {"mergeQueue": {"entries": {
        "totalCount": count,
        "pageInfo": {"hasNextPage": next_cursor is not None, "endCursor": next_cursor},
        "nodes": nodes}}}}}


def long_queue(size, mine, built=5):
    """A queue of `size` entries, PRs 1000+position. Only the first `built`
    entries have been built into groups and carry a head commit; `mine` is the
    position whose head is HEAD. Served as pages of 100."""
    entries = []
    for pos in range(1, size + 1):
        if pos == mine:
            oid = HEAD
        elif pos <= built:
            oid = f"{pos:040x}"
        else:
            oid = None
        entries.append((pos, oid, 1000 + pos))
    pages, cursor = {}, ""
    for start in range(0, size, 100):
        chunk = entries[start:start + 100]
        nxt = f"c{start + 100}==" if start + 100 < size else None
        pages[cursor] = queue(*chunk, total=size, next_cursor=nxt)
        cursor = nxt
    return {"pages": pages}


def compare(*chain, behind=0, total=None, extra=()):
    """A compare response for BASE...HEAD whose first-parent chain runs from
    the first commit given (the group's head) down to BASE."""
    commits = [{"sha": sha, "parents": [{"sha": parent}]}
               for sha, parent in zip(chain, list(chain[1:]) + [BASE])]
    commits = list(reversed(commits)) + list(extra)
    return {"behind_by": behind, "commits": commits,
            "total_commits": len(commits) if total is None else total}


def built(mine):
    """The heads long_queue gives the entries at and ahead of `mine`, newest first."""
    return [HEAD] + [f"{pos:040x}" for pos in range(mine - 1, 0, -1)]


def group(pr):
    return {"EVENT": "merge_group", "QUEUE_REF": f"refs/heads/gh-readonly-queue/main/pr-{pr}-ffff",
            "QUEUE_BASE_REF": "refs/heads/main", "QUEUE_HEAD": HEAD,
            "QUEUE_BASE": BASE}


def step_script():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"]["hold-gate"]["steps"]
    (step,) = [s for s in steps if "run" in s]
    return step["run"], step["env"]


class HoldGate(unittest.TestCase):
    def run_gate(self, env, labels, graphql=None, graphql_fail=None, cmp=None,
                 compare_fail=None):
        script, declared = step_script()
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            gh = tmp / "gh"
            gh.write_text(STUB)
            gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
            pause = tmp / "sleep"
            pause.write_text('#!/bin/sh\necho "sleep-$1" >> "$HOLD_GATE_CALLS"\n')
            pause.chmod(pause.stat().st_mode | stat.S_IXUSR)
            fixture = tmp / "fixture.json"
            data = {"labels": labels, "graphql": graphql,
                    "compare": compare(HEAD) if cmp is None else cmp}
            if compare_fail is not None:
                data["compare_fail"] = compare_fail
            if graphql_fail is not None:
                data["graphql_fail"] = graphql_fail
            fixture.write_text(json.dumps(data))
            calls = tmp / "calls"
            calls.touch()
            full = {"PATH": f"{tmp}:{os.environ['PATH']}", "HOLD_GATE_FIXTURE": str(fixture),
                    "HOLD_GATE_CALLS": str(calls), "REPO": "o/r",
                    "HOLD_LABEL": declared["HOLD_LABEL"], "PR_NUMBER": "",
                    "QUEUE_REF": "", "QUEUE_BASE_REF": "", "QUEUE_HEAD": "",
                    "QUEUE_BASE": ""}
            full.update(env)
            result = subprocess.run(["bash", "-c", script], env=full,
                                    capture_output=True, text=True, check=False)
            return result, calls.read_text().split()

    def test_declares_label_triggers_and_merge_group(self):
        workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
        events = workflow["on"]
        self.assertTrue({"labeled", "unlabeled", "opened", "synchronize", "reopened"}
                        <= set(events["pull_request"]["types"]))
        self.assertIn("merge_group", events)
        self.assertEqual(workflow["permissions"], {"contents": "read", "pull-requests": "read"})
        job = workflow["jobs"]["hold-gate"]
        self.assertEqual(job["name"], "hold-gate")
        self.assertNotIn("permissions", job)
        # No action runs, so nothing needs a commit pin, and no runner-budget
        # concurrency block was carried over from the source repository.
        self.assertEqual([s for s in job["steps"] if "uses" in s], [])
        self.assertNotIn("concurrency", job)
        env = step_script()[1]
        self.assertEqual(env["HOLD_LABEL"], "hold")
        self.assertEqual(env["QUEUE_BASE_REF"], "${{ github.event.merge_group.base_ref }}")
        self.assertEqual(env["QUEUE_HEAD"], "${{ github.event.merge_group.head_sha }}")
        self.assertEqual(env["QUEUE_BASE"], "${{ github.event.merge_group.base_sha }}")

    def test_held_pr_fails(self):
        result, calls = self.run_gate({"EVENT": "pull_request", "PR_NUMBER": "7"},
                                      {"7": ["bug", "hold"]})
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("#7 carries the 'hold' label", result.stdout)
        self.assertEqual(calls, ["repos/o/r/issues/7/labels"])

    def test_unheld_pr_passes(self):
        result, _ = self.run_gate({"EVENT": "pull_request", "PR_NUMBER": "7"},
                                  {"7": ["bug", "on-hold", "holdout"]})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS", result.stdout)

    def test_merge_group_reads_current_labels_of_ref_pr(self):
        q = queue((1, HEAD, 1561))
        result, calls = self.run_gate(group(1561), {"1561": ["hold"]}, q)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(calls, ["graphql", COMPARE, "repos/o/r/issues/1561/labels"])
        result, _ = self.run_gate(group(1561), {"1561": []}, q)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS", result.stdout)

    def test_batched_group_fails_when_an_entry_ahead_is_held(self):
        # Held #19 sits ahead of unheld #20; nothing about #19 depends on a
        # commit subject naming it (a merge commit or custom squash need not).
        q = queue((1, "a" * 40, 19), (2, HEAD, 20), (3, "c" * 40, 21))
        result, calls = self.run_gate(group(20), {"19": ["hold"], "20": [], "21": ["hold"]}, q,
                                      cmp=compare(HEAD, "a" * 40))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("#19 carries", result.stdout)
        self.assertNotIn("PASS", result.stdout)
        self.assertNotIn("repos/o/r/issues/21/labels", calls)

    def test_entries_behind_the_group_do_not_block_it(self):
        q = queue((1, "a" * 40, 19), (2, HEAD, 20), (3, "c" * 40, 21))
        result, calls = self.run_gate(group(20), {"19": [], "20": [], "21": ["hold"]}, q,
                                      cmp=compare(HEAD, "a" * 40))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, ["graphql", COMPARE, "repos/o/r/issues/19/labels",
                                 "repos/o/r/issues/20/labels"])

    def test_entry_ahead_outside_the_group_does_not_decide_it(self):
        # A group can be built on main alone while other entries are listed
        # ahead of it. Nothing of them is in its commits, built or not.
        for oid in (None, "a" * 40):
            with self.subTest(head=oid):
                result, calls = self.run_gate(group(20), {"19": ["hold"], "20": []},
                                              queue((1, oid, 19), (2, HEAD, 20)))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("repos/o/r/issues/19/labels", calls)

    def test_member_listed_behind_the_group_is_still_checked(self):
        # Positions do not name members: the commits do.
        q = queue((1, HEAD, 20), (2, "a" * 40, 19))
        result, _ = self.run_gate(group(20), {"19": ["hold"], "20": []}, q,
                                  cmp=compare(HEAD, "a" * 40))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("#19 carries", result.stdout)

    def test_group_commit_no_entry_claims_fails_closed(self):
        result, calls = self.run_gate(group(20), {"19": [], "20": []},
                                      queue((1, None, 19), (2, HEAD, 20)),
                                      cmp=compare(HEAD, "a" * 40))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("not the head of a single queue entry", result.stdout)
        self.assertFalse([c for c in calls if c.endswith("/labels")])

    def test_merge_commit_members_are_walked_by_first_parent(self):
        # A merge commit's second parent carries the PR's own commits. They are
        # in the comparison but are no entry's head and are not members.
        side = {"sha": "d" * 40, "parents": [{"sha": BASE}]}
        q = queue((1, "a" * 40, 19), (2, HEAD, 20))
        for labels, code in (([], 0), (["hold"], 1)):
            with self.subTest(labels=labels):
                result, _ = self.run_gate(group(20), {"19": labels, "20": []}, q,
                                          cmp=compare(HEAD, "a" * 40, extra=[side]))
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)

    def test_unreadable_or_incomplete_comparison_fails_closed(self):
        cases = {
            "read failure": dict(compare_fail="502 Bad Gateway"),
            "group behind its base": dict(cmp=compare(HEAD, behind=1)),
            "truncated commit list": dict(cmp=compare(HEAD, total=2)),
            "over one page": dict(cmp=compare(HEAD, total=251)),
            "chain misses the base": dict(cmp={"behind_by": 0, "total_commits": 1, "commits": [
                {"sha": HEAD, "parents": [{"sha": "e" * 40}]}]}),
            "root commit": dict(cmp={"behind_by": 0, "total_commits": 1, "commits": [
                {"sha": HEAD, "parents": []}]}),
        }
        for name, kwargs in cases.items():
            with self.subTest(name):
                result, calls = self.run_gate(group(20), {"20": []}, queue((1, HEAD, 20)), **kwargs)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertNotIn("PASS", result.stdout)
                self.assertNotIn("repos/o/r/issues/20/labels", calls)

    def test_invalid_group_base_fails_closed(self):
        for base in ("", "main", HEAD):
            with self.subTest(base=base):
                result, _ = self.run_gate(dict(group(20), QUEUE_BASE=base), {"20": []},
                                          queue((1, HEAD, 20)))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("Invalid merge group base", result.stdout)

    def test_queue_read_failure_fails_closed_even_if_ref_pr_unheld(self):
        result, calls = self.run_gate(group(20), {"19": ["hold"], "20": []},
                                      graphql_fail="502 Bad Gateway")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Cannot read the merge queue", result.stdout)
        self.assertNotIn("PASS", result.stdout)
        self.assertNotIn("repos/o/r/issues/20/labels", calls)

    def test_queue_that_changes_during_the_read_is_read_again(self):
        good = queue((1, HEAD, 20))
        # The page holds fewer entries than its own total, or the call fails.
        for name, first in (("short page", queue((1, HEAD, 20), total=2)), ("no answer", None)):
            for labels, code in (([], 0), (["hold"], 1)):
                with self.subTest(name, labels=labels):
                    result, calls = self.run_gate(group(20), {"20": labels}, [first, first, good])
                    self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                    self.assertEqual(calls, ["graphql", "sleep-2", "graphql", "sleep-4", "graphql",
                                             COMPARE, "repos/o/r/issues/20/labels"])

    def test_an_entry_of_an_abandoned_read_does_not_count(self):
        # The first read still lists #19 with this head. Only the second counts.
        result, calls = self.run_gate(group(20), {"19": ["hold"], "20": []},
                                      [queue((1, HEAD, 19), total=2), queue((1, HEAD, 20))])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("repos/o/r/issues/19/labels", calls)

    def test_a_read_abandoned_on_page_two_starts_again_at_page_one(self):
        # HEAD is on page 1, so a second read that kept the cursor would miss it.
        good = long_queue(150, mine=1)
        broken = long_queue(150, mine=1)
        broken["pages"]["c100=="] = queue((101, None, 1101), total=151)
        labels = {str(1000 + pos): [] for pos in range(1, 151)}
        for first in ([], ["hold"]):
            with self.subTest(labels=first):
                labels["1001"] = first
                result, calls = self.run_gate(group(1001), labels, [broken, broken, good])
                self.assertEqual(result.returncode, 1 if first else 0, result.stdout + result.stderr)
                self.assertEqual(calls, ["graphql", "graphql", "sleep-2", "graphql", "graphql",
                                         COMPARE, "repos/o/r/issues/1001/labels"])

    def test_queue_that_does_not_list_the_group_yet_is_read_again(self):
        late = queue((1, None, 20))
        for labels, code in (([], 0), (["hold"], 1)):
            with self.subTest(labels=labels):
                result, calls = self.run_gate(group(20), {"20": labels}, [late, queue((1, HEAD, 20))])
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertEqual(calls, ["graphql", "sleep-2", "graphql", COMPARE,
                                         "repos/o/r/issues/20/labels"])

    def test_comparison_that_fails_once_is_read_again(self):
        for name, first in (("no answer", None), ("short list", compare(HEAD, total=2))):
            for labels, code in (([], 0), (["hold"], 1)):
                with self.subTest(name, labels=labels):
                    result, calls = self.run_gate(group(20), {"20": labels}, queue((1, HEAD, 20)),
                                                  cmp=[first, compare(HEAD)])
                    self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                    self.assertEqual(calls, ["graphql", COMPARE, "sleep-2", COMPARE,
                                             "repos/o/r/issues/20/labels"])

    def test_labels_that_fail_once_are_read_again(self):
        path = "repos/o/r/issues/7/labels"
        for labels, code in (([], 0), (["hold"], 1)):
            with self.subTest(labels=labels):
                result, calls = self.run_gate({"EVENT": "pull_request", "PR_NUMBER": "7"},
                                              {"7": {"fail_first": 2, "labels": labels}})
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertEqual(calls, [path, "sleep-2", path, "sleep-4", path])

    def test_reads_that_never_answer_fail_closed_after_five_calls(self):
        labels = "repos/o/r/issues/20/labels"
        pauses = ["sleep-2", "sleep-4", "sleep-8", "sleep-16"]
        good = queue((1, HEAD, 20))
        cases = {
            "Cannot compare the merge group": (COMPARE, dict(compare_fail="502"), good, {"20": []}),
            "Cannot read the labels of #20": (labels, {}, good, {}),
            "No single queue entry has head": ("graphql", {}, queue((1, None, 20)), {"20": []}),
        }
        for message, (path, kwargs, q, names) in cases.items():
            with self.subTest(message):
                result, calls = self.run_gate(group(20), names, q, **kwargs)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("::error::" + message, result.stdout)
                self.assertNotIn("PASS", result.stdout)
                self.assertEqual(calls.count(path), 5)
                self.assertEqual([c for c in calls if c.startswith("sleep-")], pauses)
                self.assertEqual(calls[-1], path)

    def test_queue_that_never_answers_completely_fails_closed_after_five_reads(self):
        result, calls = self.run_gate(group(20), {"20": []}, queue((1, HEAD, 20), total=2))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("::error::The merge queue for 'main' answered incompletely", result.stdout)
        self.assertNotIn("PASS", result.stdout)
        self.assertEqual(calls, ["graphql", "sleep-2", "graphql", "sleep-4", "graphql",
                                 "sleep-8", "graphql", "sleep-16", "graphql"])

    def test_long_queue_with_unbuilt_entries_passes_when_none_held(self):
        # A 44-entry queue: entries behind the building groups have no head
        # commit yet. That is complete, not a gap.
        q = long_queue(44, mine=3)
        labels = {str(1000 + pos): [] for pos in range(1, 45)}
        result, calls = self.run_gate(group(1003), labels, q, cmp=compare(*built(3)))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS", result.stdout)
        self.assertEqual(calls, ["graphql", COMPARE] + [f"repos/o/r/issues/{1000 + p}/labels"
                                                        for p in (1, 2, 3)])

    def test_long_queue_held_member_in_group_fails(self):
        q = long_queue(44, mine=3)
        labels = {str(1000 + pos): [] for pos in range(1, 45)}
        labels["1002"] = ["hold"]
        result, _ = self.run_gate(group(1003), labels, q, cmp=compare(*built(3)))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("#1002 carries", result.stdout)
        self.assertNotIn("PASS", result.stdout)

    def test_long_queue_held_pr_outside_group_does_not_fail_it(self):
        q = long_queue(44, mine=3)
        labels = {str(1000 + pos): [] for pos in range(1, 45)}
        labels["1040"] = ["hold"]
        labels["1004"] = ["hold"]
        result, calls = self.run_gate(group(1003), labels, q, cmp=compare(*built(3)))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("repos/o/r/issues/1040/labels", calls)

    def test_queue_over_one_page_is_read_in_full(self):
        q = long_queue(230, mine=150, built=200)
        labels = {str(1000 + pos): [] for pos in range(1, 231)}
        result, calls = self.run_gate(group(1150), labels, q, cmp=compare(*built(150)))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls.count("graphql"), 3)
        labels["1120"] = ["hold"]
        result, _ = self.run_gate(group(1150), labels, q, cmp=compare(*built(150)))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("#1120 carries", result.stdout)

    def test_incomplete_queue_answer_fails_closed(self):
        two_pages = long_queue(150, mine=1)
        missing_page = {"pages": {"": two_pages["pages"][""]}}
        drifting = long_queue(150, mine=1)
        drifting["pages"]["c100=="]["data"]["repository"]["mergeQueue"]["entries"][
            "totalCount"] = 151
        looping = {"pages": {"": queue((1, HEAD, 20), total=2, next_cursor="c1"),
                             "c1": queue((2, None, 21), total=2, next_cursor="c1")}}
        cases = {
            "truncated page": queue((1, HEAD, 20), total=2),
            "page says more but no cursor": queue((1, HEAD, 20), total=101),
            "next page missing": missing_page,
            "total changes between pages": drifting,
            "cursor repeats": looping,
            "duplicate position": queue((1, "a" * 40, 19), (1, HEAD, 20)),
            "no page info": {"data": {"repository": {"mergeQueue": {"entries": {
                "totalCount": 1, "nodes": [{"position": 1, "headCommit": {"oid": HEAD},
                                            "pullRequest": {"number": 20}}]}}}}},
            "entry without a PR": {"data": {"repository": {"mergeQueue": {"entries": {
                "totalCount": 1, "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [{"position": 1, "headCommit": {"oid": HEAD},
                           "pullRequest": None}]}}}}},
            "no queue": {"data": {"repository": {"mergeQueue": None}}},
        }
        for name, q in cases.items():
            with self.subTest(name):
                result, _ = self.run_gate(group(20), {"20": []}, q)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertNotIn("PASS", result.stdout)

    def test_group_missing_from_queue_fails_closed(self):
        result, _ = self.run_gate(group(20), {"20": []}, queue((1, "a" * 40, 19)))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("No single queue entry", result.stdout)

    def test_queue_entry_must_match_the_ref_pr(self):
        result, _ = self.run_gate(group(20), {"20": [], "22": []}, queue((1, HEAD, 22)))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("but the ref names #20", result.stdout)

    def test_unresolvable_queue_ref_fails_closed(self):
        result, _ = self.run_gate({"EVENT": "merge_group", "QUEUE_REF": "refs/heads/main",
                                   "QUEUE_BASE_REF": "refs/heads/main", "QUEUE_HEAD": HEAD}, {})
        self.assertEqual(result.returncode, 1)
        self.assertIn("Cannot resolve the PR", result.stdout)

    def test_label_api_failure_fails_closed(self):
        result, _ = self.run_gate({"EVENT": "pull_request", "PR_NUMBER": "9"}, {})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("PASS", result.stdout)


if __name__ == "__main__":
    unittest.main()
