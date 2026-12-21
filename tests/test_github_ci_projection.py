"""Offline contract tests for the CI witnesses retained per head."""

import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from pyoxigraph import RdfFormat, Store

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import github_ci_projection as ci

GRAPH = "urn:github"
REPO = "Example/Project"
HEAD = "a" * 40
OTHER = "b" * 40
MAPPING, VERSION = ci.github_ingress.load_mapping()


def event(number, minute, name="build", result="success", *, check=False, attempt=1,
          branch="main", head=HEAD, graph=GRAPH, repo=REPO, **extra):
    kind = "check_run" if check else "workflow_run"
    at = f"2026-01-01T00:{minute:02}:00Z"
    obj = dict(node_id=f"{kind}_{number}", name=name, head_sha=head, created_at=at,
               started_at=at, updated_at=at, conclusion=result, status="completed" if result else "queued",
               html_url=f"https://example.org/{number}/{attempt}")
    if check:
        obj.update(check_suite={"head_branch": branch}, app={"id": 8}, completed_at=at if result else None)
    else:
        obj.update(head_branch=branch, run_attempt=attempt, workflow_id=42)
    obj.update(extra)
    payload = {"repository": {"full_name": repo, "node_id": repo.lower()},
               "action": "completed" if result else ("created" if check else "requested"), kind: obj}
    return ci.delivery(graph, "urn:test:", kind, payload, mapping=MAPPING, mapping_sha=VERSION)


def winners(rows, head=None, branch=None):
    # Reader contract from github_routes.ci_state and default-branch triage.
    entities, names = {}, {}
    for r in rows:
        if (head and r["sha"] != head) or (branch and r["base"] != branch):
            continue
        entities.setdefault(r["e"], []).append(r)
    for group in entities.values():
        r = max(group, key=lambda x: (x["attempt"] or 0, x["ts"], x["a"]))
        names.setdefault((r["etype"], r["name"]), []).append(r)
    return [max(names[k], key=lambda x: (x["ts"], x["a"])) for k in sorted(names)]


def state(rows, required, branch=None):
    checks = winners(rows, HEAD, branch)
    missing = [n for n in required if n not in {r["name"] for r in checks}]
    if not checks:
        return "none", []
    if any(r["status"] == "completed" and r["conclusion"] in
           {"failure", "timed_out", "startup_failure", "cancelled_by_failure"} for r in checks):
        return "red", checks
    if any(r["status"] != "completed" or r["conclusion"] not in
           {"success", "neutral", "skipped"} for r in checks):
        return "pending", checks
    if missing:
        return "pending", missing
    return "green", (checks, max(r["ts"] for r in checks))


def failures(rows):
    return [r for r in winners(rows, branch="main") if r["kind"] == "workflow_run.completed"
            and r["name"] == "build" and r["status"] == "completed"
            and r["conclusion"] in {"failure", "timed_out"}]


def release(rows, tag, pushes):
    heads = {sha for ref, sha in pushes if ref == f"refs/tags/{tag}"}
    return min((r for r in rows if r["sha"] in heads and r["etype"] == "GitHubCheckRun"
                and r["name"] == "assets" and r["status"] == "completed" and r["conclusion"]),
               key=lambda r: (r["ts"], r["a"]), default=None)


class Projection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ci.db"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        ci.initialize(self.db)

    def rows(self):
        return ci.read(self.db, GRAPH, REPO)

    def test_attempt_name_and_branch(self):
        history = []
        self.assertEqual(state([], []), ("none", []))
        for batch, expected in [
            ([event(1, 5, result="failure"), event(2, 1, "lint", check=True)], "red"),
            ([event(1, 4, attempt=2, result=None)], "pending"),
            ([event(1, 6, attempt=2), event(1, 9, result="failure")], "green"),
            ([event(3, 7, result="timed_out", head=OTHER), event(4, 7, check=True)], "green"),
            ([event(5, 8, result="failure", branch="topic")], "red"),
        ]:
            history.extend(batch)
            ci.apply_batch(self.db, reversed(batch))
            actual = self.rows()
            for branch in (None, "main", "topic"):
                self.assertEqual(state(history, ["build", "lint"], branch),
                                 state(actual, ["build", "lint"], branch))
            self.assertEqual(expected, state(actual, ["build", "lint"])[0])
            self.assertEqual(failures(history), failures(actual))
        self.assertEqual(OTHER, failures(actual)[0]["sha"])
        self.assertEqual(("pending", ["missing"]), state(actual, ["missing"], "main"))
        self.assertEqual("https://example.org/1/2", winners(actual, HEAD, "main")[-1]["url"])
        self.assertLess(len(actual), len(history))

    def test_named_release_first_and_isolation(self):
        rows = [event(1, 2, "assets", check=True, branch=None),
                event(1, 4, "assets", check=True, result="failure"),
                event(2, 1, "assets", check=True, head=OTHER),
                event(3, 1, "assets"), event(4, 1, "other", check=True)]
        ci.apply_batch(self.db, rows + [event(5, 0, graph="urn:else"), event(6, 0, repo="other/r")])
        pushes = [("refs/tags/v1", HEAD), ("refs/tags/v2", OTHER)]
        self.assertEqual(rows[0], release(self.rows(), "v1", pushes))
        self.assertIsNone(release(self.rows(), "v3", pushes))
        self.assertEqual(4, len(ci.read(self.db, GRAPH, REPO.lower(), HEAD)))
        self.assertEqual(1, len(ci.read(self.db, "urn:else", REPO)))
        self.assertEqual(1, len(ci.read(self.db, GRAPH, "other/r")))

    def test_stored_query_ties_and_pending_retry(self):
        rows = [event(1, 1), event(1, 3, attempt=2), event(1, 5, attempt=3, result=None),
                event(2, 3, result="failure", head=OTHER), event(3, 4, branch="topic"),
                event(4, 2, "lint")]
        ci.apply_batch(self.db, rows)
        query = json.loads((ROOT / "queries/camayoc_github_default_branch_ci.json").read_text())["template"]
        prefix, _ = query.split("SELECT", 1)
        triples = [f'<urn:r> aegis:githubFullName "{REPO}" .']
        for r in rows:
            triples.append(f"""<{r['e']}> aegis:githubName "{r['name']}" .
                <{r['a']}> aegis:githubEventKind "{r['kind']}" ; aegis:inGitHubRepository <urn:r> ;
                aegis:aboutGitHubEntity <{r['e']}> ; aegis:githubBaseRef "{r['base']}" ;
                aegis:githubConclusion "{r['conclusion']}" ; aegis:commitSha "{r['sha']}" ;
                aegis:occurredAt "{r['at']}"^^<http://www.w3.org/2001/XMLSchema#dateTime> .""")
        store = Store()
        store.load(prefix + "GRAPH <urn:github> {" + "\n".join(triples) + "}", RdfFormat.TRIG)
        query = query.replace("{githubGraph}", GRAPH).replace("{repo}", REPO).replace("{branch}", "main")
        expected = [{k: r[k].value for k in ("workflow", "conclusion", "head", "at")}
                    for r in store.query(query)]
        self.assertEqual(3, len(expected))
        self.assertCountEqual(expected, ci.default_branch_ci(self.rows(), "main"))

    def test_missing_and_ties(self):
        with self.assertRaises(ci.github_ingress.Quarantined):
            event(1, 1, name=None)
        with self.assertRaises(ValueError):
            event(1, 1, attempt=0)
        one = event(1, 1, html_url=None)
        two = event(1, 1, result="failure", updated_at="2026-01-01T01:01:00+01:00")
        self.assertIsNone(one["url"])
        self.assertEqual(one["ts"], two["ts"])
        ci.apply_batch(self.db, [one, two])
        self.assertEqual(max(one["a"], two["a"]), winners(self.rows())[0]["a"])
        self.assertEqual(0, ci.apply_batch(self.db, [two, one, one]).writes)

    def test_windowed_replay(self):
        history = [event(1, 1, "assets", check=True),
                   event(1, 3, "assets", check=True, result="failure"),
                   event(1, 5, "assets", check=True, result="neutral"),
                   event(2, 4, attempt=2), event(2, 6, attempt=1, result="failure")]
        pushes = [("refs/tags/v1", HEAD)]
        for row in reversed(history):
            ci.apply_batch(self.db, [row])
        for r in history:
            expected = [x for x in history if x["at"] >= r["at"]]
            actual = ci.read(self.db, GRAPH, REPO, since=r["at"])
            self.assertEqual(state(expected, ["build"]), state(actual, ["build"]))
            self.assertEqual(release(expected, "v1", pushes), release(actual, "v1", pushes))
        self.assertEqual(0, ci.apply_batch(self.db, history).writes)

    def test_recorded_redacted_deliveries(self):
        for kind in ("workflow_run", "check_run"):
            path = ROOT / "tests/fixtures/github/deliveries" / f"{kind}.completed.json"
            body = ci.github_ingress.redact(json.loads(path.read_text())["body"])
            row = ci.delivery(GRAPH, "urn:test:", kind, body)
            self.assertEqual(body[kind]["html_url"], row["url"])
            self.assertEqual(body[kind].get("updated_at"), row["updated"])
            self.assertEqual(body[kind].get("completed_at") or row["updated"], row["completed"])
            self.assertEqual(body[kind].get("workflow_id"), row["workflow_id"])
            self.assertEqual(row["etype"], "GitHubCheckRun" if kind == "check_run" else "GitHubWorkflowRun")

    def test_interleaved_windows_and_sparse_replay(self):
        history = {}

        def apply(window, writes):
            before = self.db.total_changes
            cost = ci.apply_batch(self.db, window)
            self.assertEqual(writes, cost.writes)
            self.assertEqual(writes, self.db.total_changes - before)
            for row in window:
                history.setdefault(row["sha"], []).append(row)
            expected = [row for sha in sorted(history) for row in ci.compact(history[sha])]
            self.assertEqual(expected, self.rows())
            self.assertEqual(ci.default_branch_ci(expected, "main"),
                             ci.default_branch_ci(self.rows(), "main"))

        for index, count in enumerate((8, 15, 21)):
            with self.subTest(heads=count):
                # Every head gets a workflow and a check with the same name.
                # Later passes add distinct check identities to the same bucket.
                window = [event(index * 50 + i, index + 1, check=i >= count,
                                head=f"{i % count:040x}") for i in range(50)]
                apply(window, 2 * count)
                updates = [event(index * 50 + count + i, index + 10, check=True,
                                 head=f"{i:040x}", result="failure")
                           for i in (0, count - 1)]
                apply(updates, 2)
                apply(list(reversed(window + updates)), 0)

    def test_head_identity_change_rolls_back_other_names(self):
        original = event(1, 1)
        ci.apply_batch(self.db, [original])
        changed = dict(event(2, 2, "other", check=True), repository="urn:changed")
        with self.assertRaisesRegex(ValueError, "repository identity"):
            ci.apply_batch(self.db, [event(3, 3, "first"), changed])
        self.assertEqual([original], self.rows())

    def test_head_witness_parity(self):
        history = [
            event(1, 1, result="failure"),
            event(1, 2, attempt=2, result=None),
            event(1, 3, branch="topic", attempt=3),
            event(2, 4, workflow_id=99),
            event(3, 5, check=True, details_url="https://example.org/detail"),
            event(4, 6, check=True, app={"id": 9}, branch="v1"),
            event(4, 7, "renamed", check=True, app={"id": 9}, branch="v1"),
        ]
        # The reference projection compacts the entire head before windowing.
        for prefix in range(1, len(history) + 1):
            batch = history[:prefix]
            ci.apply_batch(self.db, reversed(batch))
            expected = ci.compact(batch)
            self.assertEqual(expected, self.rows())
            for branch in ("main", "topic", "v1"):
                self.assertEqual(ci.default_branch_ci(batch, branch),
                                 ci.default_branch_ci(self.rows(), branch))
            for row in batch:
                self.assertEqual([r for r in expected if r["at"] >= row["at"]],
                                 ci.read(self.db, GRAPH, REPO, HEAD, since=row["at"]))
        self.assertEqual(0, ci.apply_batch(self.db, history).writes)

    def test_concurrent_writers(self):
        barrier = threading.Barrier(2)

        def write(i):
            with closing(sqlite3.connect(self.path)) as db:
                barrier.wait(timeout=5)
                ci.apply_batch(db, [event(i, i, str(i))])

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(write, [1, 2]))
        self.assertEqual({"1", "2"}, {r["name"] for r in self.rows()})

    def test_abort_then_replay_after_reopen(self):
        batch = [event(1, 1), event(2, 2, head=OTHER)]
        self.db.execute("""CREATE TRIGGER abort_second BEFORE INSERT ON ci_checks_v2
                           WHEN (SELECT count(*) FROM ci_checks_v2) > 0
                           BEGIN SELECT RAISE(ABORT,'injected'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            ci.apply_batch(self.db, batch)
        self.assertEqual([], self.rows())
        self.db.execute("DROP TRIGGER abort_second")
        self.assertEqual(2, ci.apply_batch(self.db, batch).writes)
        with closing(sqlite3.connect(self.path)) as restarted:
            self.assertEqual(0, ci.apply_batch(restarted, batch).writes)

    def test_process_loss_before_commit(self):
        child = """
import json, os, sqlite3, sys
import github_ci_projection as ci
db = sqlite3.connect(sys.argv[1])
db.create_function("crash", 0, lambda: os._exit(23))
db.execute("CREATE TEMP TRIGGER crash_writer AFTER INSERT ON ci_checks_v2 BEGIN SELECT crash(); END")
ci.apply_batch(db, json.load(sys.stdin))
"""
        batch = [event(1, 1), event(2, 2, head=OTHER)]
        result = subprocess.run([sys.executable, "-c", child, str(self.path)], cwd=ROOT / "scripts",
                                input=json.dumps(batch), text=True, timeout=15)
        self.assertEqual(23, result.returncode)
        self.assertEqual([], self.rows())
        self.assertEqual(2, ci.apply_batch(self.db, batch).writes)

    def test_sparse_update_cost_and_retry(self):
        checks = [event(i, 1, f"job-{i}", check=True) for i in range(215)]
        for offset in range(0, len(checks), 50):
            batch = checks[offset:offset + 50]
            self.assertEqual(len(batch), ci.apply_batch(self.db, batch).writes)
        update = event(0, 2, "job-0", check=True, result="failure")
        cost = ci.apply_batch(self.db, [update, update])
        self.assertEqual(1, cost.writes)
        self.assertEqual(len(ci.encode(ci.compact([checks[0], update]))), cost.output_bytes)
        self.assertEqual(ci.compact(checks + [update]), self.rows())
        self.assertEqual(0, ci.apply_batch(self.db, checks + [update]).writes)

    def test_scale(self):
        self.db.execute("PRAGMA journal_mode=WAL")
        row = event(0, 1)
        check = event(1, 2, check=True)

        def synthetic():
            for i in range(38580):
                head = 0 if i < 215 else 1 + (i - 215) % 876
                yield dict(row if (i // 877 + i) % 3 else check, sha=f"{head:040x}",
                           a=f"urn:a:{i}", e=f"urn:e:{i}", name=f"job-{i}")

        cost = ci.apply_batch(self.db, synthetic())
        wal = Path(str(self.path) + "-wal").stat().st_size
        print("CI synthetic", cost, "WAL bytes", wal)
        self.assertEqual((38580, 38580), (cost.events, cost.writes))
        self.assertEqual(215, len(ci.read(self.db, GRAPH, REPO, "0" * 40)))
        self.assertGreater(cost.output_bytes, cost.input_bytes)
        # An additional distinct check per head writes only its own singleton array.
        extra = ci.apply_batch(self.db, (dict(check, sha=f"{i:040x}", name="extra",
                                             a=f"urn:new:{i}", e=f"urn:extra:{i}") for i in range(877)))
        print("CI incremental", extra)
        self.assertEqual(877, extra.writes)
        self.assertEqual(extra.input_bytes + 2 * extra.events, extra.output_bytes)
