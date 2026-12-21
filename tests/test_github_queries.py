"""Exercise the installed GitHub manifests through an isolated Quipu /ask."""
from datetime import datetime
import json
import shutil
import time
import unittest

from quipu_bin_guard import QUIPU_GITHUB_SERVER, _guard
from test_memory_write_safe_profiles import A, ROOT, lab

SERVER = QUIPU_GITHUB_SERVER or shutil.which("quipu-server")
GRAPH = "https://camayoc.local/operational/github"
EARLY = "2026-01-01T00:00:00Z"
LATE = "2026-01-02T00:00:00Z"
DATA = f"""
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
    "pr_current_state": ({"pr": "urn:p"}, "kind at state merged head draft baseSha mergeable mergeableState",
                         [dict(kind="pull_request.opened", at=LATE, state="open", head="new", draft=False)]),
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


def history(closed, hot, opened, edits):
    """Synthetic GitHub history and an independent instant/IRI winner per PR."""
    facts, winners = [], {}

    def event(number, key, kind, at, state, **fields):
        iri = f"urn:activity:{number}:{key}"
        row = dict(pr=f"urn:pr:{number}", number=number, at=at, kind=kind, **fields)
        extra = ""
        for name, predicate in (("head", "commitSha"), ("draft", "githubDraft")):
            if name in fields:
                extra += f" ; a:{predicate} {json.dumps(fields[name])}"
        facts.append(f"""<{iri}> a:aboutGitHubEntity <urn:pr:{number}> ;
 a:githubEventKind "{kind}" ; a:occurredAt "{at}" ; a:githubState "{state}"{extra} .""")
        if kind.startswith("pull_request."):
            rank = datetime.fromisoformat(at.replace("Z", "+00:00")), iri
            if number not in winners or rank > winners[number][0]:
                winners[number] = rank, state, row

    for number in range(1, opened + closed + 1):
        facts.append(f"<urn:pr:{number}> a:inGitHubRepository <urn:r> ; a:githubNumber {number} .")
        event(number, "a", "pull_request.opened", EARLY, "open", head="old", draft=True)
        event(number, "b", "pull_request.closed", "2026-01-02T01:00:00+01:00", "closed")
        if number <= opened:
            # Tie at the same instant, or win by a fraction against a later lexical time.
            at = LATE if number % 2 else "2026-01-02T00:00:00.125Z"
            fields = {} if number % 3 == 0 else dict(head=f"{number:040x}", draft=False)
            event(number, "z", "pull_request.reopened", at, "open", **fields)
        event(number, "noise", "issue_comment.created", "2027-01-01T00:00:00Z", "closed")
    for i in range(hot):
        event(1, f"hot{i}", "pull_request.synchronize", f"2026-01-01T12:00:00.{i:06}Z",
              "open", head=f"{i:040x}", draft=True)
    for number in range(1, opened + closed + 1):
        for i in range(edits):
            event(number, f"edit{i}", "pull_request.synchronize", f"2026-01-01T12:01:{i:02}Z",
                  "open", head=f"{i:040x}", draft=True)
    rows = [row for _, state, row in winners.values() if state == "open"]
    return facts, sorted(rows, key=lambda row: row["number"])


# Allow allocator and query planner variation above the cold fixture peak.
PEAK_BYTES = 512 * 1024


class GitHubQueries(unittest.TestCase):
    def measure(self, post, suffix, params, *, peak_limit=PEAK_BYTES, seconds=None):
        name = "camayoc_github_" + suffix
        with (post.db_path.parent / "server.log").open() as log:
            log.seek(0, 2)
            started = time.perf_counter()
            status, result = post("/ask", {"name": name, "params": params})
            elapsed = time.perf_counter() - started
            self.assertEqual(200, status, result)
            events = [json.loads(line) for line in log if line.startswith("{")]
        start, = [e for e in events if e.get("event") == "request_start" and e["path"] == "/ask"]
        done, = [e for e in events if e.get("event") == "request_complete" and e["path"] == "/ask"
                 and e["server_process_id"] == start["server_process_id"] and e["request_id"] == start["request_id"]]
        self.assertEqual((200, "response"), (done["status"], done["completion_outcome"]))
        peak = done["request_peak_alloc_bytes"]
        self.assertIs(type(peak), int)
        self.assertGreater(peak, 0)
        print(f"{name} wall_ms={elapsed*1000:.2f} rows={result['count']} request_peak_alloc_bytes={peak}", flush=True)
        self.assertLessEqual(peak, peak_limit, name)
        if seconds is not None:
            self.assertLess(elapsed, seconds, name)
        self.assertEqual(name, result["query"])
        self.assertFalse(result["truncated"])
        self.assertEqual(CASES[suffix][1].split(), result["columns"])
        self.assertEqual(len(result["rows"]), result["count"])
        return result["rows"]

    def test_history(self):
        manifest = json.loads((ROOT / "queries/camayoc_github_open_pr_states.json").read_text())
        for closed, hot, opened in [(0, 0, 65), (256, 0, 65), (256, 512, 65), (0, 0, 110)]:
            with self.subTest(closed=closed, hot=hot, opened=opened):
                self.check_history(manifest, closed, hot, opened)

    def check_history(self, manifest, closed, hot, opened=65, edits=0, samples=3, peak_limit=8 << 20):
        """First /ask on a fresh server, then identical warm requests."""
        self.assertNotRegex(manifest["template"], r"(?i)\bLIMIT\b")
        params = dict(repo="urn:r", githubGraph=GRAPH)
        facts, expected = history(closed, hot, opened, edits)
        self.assertEqual(opened, len(expected))
        print(f"closed={closed} hot={hot} opened={opened} edits={edits}", flush=True)
        with lab(base_ns=A, server=SERVER) as post:
            for i in range(0, len(facts), 200):
                insert(post, GRAPH, "\n".join(facts[i:i + 200]), create=i == 0)
            insert(post, GRAPH, DATA.replace("<urn:r>", "<urn:other>"), create=False)
            insert(post, "urn:foreign", '<urn:activity:3:z> a:commitSha "wrong" .')

            def check(rows):
                # Allow runner variation above the measured ~100 ms and 5 MB CI fixture.
                actual = self.measure(post, "open_pr_states", params, peak_limit=peak_limit, seconds=2)
                self.assertEqual(rows, actual)

            limited = dict(manifest, template=manifest["template"] + " LIMIT 101")
            self.assertEqual(200, post("/queries", limited)[0])
            for _ in range(samples):
                check(expected[:101])
            if opened > 101:
                self.assertEqual(200, post("/queries", manifest)[0])
                check(expected)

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
                    alternate = [{k: alternate_time if v == LATE else v for k, v in row.items()}
                                 for row in expected]
                    self.assertEqual(alternate, rows)


GitHubQueries = _guard(GitHubQueries, SERVER, "QUIPU_GITHUB_SERVER_BIN", "quipu-server")
