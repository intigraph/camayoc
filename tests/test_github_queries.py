"""Exercise the installed GitHub manifests through an isolated Quipu /ask."""
import json
import shutil
import unittest

from quipu_bin_guard import QUIPU_GITHUB_SERVER, _guard
from test_memory_write_safe_profiles import A, ROOT, lab

SERVER = QUIPU_GITHUB_SERVER or shutil.which("quipu-server")
GRAPH = "https://camayoc.local/operational/github"
EARLY = "2026-01-01T00:00:00Z"
LATE = "2026-01-02T00:00:00Z"
DATA = f"""
<urn:r> a:githubPRIndexReady true ; a:githubOpenPRSlot <urn:z> .
<urn:z> a:githubOpenPR <urn:p> ; a:githubOpenNumber 1 ;
 a:githubOpenKind "pull_request.opened" ; a:githubOpenAt "{LATE}" ;
 a:githubOpenHead "new" ; a:githubOpenDraft false .
<urn:r> a:githubFullName "org/repo" .
<urn:p> a a:GitHubPullRequest ; a:inGitHubRepository <urn:r> ; a:githubNumber 1 .
<urn:z> a:aboutGitHubEntity <urn:p> ; a:githubEventKind "pull_request.opened" ;
 a:occurredAt "{LATE}" ; a:githubState "open" ; a:commitSha "new" ;
 a:githubDraft false ; a:githubActorLogin "Alice" .
<urn:b> a:aboutGitHubEntity <urn:p> ; a:githubEventKind "pull_request.closed" ;
 a:occurredAt "2026-01-02T01:00:00+01:00" ; a:githubState "closed" .
<urn:i> a a:GitHubIssue .
<urn:c> a:onGitHubThread <urn:i> .
<urn:m> a:aboutGitHubEntity <urn:c> ; a:githubMentions "alice" ; a:occurredAt "{EARLY}" .
<urn:build> a:githubName "build" .
<urn:test> a:githubName "test" .
"""


def run_event(key, workflow, at, branch="main"):
    return f"""<urn:{key}> a:githubEventKind "workflow_run.completed" ;
 a:inGitHubRepository <urn:r> ; a:aboutGitHubEntity <urn:{workflow}> ;
 a:githubBaseRef "{branch}" ; a:githubConclusion "success" ;
 a:commitSha "{key}" ; a:occurredAt "{at}" ."""


DATA += run_event("old", "build", EARLY) + run_event("latest", "build", LATE)
DATA += run_event("first", "test", EARLY) + run_event("other", "test", LATE, "dev")

CASES = {
    "pr_current_state_v2": ({"pr": "urn:p"}, "kind at state merged head draft baseSha mergeable mergeableState",
                         [dict(kind="pull_request.opened", at=LATE, state="open", head="new", draft=False)]),
    # Legacy ordering compares timestamp strings, even for equal instants.
    "pr_current_state": ({"repo": "org/repo", "number": "1"},
                         "pr kind at state merged head draft baseSha mergeable mergeableState",
                         [dict(pr="urn:p", kind="pull_request.closed",
                               at="2026-01-02T01:00:00+01:00", state="closed")]),
    "open_pr_states": ({"repo": "urn:r"}, "pr number at kind head draft",
                       [dict(pr="urn:p", number=1, at=LATE, kind="pull_request.opened", head="new", draft=False)]),
    "default_branch_ci": ({"repo": "org/repo", "branch": "main"}, "workflow conclusion head at",
                          [dict(workflow="build", conclusion="success", head="latest", at=LATE),
                           dict(workflow="test", conclusion="success", head="first", at=EARLY)]),
    "participating_threads": ({"login": "alice"}, "thread kind last",
                              [dict(thread="urn:p", kind=A+"GitHubPullRequest", last=LATE),
                               dict(thread="urn:i", kind=A+"GitHubIssue", last=EARLY)]),
}


def insert(post, graph, data, *, create=True):
    if graph and create:
        status, msg = post("/graph/create", {"graph": graph})
        if status != 200:
            raise AssertionError(msg)
    if graph:
        data = f"GRAPH <{graph}> {{ {data} }}"
    status, msg = post("/update", dict(actor="fixture", source="fixture",
                                      update=f"PREFIX a: <{A}> INSERT DATA {{ {data} }}"), form=True)
    if status != 200:
        raise AssertionError(msg)


# Allow allocator and query planner variation above the cold fixture peak.
PEAK_BYTES = 512 * 1024


class GitHubQueries(unittest.TestCase):
    def measure(self, post, suffix, params):
        name = "camayoc_github_" + suffix
        with (post.db_path.parent / "server.log").open() as log:
            log.seek(0, 2)
            status, result = post("/ask", {"name": name, "params": params})
            self.assertEqual(200, status, result)
            events = [json.loads(line) for line in log if line.startswith("{")]
        start, = [e for e in events if e.get("event") == "request_start" and e["path"] == "/ask"]
        done, = [e for e in events if e.get("event") == "request_complete" and e["path"] == "/ask"
                 and e["server_process_id"] == start["server_process_id"] and e["request_id"] == start["request_id"]]
        self.assertEqual((200, "response"), (done["status"], done["completion_outcome"]))
        peak = done["request_peak_alloc_bytes"]
        self.assertIs(type(peak), int)
        self.assertGreater(peak, 0)
        self.assertLessEqual(peak, PEAK_BYTES, name)
        print(f"{name} request_peak_alloc_bytes={peak}", flush=True)
        self.assertEqual(name, result["query"])
        self.assertFalse(result["truncated"])
        self.assertEqual(CASES[suffix][1].split(), result["columns"])
        return result["rows"]

    def test_pr_contracts(self):
        for suffix, required in [
            ("pr_current_state", [("repo", "text"), ("number", "text")]),
            ("pr_current_state_v2", [("pr", "iri")]),
        ]:
            name = "camayoc_github_" + suffix
            manifest = json.loads((ROOT / f"queries/{name}.json").read_text())
            self.assertEqual(name, manifest["name"])
            self.assertEqual(
                sorted([(key, kind, True, None) for key, kind in required] +
                       [("githubGraph", "iri", False, GRAPH)]),
                sorted((p["name"], p["type"], p["required"], p.get("default")) for p in manifest["params"]),
            )

    def test_scope_and_peak(self):
        with lab(base_ns=A, server=SERVER) as post:
            for suffix in CASES:
                manifest = json.loads((ROOT / f"queries/camayoc_github_{suffix}.json").read_text())
                self.assertNotRegex(manifest["template"], r"(?i)GRAPH\s+[?$]")
                self.assertEqual(200, post("/queries", manifest)[0])
            insert(post, GRAPH, DATA)
            alternate_time = "2026-01-03T00:00:00Z"
            for size in (0, 16):
                if size:
                    # ROOT and another installation disagree with the selected graph.
                    foreign = DATA.replace(LATE, alternate_time).replace("2026-01-02T01", "2026-01-03T01")
                    insert(post, None, foreign)
                    insert(post, "urn:alternate", foreign)
                    extra = "".join(f"""<urn:x{i}> a:aboutGitHubEntity <urn:q{i}> ;
 a:githubEventKind "pull_request.opened" ; a:githubState "open" ;
 a:githubActorLogin "Bob" ; a:occurredAt "{EARLY}" .
 <urn:q{i}> a a:GitHubPullRequest ; a:inGitHubRepository <urn:other> ; a:githubNumber {i} .
""" for i in range(64))
                    insert(post, GRAPH, extra, create=False)
                for g in range(size):
                    noise = "".join(f"""<urn:noise:{g}:{i}> a:aboutGitHubEntity <urn:p> ;
 a:githubEventKind "pull_request.closed" ; a:githubState "closed" ;
 a:githubActorLogin "Alice" ; a:occurredAt "2027-01-01T00:00:00Z" .""" for i in range(64))
                    insert(post, f"urn:graph:{g}", noise + run_event(f"foreign{g}", "build", "2027-01-01T00:00:00Z"))
                for suffix, (params, _, expected) in CASES.items():
                    with self.subTest(size=size, query=suffix):
                        rows = self.measure(post, suffix, params)
                        self.assertEqual(expected, rows)
            for suffix, (params, _, expected) in CASES.items():
                with self.subTest(graph="alternate", query=suffix):
                    rows = self.measure(post, suffix, dict(params, githubGraph="urn:alternate"))
                    alternate = [{k: v.replace("2026-01-02", "2026-01-03") if k in ("at", "last") else v
                                  for k, v in row.items()}
                                 for row in expected]
                    self.assertEqual(alternate, rows)

    def test_thread_kind_branches_match_the_open_type_pattern(self):
        manifest = json.loads((ROOT / "queries/camayoc_github_participating_threads.json").read_text())
        kinds = ("GitHubPullRequest", "GitHubIssue", "GitHubDiscussion")
        branches = " UNION ".join(
            f"{{ GRAPH <{{githubGraph}}> {{ ?thread a aegis:{kind} . }} BIND(aegis:{kind} AS ?kind) }}"
            for kind in kinds)
        self.assertEqual(1, manifest["template"].count(branches))
        self.assertNotIn("?thread a ?kind", manifest["template"])
        before = manifest["name"] + "_before"
        texts = {
            manifest["name"]: manifest["template"],
            before: manifest["template"].replace(branches, "GRAPH <{githubGraph}> { ?thread a ?kind . }"),
        }
        # One thread of each type, reached through a comment; the pull request
        # and the issue also have activity of their own.
        data = f"""
<urn:pr> a a:GitHubPullRequest . <urn:issue> a a:GitHubIssue . <urn:talk> a a:GitHubDiscussion .
<urn:c1> a a:GitHubComment ; a:onGitHubThread <urn:pr> .
<urn:c2> a a:GitHubComment ; a:onGitHubThread <urn:issue> .
<urn:c3> a a:GitHubComment ; a:onGitHubThread <urn:talk> .
<urn:a1> a a:GitHubActivity ; a:aboutGitHubEntity <urn:pr> ; a:githubActorLogin "Alice" ; a:occurredAt "{EARLY}" .
<urn:a2> a a:GitHubActivity ; a:aboutGitHubEntity <urn:c1> ; a:githubMentions "alice" ;
 a:occurredAt "2026-01-04T00:00:00Z" .
<urn:a3> a a:GitHubActivity ; a:aboutGitHubEntity <urn:issue> ; a:githubActorLogin "alice" ;
 a:occurredAt "2026-01-03T00:00:00Z" .
<urn:a4> a a:GitHubActivity ; a:aboutGitHubEntity <urn:c2> ; a:githubMentions "alice" ; a:occurredAt "{EARLY}" .
<urn:a5> a a:GitHubActivity ; a:aboutGitHubEntity <urn:c3> ; a:githubActorLogin "alice" ; a:occurredAt "{LATE}" .
<urn:a6> a a:GitHubActivity ; a:aboutGitHubEntity <urn:talk> ; a:githubActorLogin "bob" ; a:occurredAt "{LATE}" .
"""
        expected = [dict(thread="urn:pr", kind=A + "GitHubPullRequest", last="2026-01-04T00:00:00Z"),
                    dict(thread="urn:issue", kind=A + "GitHubIssue", last="2026-01-03T00:00:00Z"),
                    dict(thread="urn:talk", kind=A + "GitHubDiscussion", last=LATE)]
        with lab(base_ns=A, server=SERVER) as post:
            for name, template in texts.items():
                self.assertEqual(200, post("/queries", dict(manifest, name=name, template=template))[0])

            def ask(name):
                status, result = post("/ask", {"name": name, "params": {"login": "alice"}})
                self.assertEqual(200, status, result)
                self.assertFalse(result["truncated"])
                return result["rows"]

            insert(post, GRAPH, data)
            for name in texts:
                with self.subTest(query=name):
                    self.assertEqual(expected, ask(name))
            # The intended difference: a type outside the list no longer gives a row.
            insert(post, GRAPH, "<urn:talk> a <urn:ExtraType> .", create=False)
            self.assertEqual(expected, ask(manifest["name"]))
            self.assertCountEqual(expected + [dict(expected[2], kind="urn:ExtraType")], ask(before))


GitHubQueries = _guard(GitHubQueries, SERVER, "QUIPU_GITHUB_SERVER_BIN", "quipu-server")
