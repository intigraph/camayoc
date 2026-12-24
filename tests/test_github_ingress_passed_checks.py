"""Passed GitHub Actions jobs settle without a write, unless a reader could be left red.

Synthetic spool and fake writers only: no network, no Quipu.
"""
from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("github_ingress", ROOT / "scripts/github_ingress.py")
gi = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(gi)

FIXTURES = ROOT / "tests/fixtures/github/deliveries"
CHECK, RUN, PUSH = (json.loads((FIXTURES / f"{name}.json").read_text())["body"]
                    for name in ("check_run.completed", "workflow_run.completed", "push"))
DAY = 86400
NOW = datetime(2026, 12, 20, tzinfo=timezone.utc).timestamp()
BAD = sorted(gi._CONCLUSIONS - {"success", "skipped"})
SHA = "a" * 40


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check(node="CR_1", conclusion="success", at=NOW, run=1, name="test", sha=SHA, **change):
    body = copy.deepcopy(CHECK)
    body["check_run"].update(node_id=node, conclusion=conclusion, completed_at=iso(at), name=name, head_sha=sha,
                             html_url=f"https://github.com/o/r/actions/runs/{run}/job/{abs(hash(node)) % 10**9}")
    for key, value in change.items():
        if value is None:
            body["check_run"].pop(key)
        else:
            body["check_run"][key] = value
    return body


def workflow(run=1, created=NOW - 60, conclusion=None, name="CI", sha=SHA):
    body = copy.deepcopy(RUN)
    body["action"] = "completed" if conclusion else "requested"
    body["workflow_run"].update(id=run, node_id=f"WFR_{run}", created_at=iso(created), updated_at=iso(created),
                                status="completed" if conclusion else "queued", conclusion=conclusion,
                                name=name, head_sha=sha)
    return body


class Store:
    """Accepts batches and remembers which activities it was sent."""

    batch = True

    def __init__(self, *faults):
        self.faults, self.sent, self.requests = list(faults), [], 0

    def __call__(self, body):
        self.requests += 1
        fault = self.faults.pop(0) if self.faults else None
        if fault:
            raise fault
        self.sent += [(p["githubEventKind"], p.get("githubConclusion"), p["occurredAt"])
                      for p in (n["properties"] for n in body["nodes"]) if "githubEventKind" in p]

    def checks(self):
        return sorted((at, conclusion) for kind, conclusion, at in self.sent if kind == "check_run.completed")


class PassedChecks(unittest.TestCase):
    def setUp(self):
        self.spool = gi.Spool(":memory:")
        self.addCleanup(lambda: self.spool.conn.close())
        self.store = Store()
        # History before the first delivery is unknown, so begin well before NOW.
        self.spool.add("first", "ping", {}, now=NOW - 20 * DAY)
        self.log = io.StringIO()

    def add(self, delivery, body, now=NOW):
        event = "check_run" if "check_run" in body else "workflow_run" if "workflow_run" in body else "push"
        return self.spool.add(delivery, event, body, now=now)

    def drain(self, now=NOW, **kwargs):
        with contextlib.redirect_stderr(self.log):
            return gi.drain_once(self.spool, actor="t", writer=kwargs.pop("writer", self.store), now=now, **kwargs)

    def state(self, delivery):
        row = self.spool.conn.execute("SELECT state FROM deliveries WHERE id=?", (delivery,)).fetchone()
        return row and row[0]

    # ---- which passes are skipped

    def test_passes_settle_outside_the_batch_wherever_they_sort(self):
        for order in ("passes first", "pushes first"):
            with self.subTest(order=order):
                self.setUp()
                early, late = (NOW, NOW + 100) if order == "passes first" else (NOW + 100, NOW)
                self.add("run", workflow(), now=NOW - 1)
                for i in range(60):
                    self.add(f"pass-{i}", check(f"CR_{i}", "skipped" if i % 2 else "success", name=f"job {i}"),
                             now=early + i)
                for i in range(48):
                    self.add(f"push-{i}", dict(PUSH, after=f"{i + 1:040x}"), now=late + i)
                self.assertEqual({"skipped": 60, "ignored": 1, "written": 49}, self.drain(NOW + 1000))
                self.assertEqual([], self.store.checks())
                self.assertEqual({"skipped": 60, "ignored": 1, "written": 49}, self.spool.counts())

    def test_each_other_conclusion_is_written_and_protects_its_rerun(self):
        for conclusion in BAD:
            with self.subTest(conclusion=conclusion):
                self.setUp()
                self.add("run", workflow())
                self.add("bad", check("CR_1", conclusion, NOW))
                self.assertEqual(2, self.drain()["written"])
                self.add("pass", check("CR_2", at=NOW + 60))
                self.assertEqual({"written": 1}, self.drain(NOW + 60))
                self.assertEqual([(iso(NOW), conclusion), (iso(NOW + 60), "success")], self.store.checks())

    def test_a_workflow_run_is_always_written(self):
        for run, conclusion in enumerate(sorted(gi._CONCLUSIONS), 1):
            self.add(str(run), workflow(run, conclusion=conclusion, name=conclusion))
        self.assertEqual(len(gi._CONCLUSIONS), self.drain()["written"])

    def test_unproven_passes_are_written(self):
        other_app = {"app": {"id": 1}}
        elsewhere = {"html_url": "https://example.com/build/1"}
        since = NOW - gi.RETAIN_DAYS * DAY
        for why, body, runs in (
                ("another app", check(**other_app), [workflow()]),
                ("no Actions URL", check(**elsewhere), [workflow()]),
                ("neither app nor URL", check(app=None, html_url=None), [workflow()]),
                ("workflow run never seen", check(), []),
                ("a different workflow run", check(), [workflow(2)]),
                ("run began before the record", check(), [workflow(created=since - 60)]),
                ("run without a creation time", check(), [workflow() | {"workflow_run": dict(
                    workflow()["workflow_run"], created_at=None)}])):
            with self.subTest(why=why):
                self.setUp()
                for i, run in enumerate(runs):
                    self.add(f"run-{i}", run)
                self.add("pass", body)
                self.assertNotIn("skipped", self.drain())
                self.assertEqual("written", self.state("pass"))
        self.setUp()
        self.add("run", workflow(created=since + 60))
        self.add("pass", check(app=None))  # rows older than the app ID still name the job
        self.assertEqual(1, self.drain()["skipped"])

    def test_an_unusable_run_id_keeps_the_check_and_other_work_moves_on(self):
        largest = 2**63 - 1
        for run_id in (0, 2**63, 10**19, "9" * 5000, "\u0661"):
            with self.subTest(run_id=str(run_id)[:20]):
                self.setUp()
                self.add("run", workflow())
                self.add("pass", check(run=run_id))
                self.add("bad", check("CR_2", "failure", run=run_id, name="lint"))
                self.add("push", PUSH)
                self.assertEqual({"ignored": 1, "written": 4}, self.drain())
                self.assertEqual({}, self.drain(NOW + 5000))
        self.setUp()
        self.add("run", workflow(largest))
        self.add("pass", check(run=largest))
        self.assertEqual(1, self.drain()["skipped"])

    def test_a_new_spool_knows_nothing_from_before_its_first_delivery(self):
        self.spool = gi.Spool(":memory:")
        self.add("run", workflow(created=NOW - 60), now=NOW)
        self.add("pass", check(), now=NOW)
        self.assertEqual({"written": 2}, self.drain(NOW + 1))

    def test_nothing_is_judged_before_every_due_row_is_indexed(self):
        self.add("a-run", workflow())
        self.add("b-pass", check("CR_2", at=NOW + 60))
        for i in range(gi.RUN_SCAN_LIMIT + 5):
            self.add(f"m-{i:03}", check(f"CR_x{i}", name=f"job {i}"))
        self.add("z-bad", check("CR_1", "failure", at=NOW, app={"id": 1}))  # another identity: not coalesced
        self.assertEqual(gi.RUN_SCAN_LIMIT + 5, self.drain(NOW + 100)["skipped"])
        self.assertEqual([(iso(NOW), "failure"), (iso(NOW + 60), "success")], self.store.checks())

    # ---- failures in any state protect a later pass

    def test_a_failure_counts_in_every_state(self):
        def written(at):
            self.assertEqual(2, self.drain(at)["written"])

        def retrying(at):
            self.assertEqual(2, self.drain(at, writer=Store(OSError("down")))["retry"])

        def set_aside(at):
            retrying(at)
            self.spool.set_aside("bad", 1, at, "set aside")

        def quarantined(at):
            self.drain(at, writer=Store(*[gi.EpisodeRefused("no")] * 3))
            self.assertEqual("quarantined", self.state("bad"))

        def pending(at):
            pass

        def superseded(at):  # an older drain let a later result with the same name replace it
            written(at)
            self.spool.conn.execute("UPDATE deliveries SET state='superseded' WHERE id='bad'")

        for reach in (pending, written, retrying, set_aside, quarantined, superseded):
            for upgraded in (False, True):
                with self.subTest(state=reach.__name__, seen_only_by_an_older_drain=upgraded):
                    self.setUp()
                    self.add("run", workflow())
                    # Another app ID keeps the pending failure out of today's coalescing.
                    self.add("bad", check("CR_1", "failure", app={"id": 1} if reach is pending else {"id": 15368}))
                    reach(NOW + 5)
                    if upgraded:
                        self.forget_history()
                    self.add("pass", check("CR_2", at=NOW + 60), now=NOW + 60)
                    result = self.drain(NOW + 60)
                    self.assertNotIn("skipped", result)
                    self.assertEqual("written", self.state("pass"))

    def forget_history(self):
        """What the spool looks like when an older drain wrote the rows."""
        for table in ("check_bad", "run_created", "check_passes", "run_config"):
            self.spool.conn.execute(f"DELETE FROM {table}")
        self.spool.conn.execute("INSERT INTO run_config VALUES('written by an older release')")

    def test_a_failure_with_another_app_or_workflow_protects_the_name(self):
        for why, bad in (("older row without an app ID", check("CR_1", "failure", app=None)),
                         ("same name in another workflow", check("CR_1", "failure", run=2)),
                         ("another app", check("CR_1", "failure", app={"id": 7}))):
            with self.subTest(why=why):
                self.setUp()
                self.add("run", workflow())
                self.add("run-2", workflow(2, name="Other"))
                self.add("bad", bad)
                self.drain()
                self.add("pass", check("CR_2", at=NOW + 60))
                self.assertEqual({"written": 1}, self.drain(NOW + 60))

    def test_a_failure_elsewhere_protects_nothing(self):
        for change in (dict(name="lint"), dict(sha="b" * 40)):
            with self.subTest(change=change):
                self.setUp()
                self.add("run", workflow())
                self.add("bad", check("CR_1", "failure", **change))
                self.add("pass", check("CR_2"))
                self.assertEqual({"skipped": 1, "ignored": 1, "written": 2}, self.drain())

    # ---- late failures, purged failures, restarts

    def test_a_late_failure_restores_every_pass_and_the_newer_one_stays_current(self):
        self.add("run", workflow())
        self.add("older-pass", check("CR_0", at=NOW - 30))
        self.assertEqual(1, self.drain(NOW + 100)["skipped"])
        self.add("pass", check("CR_2", at=NOW + 60), now=NOW + 60)
        self.assertEqual({"skipped": 1}, self.drain(NOW + 100))
        self.assertFalse(self.spool.conn.execute("SELECT 1 FROM activities WHERE delivery='pass'").fetchone())
        self.add("bad", check("CR_1", "failure", at=NOW), now=NOW + 200)
        self.assertEqual({"restored": 2, "written": 3}, self.drain(NOW + 200))
        self.assertEqual([(iso(NOW - 30), "success"), (iso(NOW), "failure"), (iso(NOW + 60), "success")],
                         self.store.checks())
        self.assertEqual({}, self.drain(NOW + 5000))

    def test_a_newer_failure_stays_current(self):
        self.add("run", workflow())
        self.add("pass", check("CR_1"))
        self.assertEqual(1, self.drain()["skipped"])
        self.add("bad", check("CR_2", "failure", at=NOW + 60))
        self.assertEqual({"restored": 1, "written": 2}, self.drain(NOW + 60))
        self.assertEqual([(iso(NOW), "success"), (iso(NOW + 60), "failure")], self.store.checks())
        self.add("fixed", check("CR_3", at=NOW + 120))
        self.assertEqual({"written": 1}, self.drain(NOW + 120))
        self.assertEqual((iso(NOW + 120), "success"), self.store.checks()[-1])

    def test_a_failure_with_an_unreadable_time_restores_every_pass(self):
        self.add("run", workflow())
        self.add("pass", check("CR_1"))
        self.drain()
        self.add("bad", check("CR_2", "failure", completed_at="soon"))
        self.assertEqual(1, self.drain(NOW + 60)["restored"])
        self.assertEqual("written", self.state("pass"))

    def test_a_rerun_passes_after_the_failure_was_purged(self):
        self.add("run", workflow())
        self.add("bad", check("CR_1", "failure"))
        self.drain()
        later = NOW + 40 * DAY  # 30 days of reruns, then run time and delivery lag
        for day in range(1, 41):
            self.spool.purge(gi.RETAIN_DAYS, NOW + day * DAY)
        self.assertIsNone(self.state("bad"))
        self.add("pass", check("CR_2", at=later), now=later)
        self.assertEqual({"written": 1}, self.drain(later))

    def test_a_failure_purged_before_the_upgrade_is_not_a_clean_history(self):
        self.add("run", workflow())
        self.add("bad", check("CR_1", "failure"))
        self.drain()
        later = NOW + 20 * DAY
        self.spool.purge(gi.RETAIN_DAYS, later)
        self.assertIsNone(self.state("bad"))
        self.forget_history()
        self.add("rerun", workflow(conclusion="success"), now=later)  # keeps its first creation time
        self.add("pass", check("CR_2", at=later), now=later)
        self.assertEqual({"written": 2}, self.drain(later))

    def test_a_failure_written_during_a_rollback_is_found_by_the_next_upgrade(self):
        self.add("run", workflow())
        self.add("other", check("CR_0", name="lint"))
        self.assertEqual(1, self.drain()["skipped"])  # the first scan is complete
        self.add("bad", check("CR_1", "failure"))
        self.drain(NOW + 1)
        # The older drain wrote it, recorded nothing and left its own scope.
        self.spool.conn.execute("DELETE FROM check_bad")
        self.spool.conn.execute("UPDATE run_config SET scope='older release'")
        self.add("pass", check("CR_2", at=NOW + 60))
        self.assertEqual({"written": 1}, self.drain(NOW + 60))

    def test_an_older_drain_replays_nothing_and_the_next_upgrade_recovers_while_idle(self):
        class Older(gi.Spool):
            """The previous selection: due rows only, none of the check tables."""

            def select_due(self, now, limit, *, actor, repos, mapping, mapping_sha, counts=None):
                with self._run_transaction() as db:
                    db.execute("DELETE FROM run_index")
                    db.execute("UPDATE run_config SET scope='older release'")
                return self.due(now, limit, events=("ping", *mapping["events"])), 0

        self.add("run", workflow())
        for i in range(5):
            self.add(f"pass-{i}", check(f"CR_{i}", at=NOW + 60, name=f"job {i}"))
        self.assertEqual(5, self.drain(NOW + 100)["skipped"])
        self.spool.__class__ = Older
        self.assertEqual({}, self.drain(NOW + 200))
        self.add("bad", check("CR_bad", "failure", at=NOW, name="job 3"), now=NOW + 300)
        self.assertEqual({"written": 1}, self.drain(NOW + 300))
        self.assertEqual(5, self.spool.counts()["skipped"])
        self.spool.__class__ = gi.Spool
        self.assertEqual({"restored": 1, "written": 1}, self.drain(NOW + 400))
        self.assertEqual([(iso(NOW), "failure"), (iso(NOW + 60), "success")], self.store.checks())
        with patch.object(self.spool, "_scan_history", side_effect=AssertionError("scanned again")):
            self.assertEqual({}, self.drain(NOW + 500))
            self.assertEqual({}, self.drain(NOW + 5000))

    def test_a_requested_repeat_never_stays_queued(self):
        for order in ("request first", "request late"):
            with self.subTest(order=order):
                self.setUp()
                again = check("CR_1", None, status="queued")
                again["action"] = "rerequested"
                self.add("run", workflow())
                if order == "request first":
                    self.add("again", again)
                    self.drain()
                self.add("pass", check("CR_1", at=NOW + 60))
                self.drain(NOW + 60)
                if order == "request late":
                    self.assertEqual("skipped", self.state("pass"))
                    self.add("again", again)
                    self.assertEqual({"restored": 1, "written": 2}, self.drain(NOW + 120))
                self.assertEqual(["written"] * 2, [self.state("again"), self.state("pass")])
                self.assertIn((iso(NOW + 60), "success"), self.store.checks())

    def test_history_is_bounded_and_goes_with_its_rows(self):
        self.add("run", workflow())
        self.add("bad", check("CR_1", "failure", name="lint"))
        self.add("pass", check("CR_2"))
        self.drain()
        size = lambda: [self.spool.conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                        for t in ("check_bad", "run_created", "check_passes")]
        self.assertEqual([1, 1, 1], size())
        self.spool.purge(gi.RETAIN_DAYS, NOW + 15 * DAY)
        self.assertEqual([1, 1, 0], size())
        self.spool.purge(gi.RETAIN_DAYS, NOW + (gi.CHECK_HISTORY_DAYS + 1) * DAY)
        self.assertEqual([0, 0, 0], size())

    def test_a_restart_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "spool.db")

            def restart():
                self.spool.conn.close()
                self.spool = gi.Spool(path)

            self.spool = gi.Spool(path)
            self.spool.add("first", "ping", {}, now=NOW - 20 * DAY)
            self.add("run", workflow())
            self.add("bad", check("CR_1", "failure"))
            self.add("other", check("CR_3", name="lint"))
            self.assertEqual({"skipped": 1, "ignored": 1, "written": 2}, self.drain())
            restart()
            self.add("pass", check("CR_2", at=NOW + 60))
            self.assertEqual({"written": 1}, self.drain(NOW + 60))
            restart()
            self.add("late", check("CR_4", "failure", at=NOW - 60, name="lint"))
            self.assertEqual({"restored": 1, "written": 2}, self.drain(NOW + 120))
            self.spool.conn.close()

    # ---- deliveries, receipts and crashes

    def test_a_repeated_delivery_stays_skipped(self):
        self.add("run", workflow())
        self.add("pass", check())
        self.drain()
        self.assertEqual("duplicate", self.add("pass", check()))
        self.assertEqual({}, self.drain(NOW + 60))
        self.assertEqual("skipped", self.state("pass"))
        self.assertEqual([], self.store.checks())

    def test_an_uncertain_write_is_reconciled_not_skipped(self):
        class Lost(Store):
            confirmations = 0

            def confirmed(self, graph, name, expected):
                Lost.confirmations += 1
                return True

            def finish(self, body):
                pass

        self.add("pass", check())  # no workflow run yet, so it is sent
        body, _ = gi.episode_for("check_run", gi.redact(check()), actor="t")
        store = Lost(gi.EpisodeUncertain("timeout", body))
        self.assertEqual(1, self.drain(writer=store)["retry"])
        self.add("run", workflow())
        self.assertNotIn("skipped", self.drain(NOW + 100, writer=store))
        self.assertEqual(("written", 1), (self.state("pass"), Lost.confirmations))

    def test_a_pass_that_was_sent_since_it_was_indexed_is_not_skipped(self):
        self.add("pass", check())
        self.drain(writer=Store(OSError("down")))
        self.add("run", workflow())
        key = gi.check_outcome(json.dumps(check()))[0]
        self.spool.conn.execute("INSERT INTO check_passes(id,check_key,stamp,run_id) VALUES('pass',?,'',1)", (key,))
        self.assertNotIn("skipped", self.drain(NOW + 100))
        self.assertEqual("written", self.state("pass"))

    def test_a_later_attempt_does_not_date_a_run(self):
        """Seen on GitHub: approving a held run gave its second attempt a new created_at."""
        rerun = workflow(created=NOW)
        rerun["workflow_run"]["run_attempt"] = 2
        self.add("rerun", rerun)
        self.add("pass", check())
        self.assertNotIn("skipped", self.drain(NOW + 1))
        self.setUp()
        self.add("run", workflow(created=NOW - 120))
        self.add("rerun", rerun)
        self.add("pass", check())
        self.assertEqual(1, self.drain(NOW + 1)["skipped"])

    def test_an_upgrade_rebuilds_run_dates_from_first_attempts(self):
        rerun = workflow(created=NOW)
        rerun["workflow_run"]["run_attempt"] = 2
        for scope in (None, "runs-v2"):
            for first_attempt in ("missing", "written", "superseded", "pending"):
                with self.subTest(scope=scope, first_attempt=first_attempt):
                    self.setUp()
                    # An earlier release dated the run by its second attempt.
                    self.spool.conn.execute("INSERT INTO run_created VALUES(1,?)", (NOW,))
                    if scope:
                        self.spool.conn.execute("INSERT INTO run_config VALUES(?)", (scope,))
                        self.spool.conn.execute("INSERT INTO check_scan VALUES('~',?)", (NOW - 14 * DAY,))
                    if first_attempt != "missing":
                        self.spool.add("run", "workflow_run", workflow(created=NOW - 120), now=NOW, state=first_attempt)
                    self.add("rerun", rerun)
                    self.add("pass", check())
                    self.drain(NOW + 1)
                    self.assertEqual("written" if first_attempt == "missing" else "skipped", self.state("pass"))
                    dates = self.spool.conn.execute("SELECT run_id,created_at FROM run_created").fetchall()
                    self.assertEqual([] if first_attempt == "missing" else [(1, NOW - 120)], dates)

    def test_a_run_date_outlives_its_row_without_an_upgrade(self):
        self.add("run", workflow())
        self.add("other", check("CR_0", name="lint"))
        self.assertEqual(1, self.drain()["skipped"])
        self.spool.purge(gi.RETAIN_DAYS, NOW + 15 * DAY)
        self.assertIsNone(self.state("run"))
        self.add("pass", check("CR_1", at=NOW + 20 * DAY), now=NOW + 20 * DAY)
        self.assertEqual({"skipped": 1}, self.drain(NOW + 20 * DAY))

    def test_the_first_creation_time_of_a_run_wins(self):
        self.add("run", workflow(created=NOW - 25 * DAY))
        self.add("rerun", workflow(created=NOW, conclusion="success"))
        self.add("pass", check())
        self.assertNotIn("skipped", self.drain(NOW + 1))

    def test_a_crash_while_skipping_is_all_or_nothing(self):
        self.add("run", workflow())
        for i in range(3):
            self.add(f"pass-{i}", check(f"CR_{i}", name=f"job {i}"))
        self.spool.conn.execute("CREATE TRIGGER crash BEFORE UPDATE ON deliveries WHEN NEW.state='skipped' "
                                "AND NEW.id='pass-1' BEGIN SELECT RAISE(ABORT, 'test'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.drain()
        self.assertEqual({"pending": 5}, self.spool.counts())
        self.spool.conn.execute("DROP TRIGGER crash")
        self.assertEqual({"skipped": 3, "ignored": 1, "written": 1}, self.drain())

    def test_a_crash_while_restoring_is_all_or_nothing(self):
        self.add("run", workflow())
        for i in range(2):
            self.add(f"pass-{i}", check(f"CR_{i}", at=NOW + 60 + i))
        self.assertEqual(2, self.drain(NOW + 100)["skipped"])
        self.add("bad", check("CR_bad", "failure", at=NOW))
        self.spool.conn.execute("CREATE TRIGGER crash BEFORE UPDATE ON deliveries WHEN OLD.state='skipped' "
                                "BEGIN SELECT RAISE(ABORT, 'test'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.drain(NOW + 200)
        self.assertEqual(("skipped", "pending"), (self.state("pass-1"), self.state("bad")))
        self.assertEqual(0, self.spool.conn.execute("SELECT count(*) FROM check_bad").fetchone()[0])
        self.spool.conn.execute("DROP TRIGGER crash")
        self.assertEqual({"restored": 2, "written": 3}, self.drain(NOW + 200))

    def test_the_stored_history_is_read_in_bounded_pages(self):
        for i in range(25):
            self.add(f"bad-{i:02}", check(f"CR_{i}", "failure", name=f"job {i}"))
        self.drain()
        self.forget_history()
        self.add("run", workflow())
        self.add("pass", check("CR_x", at=NOW + 60, name="job 24"))
        with patch.object(gi, "CHECK_SCAN_LIMIT", 10), patch.object(
                self.spool, "_scan_history", wraps=self.spool._scan_history) as scan:
            self.assertEqual({"written": 2}, self.drain(NOW + 60))
        self.assertEqual(4, scan.call_count)

    # ---- the write log

    def lines(self):
        prefix = "github-ingress write "
        return [json.loads(line.removeprefix(prefix)) for line in self.log.getvalue().splitlines()
                if line.startswith(prefix)]

    def test_one_line_per_write_with_a_fixed_result(self):
        timeout = OSError("read")
        timeout.transport = "timeout"
        for fault, result in ((None, "written"), (timeout, "uncertain"), (OSError("local"), "failed"),
                              (gi.EpisodeRefused("no"), "refused")):
            with self.subTest(result=result):
                self.setUp()
                self.add("push", PUSH)
                self.drain(writer=Store(fault))
                line, = self.lines()
                self.assertEqual({"rows", "nodes", "bytes", "seconds", "result"}, set(line))
                self.assertEqual((1, result), (line["rows"], line["result"]))
                self.assertTrue(line["nodes"] > 0 and line["bytes"] > 0 and line["seconds"] >= 0)
        self.setUp()
        for i in range(4):
            self.add(f"push-{i}", dict(PUSH, after=f"{i + 1:040x}"))
        store = Store(gi.EpisodeRefused("batch"))
        self.drain(writer=store)
        self.assertEqual([(4, "refused"), (2, "written"), (2, "written")],
                         [(line["rows"], line["result"]) for line in self.lines()])
        self.assertEqual(store.requests, len(self.lines()))
        self.log = io.StringIO()
        self.drain(NOW + 1)
        self.assertEqual([], self.lines())

    def test_no_content_reaches_the_line(self):
        self.add("marker-delivery", check("CR_marker", "failure", name="marker-name", sha="feed" * 10))
        self.drain(writer=Store(OSError("marker-server-text")))
        text = self.log.getvalue()
        self.assertEqual(1, len(self.lines()))
        for marker in ("marker", "feed", "github.com", "intigraph"):
            self.assertNotIn(marker, text)

    def test_a_failed_log_never_repeats_a_write(self):
        class Broken(io.StringIO):
            def write(self, text):
                raise OSError("disk full")

        self.log = Broken()
        self.add("push", PUSH)
        self.assertEqual(1, self.drain()["written"])
        self.assertEqual({}, self.drain(NOW + 5000))
        self.assertEqual(1, self.store.requests)


if __name__ == "__main__":
    unittest.main()
