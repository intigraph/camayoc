"""Redelivery of lost webhook deliveries: fake gh, fake lookup, no network."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import github_ingress as gi
import github_redelivery as gr

NOW = 1_800_000_000.0
MINUTE, HOUR = 60, 3600
URL = "https://receiver.example/hook"
SECRET = "SECRET-CANARY"  # planted in every field that must never be repeated
LOOKUP = ["fake-lookup", "--flag"]


def guid(number):
    return f"00000000-0000-4000-8000-{number:012d}"


def delivery(number, age, status=503, *, ident=None, event="issues", action="opened", redelivery=False):
    """One entry of GitHub's delivery list, `age` seconds old."""
    return {"id": ident or 1000 + number, "guid": guid(number), "delivered_at": gr.iso(NOW - age),
            "redelivery": redelivery, "duration": 0.1, "status": SECRET, "status_code": status,
            "event": event, "action": action, "url": SECRET, "request": {"payload": SECRET}}


class FakeGitHub:
    """Answers `gh api -i -X METHOD PATH`. Any other command fails the test."""

    def __init__(self, test):
        self.test, self.calls = test, []
        self.hooks, self.pages = {}, {}
        self.status, self.post_status, self.on_post = {}, 202, None
        self.remaining, self.resource = 400, "webhook_deliveries"
        self.posts_allowed = False

    def repo(self, name, *pages, hook=None, urls=(URL,)):
        hook = hook or 7 + len(self.hooks)
        self.hooks[name] = [{"id": hook + 100 * n, "config": {"url": url, "secret": SECRET}}
                            for n, url in enumerate(urls)]
        self.pages[name] = pages or ([],)

    def __call__(self, argv):
        self.test.assertEqual(argv[:4], ["gh", "api", "-i", "-X"])
        method, path = argv[4:]
        self.calls.append((method, path))
        if method != "GET":
            self.test.assertTrue(self.posts_allowed and method == "POST", f"{method} {path}")
            if self.on_post:
                self.on_post(path)
            return self.reply(self.post_status, {"message": SECRET})
        name = "/".join(path.split("/")[1:3])
        if name in self.status:
            return self.reply(self.status[name], {"message": SECRET})
        if path.endswith("/hooks?per_page=100"):
            return self.reply(200, self.hooks[name])
        query = urllib.parse.parse_qs(path.partition("?")[2])
        self.test.assertEqual(query["per_page"], ["100"])
        self.test.assertRegex(path, r"/hooks/\d+/deliveries\?")  # never the single delivery
        cursor = query.get("cursor", ["v1_opaque_0"])[0]
        self.test.assertRegex(cursor, r"^v1_opaque_\d+$", "only the Link cursor may page")
        number = int(cursor.rpartition("_")[2])
        pages = self.pages[name]
        link = (f'<https://api.github.com/x?per_page=100&cursor=v1_opaque_{number + 1}>; rel="next"'
                if number + 1 < len(pages) else '<https://api.github.com/x?per_page=100>; rel="prev"')
        return self.reply(200, pages[number], link)

    def reply(self, status, body, link=""):
        if status == 0:
            return -1, b""
        remaining = self.remaining() if callable(self.remaining) else self.remaining
        head = [f"HTTP/2.0 {status} X", f"X-Ratelimit-Resource: {self.resource}", f"Set-Cookie: {SECRET}"]
        head += [f"X-Ratelimit-Remaining: {remaining}"] if remaining is not None else []
        head += [f"Link: {link}"] if link else []
        return int(status >= 400), ("\r\n".join(head) + "\r\n\r\n" + json.dumps(body)).encode()

    @property
    def posts(self):
        return [path for method, path in self.calls if method == "POST"]


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        # Hundreds of passes: do not wait for the disk. FileTests checks the order.
        fsync = mock.patch.object(gr.os, "fsync")
        fsync.start()
        self.addCleanup(fsync.stop)
        self.state_dir = self.root / "state"
        self.now = NOW
        self.gh = FakeGitHub(self)
        self.stored, self.pending = {}, 0
        self.asked, self.lookup_reply = [], None
        self.sleeps = []
        # A healthy receiver with traffic: it accepted something this second.
        self.series = {"count(": [6], "increase(": [], " unless ": [], "last_accepted": lambda: [self.now],
                       "accepted increase(": [3], "accepted unless ": []}
        self.accepted_now = lambda: [3 + self.now - NOW]  # the plain counter, one each second
        self.queries = []

    # --- fakes
    def execute(self, argv, data, timeout):
        if argv[0] == "gh":
            return self.gh(argv)
        self.assertEqual(argv, LOOKUP)
        guids = data.decode().splitlines()
        self.asked.append(guids)
        if self.lookup_reply is not None:
            return self.lookup_reply
        return 0, json.dumps({"schema": gr.LOOKUP_SCHEMA, "asked": len(guids), "pending": self.pending,
                              "stored": {g: "written" for g in guids if g in self.stored}}).encode()

    def fetch(self, url, timeout):
        self.assertTrue(url.startswith("http://metrics.example/api/v1/query?query="), url)
        query = urllib.parse.parse_qs(url.partition("?")[2])["query"][0]
        self.queries.append(query)
        kind = next((kind for kind in ("last_accepted", " unless ", "increase(", "count(") if kind in query), "now")
        if 'verdict="accepted"' in query:
            kind = f"accepted {kind.lstrip()}"
        if kind == "accepted last_accepted":  # one query for both numbers of the receiver
            parts = [({"__name__": gr.LAST_ACCEPTED}, self.series["last_accepted"]),
                     ({"__name__": gr.REQUESTS, "verdict": "accepted"}, self.accepted_now)]
        else:
            parts = [({"verdict": "accepted"} if "accepted" in kind else {}, self.series[kind])]
        result = []
        for name, answer in parts:
            answer = answer() if callable(answer) else answer
            if isinstance(answer, Exception):
                raise answer
            if isinstance(answer, bytes):
                return answer
            result += [{"metric": {**labels, **name}, "value": [NOW, str(value)]} for labels, value in
                       (item if isinstance(item, tuple) else ({}, item) for item in answer)]
        return json.dumps({"status": "success", "data": {"resultType": "vector", "result": result}}).encode()

    def wait(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def run_pass(self, mode="report", *extra, code=None):
        self.gh.posts_allowed = mode == "send"
        if mode in ("plan", "send"):  # both options are required; most tests are about something else
            for flag, value in (("--events", "all"), ("--max-sends", "25")):
                extra += () if flag in extra else (flag, value)
        repos = self.root / "repos"
        repos.write_text("# watched\n" + "".join(f"{name}\n" for name in self.gh.hooks))
        argv = ["run", "--mode", mode, "--url", URL, "--repos", str(repos), "--state", str(self.state_dir),
                "--prometheus", "http://metrics.example", "--max-pending", "100",
                "--metrics-file", str(self.root / "m.prom"), "--report-file", str(self.root / "report.json"),
                *extra, "--lookup-command", *LOOKUP]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = gr.main(argv, run=self.execute, get=self.fetch, clock=lambda: self.now,
                             sleep=self.wait)
        self.out, self.err = out.getvalue(), err.getvalue()
        self.assertEqual(self.out.count("\n"), 1, self.out)
        if code is not None:
            self.assertEqual(result, code, self.out + self.err)
        return json.loads(self.out)

    # --- readers
    def state(self):
        return json.loads((self.state_dir / "state.json").read_text())

    def result(self, number):
        return self.state()["guids"][guid(number)]["result"]

    def gaps(self):
        return json.loads((self.root / "report.json").read_text())["gaps"]

    def metric(self, name):
        for line in (self.root / "m.prom").read_text().splitlines():
            if line.startswith(f"camayoc_github_redelivery_{name} "):
                return float(line.split()[1])
        self.fail(f"no metric {name}")


class ReadingTests(Base):
    def test_opaque_cursor_is_followed_over_three_pages(self):
        self.gh.repo("o/a", [delivery(1, HOUR)], [delivery(2, 2 * HOUR)], [delivery(3, 3 * HOUR)])
        summary = self.run_pass(code=gr.COMPLETE)
        self.assertEqual(summary["failed_attempts"], 3)
        self.assertEqual([gap["guid"] for gap in self.gaps()], [guid(3), guid(2), guid(1)])
        self.assertEqual([path.partition("cursor=")[2] for _, path in self.gh.calls[1:]],
                         ["", "v1_opaque_1", "v1_opaque_2"])
        for number in (1, 2, 3):  # a delivery id is never the cursor
            self.assertFalse([path for _, path in self.gh.calls if str(1000 + number) in path])

    def test_a_next_link_without_a_cursor_or_a_repeated_one_is_no_complete_read(self):
        for link in ("<https://api.github.com/x?per_page=100>", "<https://api.github.com/x?cursor=same>"):
            with self.subTest(link=link):
                body = [delivery(1, HOUR)]
                self.gh.repo("o/a", body)
                normal = self.gh.reply
                with mock.patch.object(self.gh, "reply", lambda status, page, _="": normal(
                        status, page, f'{link}; rel="next"' if page == body else "")):
                    with mock.patch.object(FakeGitHub, "__call__", lambda fake, argv: fake.reply(
                            200, fake.hooks["o/a"] if argv[-1].endswith("hooks?per_page=100") else body)):
                        summary = self.run_pass(code=gr.UNKNOWN)
                self.assertEqual(summary["repository_errors"], 1)
                self.assertIn("deliveries_cursor", self.err)
                self.assertEqual(self.state()["hooks"], {})

    def test_first_run_reads_72_hours_then_two_hours_behind_the_high_water(self):
        self.gh.repo("o/a", [delivery(1, HOUR)], [delivery(2, 73 * HOUR)], [delivery(3, 80 * HOUR)])
        self.run_pass(code=gr.COMPLETE)
        self.assertEqual(len(self.gh.calls), 3)  # hooks, page 1, page 2
        self.assertEqual(set(self.state()["guids"]), {guid(1)})
        self.assertEqual(self.state()["hooks"], {"7": NOW - HOUR})
        self.gh.calls.clear()
        self.gh.pages["o/a"] = ([delivery(4, 2.5 * HOUR)], [delivery(5, 3.5 * HOUR)], [delivery(6, 4 * HOUR)])
        self.run_pass(code=gr.COMPLETE)
        self.assertEqual(len(self.gh.calls), 3)
        self.assertEqual(set(self.state()["guids"]), {guid(1), guid(4)})

    def test_a_failed_page_keeps_the_high_water_and_the_other_repository_goes_on(self):
        self.gh.repo("o/bad", [delivery(1, HOUR)])
        self.gh.repo("o/good", [delivery(2, HOUR)])
        self.run_pass(code=gr.COMPLETE)
        before = self.state()["hooks"]
        self.gh.pages = {"o/bad": ([delivery(3, 30 * MINUTE)], [{"id": "broken", "note": SECRET}]),
                         "o/good": ([delivery(4, 30 * MINUTE)],)}
        summary = self.run_pass("send", code=gr.PARTIAL)
        self.assertEqual((summary["repositories_read"], summary["repository_errors"]), (1, 1))
        self.assertEqual(self.metric("repository_errors"), 1)
        after = self.state()["hooks"]
        self.assertEqual(after["7"], before["7"])
        self.assertEqual(after["8"], NOW - 30 * MINUTE)
        self.assertNotIn(guid(3), self.state()["guids"])
        # Nothing is sent for the unread hook: a 2xx there would have been missed.
        self.assertEqual(self.gh.posts, ["repos/o/good/hooks/8/deliveries/1002/attempts",
                                         "repos/o/good/hooks/8/deliveries/1004/attempts"])

    def test_http_errors_and_timeouts_are_repository_errors(self):
        for status in (0, 404, 500, 502):
            with self.subTest(status=status):
                self.gh.repo("o/bad", hook=7)
                self.gh.repo("o/good", hook=8)
                self.gh.status = {"o/bad": status}
                self.assertEqual(self.run_pass(code=gr.PARTIAL)["repository_errors"], 1)
                self.assertIn(f"repository=o/bad error=hooks_http_{status}", self.err)

    def test_the_hook_url_must_match_exactly_once(self):
        self.gh.repo("o/two", [delivery(1, HOUR)], urls=(URL, URL))
        self.gh.repo("o/none", [delivery(2, HOUR)], urls=(URL + "/", URL.upper()))
        self.gh.repo("o/good", [delivery(3, HOUR)], urls=("https://other.example/x", URL))
        self.run_pass(code=gr.PARTIAL)
        self.assertIn("repository=o/two error=hook_ambiguous", self.err)
        self.assertIn("repository=o/none error=hook_not_found", self.err)
        self.assertEqual([gap["hook_id"] for gap in self.gaps()], [109])

    def test_quota_floor_while_reading_stops_and_keeps_the_high_water(self):
        for resource in ("webhook_deliveries", "another_name"):
            with self.subTest(resource=resource):
                self.gh.repo("o/a", [delivery(1, HOUR)], [delivery(2, 2 * HOUR)], hook=7)
                self.gh.repo("o/b", [delivery(3, HOUR)], hook=8)
                self.gh.calls.clear()
                self.gh.resource = resource
                self.gh.remaining = lambda: 101 - len(self.gh.calls)  # second reply says 99
                summary = self.run_pass("send", code=gr.UNKNOWN)
                self.assertIn("stopped_quota_floor", summary["reasons"])
                self.assertEqual(len(self.gh.calls), 2)
                self.assertEqual(self.state()["hooks"], {})
                self.assertEqual(self.gh.posts, [])

    def test_a_reply_without_quota_stops(self):
        self.gh.repo("o/a", [delivery(1, HOUR)])
        self.gh.remaining = None
        self.assertIn("stopped_quota_unknown", self.run_pass(code=gr.UNKNOWN)["reasons"])
        self.assertEqual(len(self.gh.calls), 1)

    def test_403_and_429_stop_the_reading_pass(self):
        for status in (403, 429):
            with self.subTest(status=status):
                self.gh.repo("o/a", [delivery(1, HOUR)], hook=7)
                self.gh.repo("o/b", hook=8)
                self.gh.repo("o/c", hook=9)
                self.gh.status = {"o/b": status}
                self.gh.calls.clear()
                summary = self.run_pass("send", code=gr.PARTIAL)
                self.assertEqual(summary["reasons"], [f"stopped_http_{status}"])
                self.assertEqual(len(self.gh.calls), 3)  # o/a twice, o/b once, never o/c
                self.assertEqual(self.gh.posts, [])


class GapMetricsTests(Base):
    def test_spread_losses_and_burst(self):
        spread = [delivery(n, (20 + 4 * n) * MINUTE, event="workflow_run" if n % 6 == 0 else "check_run")
                  for n in range(36)]
        self.gh.repo("o/a", spread)
        self.run_pass(code=gr.COMPLETE)
        self.assertEqual(self.metric('recent_gaps{event="check_run"}'), 30)
        self.assertEqual(self.metric('recent_gaps{event="workflow_run"}'), 6)
        self.assertEqual(self.metric("recent_gaps_busiest_hour"), 15)

        # A separate pass after the spread losses age out. The burst crosses a clock hour.
        self.now += 4 * HOUR
        events = ["push", "pull_request", "issue_comment"] * 6 + ["check_run"] * 188
        burst = [delivery(100 + n, 55 * MINUTE + n * 3 - 4 * HOUR, event=event)
                 for n, event in enumerate(events)]
        self.gh.repo("o/a", burst[:100], burst[100:200], burst[200:], hook=7)
        self.run_pass(code=gr.COMPLETE)
        self.assertEqual(self.metric("recent_gaps_busiest_hour"), 206)
        self.assertEqual(self.metric('recent_gaps{event="check_run"}'), 188)
        self.assertEqual(self.metric('recent_gaps{event="workflow_run"}'), 0)
        self.assertEqual(self.metric('open_gaps_by_event{event="check_run"}'), 218)
        for event in ("push", "pull_request", "issue_comment"):
            self.assertEqual(self.metric(f'recent_gaps{{event="{event}"}}'), 6)

    def test_window_edges_unknown_events_and_arrival(self):
        self.gh.repo("o/a", [delivery(1, HOUR, event="novel"), delivery(2, HOUR + 1, event="another"),
                             delivery(3, 2 * HOUR, event="push"), delivery(4, 3 * HOUR, event="push"),
                             delivery(5, 3 * HOUR, event="ping")])
        self.run_pass(code=gr.COMPLETE)
        self.assertEqual(self.metric('recent_gaps{event="other"}'), 2)
        self.assertEqual(self.metric('recent_gaps{event="push"}'), 1)
        self.assertEqual(self.metric('oldest_open_gap_age_by_event_seconds{event="push"}'), 3 * HOUR)
        self.assertEqual(self.metric("recent_gaps_busiest_hour"), 2)
        self.assertNotIn('event="ping"', (self.root / "m.prom").read_text())
        self.stored = {guid(n) for n in range(1, 5)}
        self.run_pass(code=gr.COMPLETE)
        self.assertEqual(self.metric("recent_gaps_busiest_hour"), 0)
        self.assertNotIn('event="other"', (self.root / "m.prom").read_text())
        for event in ("push", "pull_request", "issue_comment"):
            for name in ("recent_gaps", "open_gaps_by_event", "oldest_open_gap_age_by_event_seconds"):
                self.assertEqual(self.metric(f'{name}{{event="{event}"}}'), 0)

    def test_incomplete_pass_omits_gap_breakdown(self):
        self.gh.repo("o/a")
        self.run_pass(code=gr.COMPLETE)
        self.gh.repo("o/b", urls=())
        for code in (gr.PARTIAL, gr.UNKNOWN):
            if code == gr.UNKNOWN:
                self.gh.remaining = None
            self.run_pass(code=code)
            text = (self.root / "m.prom").read_text()
            self.assertIn("camayoc_github_redelivery_reason{", text)
            for name in ("recent_gaps", "open_gaps_by_event", "oldest_open_gap_age_by_event_seconds"):
                self.assertNotIn(name, text)

    def test_missing_mapping_fails_before_reading(self):
        missing = self.root / "missing.json"
        err = io.StringIO()
        with mock.patch.object(gi, "MAPPING_FILE", missing), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as exit_code:
                gr.main(["run", "--mode", "report", "--repos", str(self.root / "repos"), "--url", URL,
                         "--state", str(self.state_dir), "--lookup-command", *LOOKUP], run=self.execute)
        self.assertEqual(exit_code.exception.code, 2)
        self.assertIn(str(missing), err.getvalue())
        self.assertEqual(self.gh.calls, [])
        self.assertFalse(self.state_dir.exists())


class VerdictTests(Base):
    def test_a_later_2xx_closes_the_guid(self):
        self.gh.repo("o/a", [delivery(1, HOUR, 202, ident=9, redelivery=True), delivery(1, 2 * HOUR, 0),
                             delivery(2, 2 * HOUR, 200)])
        summary = self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual(self.result(1), "delivered")
        self.assertEqual((summary["failed_attempts"], summary["open_gaps"]), (1, 0))
        self.assertNotIn(guid(2), self.state()["guids"])
        self.assertEqual((self.asked, self.gh.posts), ([], []))

    def test_everything_outside_2xx_is_a_failure(self):
        codes = (0, None, 199, 302, 400, 401, 429, 500, 502, 503, 504)
        self.gh.repo("o/a", [delivery(n, HOUR, code) for n, code in enumerate(codes)])
        self.assertEqual(self.run_pass(code=gr.COMPLETE)["open_gaps"], len(codes))
        self.run_pass("send", code=gr.COMPLETE)  # only those without an answer from the receiver
        self.assertEqual([codes[int(path.split("/")[-2]) - 1000] for path in self.gh.posts],
                         [0, None, 500, 502, 503, 504])

    def test_a_replay_has_its_own_result_and_is_never_sent(self):
        self.gh.repo("o/a", [delivery(1, HOUR, 409), delivery(2, HOUR, 409),
                             delivery(3, HOUR, 500, ident=33, redelivery=True), delivery(3, 2 * HOUR, 409),
                             delivery(4, HOUR, 409, ident=44, redelivery=True), delivery(4, 2 * HOUR, 500)])
        self.stored = {guid(2)}
        for _ in range(3):
            summary = self.run_pass("send", code=gr.COMPLETE)
            self.assertEqual([self.result(n) for n in (1, 2, 3, 4)], ["replay", "stored", "replay", "replay"])
            self.now += HOUR
        self.assertEqual((summary["open_gaps"], summary["results"]["replay"], self.gh.posts), (0, 3, []))
        self.assertEqual(self.metric("replay"), 3)
        self.assertEqual({gap["result"] for gap in self.gaps()}, {"replay"})

    def test_stored_although_cut_is_not_sent(self):
        self.gh.repo("o/a", [delivery(1, HOUR, 0), delivery(2, HOUR)])
        self.stored = {guid(1)}
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual((self.result(1), self.result(2)), ("stored", "sent"))
        self.assertEqual(self.gh.posts, ["repos/o/a/hooks/7/deliveries/1002/attempts"])

    def test_an_attempt_younger_than_15_minutes_is_left_out_but_not_forgotten(self):
        self.gh.repo("o/a", [delivery(1, 14 * MINUTE)])
        summary = self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual((summary["open_gaps"], summary["results"]["waiting"]), (0, 1))
        self.assertEqual((self.asked, self.gh.posts), ([], []))
        self.now += 2 * MINUTE
        self.gh.pages["o/a"] = ([],)  # even if GitHub no longer lists it
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual(len(self.gh.posts), 1)

    def test_a_failed_or_short_lookup_is_unknown_and_sends_nothing(self):
        good = {"schema": gr.LOOKUP_SCHEMA, "asked": 2, "stored": {}, "pending": 0}
        replies = [(255, json.dumps(good).encode()), (0, b""), (0, b"{"), (0, b"[]"), (-1, b"")]
        replies += [(0, json.dumps({**good, **change}).encode()) for change in (
            {"asked": 1}, {"asked": None}, {"schema": "other"}, {"pending": None}, {"pending": -1},
            {"stored": [guid(1)]}, {"stored": {guid(9): "written"}}, {"stored": {guid(1): None}})]
        for number, reply in enumerate(replies):
            with self.subTest(reply=reply):
                self.state_dir = self.root / f"state{number}"
                self.gh.repo("o/a", [delivery(1, HOUR), delivery(2, HOUR)], hook=7)
                self.lookup_reply = reply
                summary = self.run_pass("send", code=gr.UNKNOWN)
                self.assertEqual(summary["reasons"], ["lookup_unknown"])
                self.assertEqual(self.result(1), "unknown")
                self.assertEqual(self.gh.posts, [])
        self.lookup_reply = None  # the open GUIDs were kept: a good lookup resolves them
        self.gh.pages["o/a"] = ([],)
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual(len(self.gh.posts), 2)

    def test_lookups_are_split_and_one_failed_part_fails_all(self):
        self.gh.repo("o/a", [delivery(n, HOUR) for n in range(5)])
        self.run_pass("report", "--lookup-batch", "2", code=gr.COMPLETE)
        self.assertEqual([len(part) for part in self.asked], [2, 2, 1])

    def test_only_what_event_and_action_prove_is_ignored(self):
        cases = {("ping", None): "ignored", ("workflow_run", "in_progress"): "ignored",
                 ("pull_request", "enqueued"): "ignored", ("release", "created"): "ignored",
                 ("check_run", "created"): "gap", ("workflow_run", "completed"): "gap",
                 ("push", None): "gap", ("unheard_of", "x"): "gap", ("repository_dispatch", "Free text"): "gap"}
        self.gh.repo("o/a", [delivery(n, HOUR, event=event, action=action)
                             for n, (event, action) in enumerate(cases)])
        self.run_pass(code=gr.COMPLETE)
        for number, (case, expected) in enumerate(cases.items()):
            with self.subTest(case=case):
                self.assertEqual(self.result(number), expected)
        self.assertNotIn("Free text", (self.root / "report.json").read_text())

    def test_older_than_72_hours_is_expired_and_not_sent(self):
        self.gh.repo("o/a", [delivery(1, 71 * HOUR)])
        self.run_pass(code=gr.COMPLETE)
        self.now += 2 * HOUR
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual((self.result(1), self.gh.posts), ("expired", []))
        self.assertEqual(self.metric("expired"), 1)
        self.now += 5 * 24 * HOUR  # past 7 days: forgotten
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual((self.state()["guids"], self.gh.posts), ({}, []))

    def test_the_original_delivery_is_the_one_sent_again(self):
        self.gh.repo("o/a", [delivery(1, HOUR, ident=99, redelivery=True), delivery(1, 2 * HOUR, ident=11),
                             delivery(2, HOUR, ident=98, redelivery=True)])  # original not listed
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual(self.gh.posts, ["repos/o/a/hooks/7/deliveries/11/attempts"])
        self.assertEqual(self.result(2), "gap")


class SendingTests(Base):
    def test_a_closed_pull_request_goes_first_then_oldest_first(self):
        self.gh.repo("o/a", [delivery(1, HOUR, event="pull_request", action="closed"),
                             delivery(2, 2 * HOUR, event="pull_request", action="closed"),
                             delivery(3, 3 * HOUR, event="pull_request", action="opened"),
                             delivery(4, 4 * HOUR, event="issues", action="closed")])
        self.run_pass("send", "--max-sends", "3", code=gr.COMPLETE)
        self.assertEqual([int(path.split("/")[-2]) - 1000 for path in self.gh.posts], [2, 1, 4])

    def test_25_per_pass_oldest_first_12_seconds_apart(self):
        self.gh.repo("o/a", [delivery(n, HOUR + n * MINUTE) for n in range(30)])
        summary = self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual([int(path.split("/")[-2]) - 1000 for path in self.gh.posts], list(range(29, 4, -1)))
        self.assertEqual(self.sleeps, [gr.PROBE_POLL] * 3 + [12] * 24)
        self.assertEqual((summary["posted"], summary["accepted"], summary["open_gaps"]), (25, 25, 30))
        self.assertEqual(self.metric("sent"), 25)

    def test_two_tries_over_several_passes_then_gave_up(self):
        self.gh.repo("o/a", [delivery(1, HOUR)])
        for answer in (202, 502, 202, 202):
            self.gh.post_status = answer
            self.run_pass("send", code=gr.COMPLETE)
            self.run_pass("send", code=gr.COMPLETE)  # at once again: the last try has not settled
            self.now += HOUR
        self.assertEqual(len(self.gh.posts), 2)
        self.assertEqual(self.result(1), "gave_up")
        self.assertEqual(self.metric("gave_up"), 1)
        self.stored = {guid(1)}  # proof that arrives late still closes it
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual(self.result(1), "stored")

    def test_an_unclear_answer_counts_as_a_try(self):
        for answer in (0, 500, 409, 422):
            with self.subTest(answer=answer):
                self.state_dir = self.root / f"state{answer}"
                self.gh.repo("o/a", [delivery(1, HOUR)], hook=7)
                self.gh.post_status = answer
                self.assertEqual(self.run_pass("send", code=gr.COMPLETE)["accepted"], 0)
                self.assertEqual(self.state()["guids"][guid(1)]["tries"], 1)

    def test_a_crash_between_intent_and_post_uses_a_try(self):
        class Crash(BaseException):
            pass

        def crash(path):
            self.assertEqual(self.state()["guids"][guid(1)]["tries"], len(self.gh.posts))  # durable first
            raise Crash
        self.gh.repo("o/a", [delivery(1, HOUR)])
        self.gh.on_post = crash
        for _ in range(2):
            with self.assertRaises(Crash):
                self.run_pass("send")
            self.now += HOUR
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual((len(self.gh.posts), self.result(1)), (2, "gave_up"))

    def test_nothing_is_posted_when_the_intent_cannot_be_written(self):
        self.gh.repo("o/a", [delivery(1, HOUR)])
        self.run_pass(code=gr.COMPLETE)
        normal = gr.State.save

        def full_disk(state):
            if any(entry["tries"] for entry in state.guids.values()):
                raise OSError(28, SECRET)
            normal(state)
        with mock.patch.object(gr.State, "save", full_disk):
            with contextlib.suppress(AssertionError):  # an internal error prints no summary line
                self.run_pass("send")
        self.assertEqual(self.gh.posts, [])
        self.assertIn("internal error: OSError", self.err)
        self.assertNotIn(SECRET, self.err)

    def test_the_post_answer_is_no_proof_a_later_pass_is(self):
        self.gh.repo("o/a", [delivery(1, HOUR), delivery(2, HOUR)])
        summary = self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual((summary["results"]["sent"], summary["open_gaps"]), (2, 2))
        self.now += HOUR
        self.gh.pages["o/a"] = ([delivery(1, 0, 202, ident=50, redelivery=True),
                                 delivery(2, 0, 409, ident=51, redelivery=True)],)
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual((self.result(1), self.result(2)), ("delivered", "replay"))
        self.assertEqual(len(self.gh.posts), 2)

    def test_403_and_429_stop_sending_without_a_retry(self):
        for status in (403, 429):
            with self.subTest(status=status):
                self.state_dir = self.root / f"state{status}"
                self.gh.repo("o/a", [delivery(1, HOUR), delivery(2, 2 * HOUR)], hook=7)
                self.gh.post_status = status
                self.gh.calls.clear()
                summary = self.run_pass("send", code=gr.PARTIAL)
                self.assertEqual(summary["reasons"], [f"stopped_http_{status}"])
                self.assertEqual(len(self.gh.posts), 1)

    def test_quota_floor_stops_sending_before_a_try_is_used(self):
        self.gh.repo("o/a", [delivery(1, HOUR), delivery(2, 2 * HOUR)])
        self.gh.remaining = lambda: 102 - len(self.gh.calls)  # the first POST answers 99
        summary = self.run_pass("send", code=gr.PARTIAL)
        self.assertEqual(summary["reasons"], ["stopped_quota_floor"])
        self.assertEqual(len(self.gh.posts), 1)
        self.assertEqual([self.state()["guids"][guid(n)]["tries"] for n in (1, 2)], [0, 1])


class ChoiceTests(Base):
    """Only named event kinds, and only listed GUIDs, may be asked for. No network."""

    def setUp(self):
        super().setUp()
        self.gh.repo("o/a", [delivery(1, HOUR, event="push", action=None),
                             delivery(2, 2 * HOUR, event="pull_request", action="opened"),
                             delivery(3, 3 * HOUR, event="check_run", action="completed"),
                             delivery(4, 4 * HOUR, event="workflow_run", action="completed"),
                             delivery(5, 5 * HOUR, event="pull_request", action="closed")], hook=7)

    def posted(self):
        return [int(path.split("/")[-2]) - 1000 for path in self.gh.posts]

    def tries(self):
        return {n: self.state()["guids"][guid(n)]["tries"] for n in range(1, 6)}

    def listed(self, *numbers):
        path = self.root / "guids"
        path.write_text("".join(f"{guid(n)}\n" for n in numbers))
        return "--only-guids", str(path)

    def refuses(self, mode, *options):
        """Exit 2 before anything is read, asked for or written."""
        def forbidden(*args, **kwargs):
            self.fail("a refused command must not act")
        (self.root / "repos").write_text("o/a\n")
        argv = ["run", "--mode", mode, "--url", URL, "--repos", str(self.root / "repos"),
                "--state", str(self.state_dir), "--prometheus", "http://metrics.example", "--max-pending", "100",
                *options, "--lookup-command", *LOOKUP]
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(SystemExit) as caught:
                gr.main(argv, run=forbidden, get=forbidden, clock=lambda: NOW, sleep=forbidden)
        self.assertEqual((caught.exception.code, out.getvalue()), (2, ""))
        self.assertFalse(self.state_dir.exists())
        return err.getvalue()

    def test_only_named_kinds_are_sent_and_the_others_keep_their_tries(self):
        # Without the choice the probe would be the closed pull request, then the oldest check event.
        self.gh.pages["o/a"] = (self.gh.pages["o/a"][0][:4],)
        summary = self.run_pass("send", "--events", "push,pull_request", code=gr.COMPLETE)
        self.assertEqual(self.posted(), [2, 1])
        self.assertEqual([self.result(n) for n in (1, 2, 3, 4)], ["sent", "sent", "gap", "gap"])
        self.assertEqual([self.state()["guids"][guid(n)]["tries"] for n in (3, 4)], [0, 0])
        self.assertEqual((summary["open_gaps"], summary["open_gaps_other_kind"]), (4, 2))
        self.assertEqual(self.metric("open_gaps"), 4)  # reading, report and metrics cover every kind
        self.assertEqual({gap["event"] for gap in self.gaps()},
                         {"push", "pull_request", "check_run", "workflow_run"})

    def test_the_probe_is_of_a_named_kind_although_another_one_has_fewer_tries(self):
        self.run_pass("send", "--events", "push", code=gr.COMPLETE)
        self.now += HOUR
        self.run_pass("send", "--events", "push", code=gr.COMPLETE)
        self.assertEqual(self.posted(), [1, 1])
        self.assertEqual(self.tries(), {1: 2, 2: 0, 3: 0, 4: 0, 5: 0})

    def test_no_request_at_all_when_no_named_kind_is_due(self):
        summary = self.run_pass("send", "--events", "issues,release", code=gr.COMPLETE)
        self.assertEqual((self.gh.posts, self.queries, self.sleeps), ([], [], []))
        self.assertEqual((summary["posted"], summary["open_gaps_other_kind"]), (0, 5))

    def test_all_means_every_kind(self):
        summary = self.run_pass("send", "--events", "all", code=gr.COMPLETE)
        self.assertEqual(self.posted(), [5, 4, 3, 2, 1])
        self.assertEqual(summary["open_gaps_other_kind"], 0)

    def test_send_and_plan_refuse_without_kinds_or_without_a_limit(self):
        for mode in ("send", "plan"):
            for options, missing in ((("--max-sends", "5"), "--events"), (("--events", "push"), "--max-sends"),
                                     ((), "--events, --max-sends")):
                with self.subTest(mode=mode, options=options):
                    self.assertIn(f"--mode {mode} needs {missing}\n", self.refuses(mode, *options))

    def test_an_unknown_or_empty_name_is_refused(self):
        for names in ("", ",", "push,", ",push", "pushes", "push,nothing", "push, pull_request", "Push", "ALL",
                      "all,push", "*"):
            for mode in ("send", "plan", "report"):
                with self.subTest(names=names, mode=mode):
                    self.refuses(mode, "--events", names, "--max-sends", "5")

    def test_report_mode_needs_no_choice_and_covers_every_kind(self):
        self.assertIsNone(self.run_pass("report", code=gr.COMPLETE)["open_gaps_other_kind"])
        everything = self.gaps()
        summary = self.run_pass("report", "--events", "push", *self.listed(1), code=gr.COMPLETE)
        self.assertEqual((self.gaps(), len(everything), summary["open_gaps_other_kind"]), (everything, 5, 4))

    def test_a_listed_guid_is_sent_only_if_its_kind_is_named_too(self):
        # 1 and 5 are of a named kind but not in the file. 1 is newer than all that are.
        summary = self.run_pass("send", "--events", "push,pull_request", *self.listed(3, 2), code=gr.COMPLETE)
        self.assertEqual(self.posted(), [2])
        self.assertEqual(self.tries(), {1: 0, 2: 1, 3: 0, 4: 0, 5: 0})
        self.assertEqual(summary["not_chosen"], {guid(3): "other_kind"})

    def test_a_new_gap_that_is_not_in_the_file_is_never_sent(self):
        options = "--events", "push,pull_request", *self.listed(2, 5)
        self.run_pass("send", *options, code=gr.COMPLETE)
        self.now += HOUR
        self.gh.pages["o/a"] = ([delivery(6, 0, event="push", action=None),
                                 delivery(7, 0, event="pull_request", action="closed")],)
        self.now += HOUR
        self.run_pass("send", *options, code=gr.COMPLETE)
        self.assertEqual(sorted(self.posted()), [2, 2, 5, 5])
        self.assertEqual([self.state()["guids"][guid(n)]["tries"] for n in (1, 6, 7)], [0, 0, 0])

    def test_each_listed_guid_that_is_not_chosen_has_a_state(self):
        self.gh.pages["o/a"] = ([delivery(1, HOUR, event="push"), delivery(2, HOUR, 404, event="push"),
                                 delivery(3, HOUR, 409, event="push"), delivery(4, MINUTE, event="push"),
                                 delivery(5, HOUR, ident=55, redelivery=True, event="push"),
                                 delivery(6, HOUR, event="push"), delivery(7, HOUR, 202, event="push"),
                                 delivery(9, HOUR, 202, ident=99, redelivery=True, event="push"),
                                 delivery(9, 2 * HOUR, event="push")],)
        self.stored = {guid(6)}
        summary = self.run_pass("send", "--events", "push", *self.listed(*range(1, 10)), code=gr.COMPLETE)
        self.assertEqual(self.posted(), [1])
        self.assertEqual(summary["not_chosen"], {
            guid(2): "answered", guid(3): "replay", guid(4): "waiting", guid(5): "no_original",
            guid(6): "stored", guid(7): "not_found", guid(8): "not_found", guid(9): "delivered"})

    def test_a_missing_empty_bad_or_too_long_file_is_refused(self):
        path = self.root / "guids"
        for text in (None, "", "\n", f"{guid(1)}\n\n", f"{guid(1)}\nx\n", f" {guid(1)}\n", f"# note\n{guid(1)}\n",
                     f"{guid(1)}\n{guid(1)}\n", "\u00e9\n", "".join(f"{guid(n)}\n" for n in range(4))):
            path.unlink(missing_ok=True)
            if text is not None:
                path.write_text(text)
            for mode in ("send", "plan"):
                with self.subTest(text=text, mode=mode):
                    said = self.refuses(mode, "--events", "push", "--max-sends", "3", "--only-guids", str(path))
                    self.assertIn("--only-guids: ", said)
                    self.assertNotIn(guid(1), said)
        self.refuses("send", "--events", "push", "--max-sends", "3", "--only-guids", str(self.root))

    def test_plan_and_the_next_send_choose_the_same_list(self):
        for number, (options, order) in enumerate((
                (("--events", "all"), [5, 4, 3, 2, 1]), (("--events", "all", "--max-sends", "2"), [5, 4]),
                (("--events", "push,pull_request"), [5, 2, 1]),
                (("--events", "push,pull_request", *self.listed(1, 2, 3)), [2, 1]))):
            with self.subTest(options=options):
                self.state_dir = self.root / f"state{number}"
                self.run_pass("send", "--events", "pull_request", "--max-sends", "1", code=gr.COMPLETE)
                self.now += HOUR  # 5 has one try now, so it is not the probe while there is another
                self.gh.calls.clear()
                plan = self.run_pass("plan", *options, code=gr.COMPLETE)
                self.assertEqual({method for method, _ in self.gh.calls}, {"GET"})
                self.run_pass("send", *options, code=gr.COMPLETE)
                self.assertEqual(plan["would_send"], [guid(n) for n in self.posted()])
                self.assertEqual(sorted(self.posted()), sorted(order))

    def test_plan_changes_neither_state_nor_metrics(self):
        plan = self.run_pass("plan", "--events", "push,pull_request", code=gr.COMPLETE)
        self.assertEqual((plan["would_send"], plan["posted"]), ([guid(5), guid(2), guid(1)], 0))
        self.assertEqual((self.state()["guids"], self.state()["hooks"]), ({}, {}))  # a first use, as before it
        self.assertFalse((self.root / "m.prom").exists())
        self.assertEqual(len(self.gaps()), 5)
        self.run_pass("report", code=gr.COMPLETE)
        files = [self.state_dir / "state.json", self.root / "m.prom"]
        before = [path.read_bytes() for path in files]
        self.now += 5 * MINUTE
        self.run_pass("plan", code=gr.COMPLETE)
        self.series["last_accepted"] = [NOW - HOUR]  # a silence starts a wait, but not from a plan
        self.assertEqual(self.run_pass("plan", code=gr.PARTIAL)["reasons"], ["gate_silent"])
        self.assertEqual([path.read_bytes() for path in files], before)
        self.assertEqual((self.gh.posts, self.sleeps), ([], []))

    def test_plan_names_the_closed_gate_and_still_prints_the_list(self):
        def check(code, reason):
            plan = self.run_pass("plan", "--events", "push", code=code)
            self.assertEqual((plan["reasons"], plan["would_send"], self.gh.posts), ([reason], [guid(1)], []))
        self.pending = 100
        check(gr.PARTIAL, "gate_pending")
        self.pending = 0
        with mock.patch.dict(self.series, {"increase(": [1]}):
            check(gr.PARTIAL, "gate_receiver")
        with mock.patch.dict(self.series, {"count(": OSError()}):
            check(gr.UNKNOWN, "prometheus_unknown")
        accepted, self.accepted_now = self.accepted_now, []
        check(gr.UNKNOWN, "accepted_unknown")
        self.accepted_now = accepted
        self.gh.remaining = 99
        self.assertEqual(self.run_pass("plan", code=gr.UNKNOWN)["would_send"], [])  # stopped while reading
        self.gh.remaining = 400
        self.series["last_accepted"] = [NOW - HOUR]
        self.run_pass("send", "--events", "push", code=gr.PARTIAL)  # this one does start the wait
        check(gr.PARTIAL, "wait_after_silence")

    def test_plan_builds_no_sender(self):
        with mock.patch.object(gr, "SendingGitHub", side_effect=AssertionError("built in plan mode")):
            self.run_pass("plan", code=gr.COMPLETE)


class GateTests(Base):
    def blocked(self, code, reason):
        self.state_dir = Path(tempfile.mkdtemp(dir=self.root)) / "state"
        self.gh.repo("o/a", [delivery(1, HOUR)], hook=7)
        summary = self.run_pass("send", code=code)
        self.assertEqual(summary["reasons"], [reason])
        self.assertEqual(self.gh.posts, [])
        self.assertEqual(self.state()["guids"][guid(1)]["tries"], 0)
        self.assertEqual(self.metric("last_success_timestamp_seconds"), 0)

    def test_pending_must_be_below_the_limit(self):
        self.pending = 100
        self.blocked(gr.PARTIAL, "gate_pending")
        self.pending = 99
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual(len(self.gh.posts), 1)

    def test_recent_receiver_trouble_closes_the_gate(self):
        self.series["increase("] = [0, 1.02]
        self.blocked(gr.PARTIAL, "gate_receiver")

    def test_a_series_that_began_inside_the_window_closes_the_gate(self):
        self.series[" unless "] = [1]  # increase() has no result for it
        self.blocked(gr.PARTIAL, "gate_receiver")

    def test_the_queries_name_every_trouble_verdict(self):
        self.gh.repo("o/a", [delivery(1, HOUR)])
        self.run_pass("send", code=gr.COMPLETE)
        selector = ('camayoc_github_ingress_requests_total'
                    '{verdict=~"deadline|busy|spool_full|spool_error|spool_uncertain"}')
        accepted = 'camayoc_github_ingress_requests_total{verdict="accepted"}'
        both = f"camayoc_github_ingress_last_accepted_timestamp_seconds or {accepted}"
        self.assertEqual(self.queries, ["count(camayoc_github_ingress_requests_total)",
                                        both, f"increase({accepted}[10m])", f"{accepted} unless {accepted} offset 10m",
                                        f"increase({selector}[5m])", f"{selector} unless {selector} offset 5m",
                                        both, both, both, both])  # before the probe, and three looks for it

    def test_a_missing_verdict_is_zero_only_if_the_metric_exists(self):
        self.series["count("] = []
        self.blocked(gr.UNKNOWN, "receiver_metric_unknown")

    def test_every_unreadable_gate_is_unknown(self):
        def answer(**change):
            return json.dumps({"status": "success", "data": {"resultType": "vector", "result": []}, **change}).encode()
        broken = [OSError(SECRET), TimeoutError(), b"", b"not json", b"[]", answer(status="error"),
                  answer(warnings=["partial"]), answer(data={"resultType": "matrix", "result": []}),
                  answer(data={"resultType": "vector", "result": [{"metric": {}, "value": [0, "NaN"]}]}),
                  answer(data={"resultType": "vector", "result": [{"metric": {}, "value": []}]}),
                  answer(data={"resultType": "vector", "result": [{"metric": None, "value": [0, "1"]}]})]
        for kind in self.series:
            for reply in broken:
                with self.subTest(kind=kind, reply=reply):
                    with mock.patch.dict(self.series, {kind: reply}):
                        self.blocked(gr.UNKNOWN, "prometheus_unknown")


class SilenceTests(Base):
    """Nothing reaches the receiver, so it counts no trouble either."""

    def setUp(self):
        super().setUp()
        self.gh.repo("o/a", [delivery(n, HOUR + n * MINUTE) for n in range(3)], hook=7)

    def tries(self):
        return [self.state()["guids"][guid(n)]["tries"] for n in range(3)]

    def refused(self, code, reason):
        summary = self.run_pass("send", code=code)
        self.assertEqual((summary["reasons"], self.gh.posts, self.tries()), ([reason], [], [0, 0, 0]))
        self.assertIn(f'camayoc_github_redelivery_reason{{reason="{reason}"}} 1', (self.root / "m.prom").read_text())
        self.assertEqual(json.loads((self.root / "report.json").read_text())["reasons"], [reason])

    def test_a_silent_receiver_closes_the_gate(self):
        self.series["last_accepted"] = [NOW - 10 * MINUTE - 1]
        self.refused(gr.PARTIAL, "gate_silent")
        self.assertEqual(self.metric("seconds_since_accepted"), 601)
        self.assertEqual(json.loads((self.root / "report.json").read_text())["seconds_since_accepted"], 601)
        self.assertEqual(self.state()["send_not_before"], NOW + 20 * MINUTE)

    def test_the_limit_is_an_argument_and_the_newest_value_of_one_receiver_counts(self):
        old, new = {"instance": "a", "job": "x"}, {"instance": "a", "job": "y"}
        self.accepted_now = lambda: [(old, 900), (new, 3 + self.now - NOW)]
        self.series["accepted increase("] = [(old, 0), (new, 3)]
        self.series["last_accepted"] = lambda: [(old, NOW - HOUR), (new, self.now - 90)]
        self.assertEqual(self.run_pass("send", "--max-silence-minutes", "1", code=gr.PARTIAL)["reasons"], ["gate_silent"])
        self.assertIn("[1m]", self.queries[2])
        self.now += 20 * MINUTE
        self.series["last_accepted"] = lambda: [(old, NOW - HOUR), (new, self.now)]
        self.run_pass("send", "--max-silence-minutes", "1", code=gr.COMPLETE)
        self.assertEqual(self.tries(), [1, 1, 1])

    def test_what_another_receiver_accepted_does_not_open_the_gate(self):
        one, other = {"instance": "a"}, {"instance": "b"}
        self.series["last_accepted"] = [(one, NOW - 5)]  # started 5 seconds ago
        self.accepted_now = []
        self.series["accepted increase("] = self.series["accepted unless "] = [(other, 3)]
        self.refused(gr.PARTIAL, "gate_silent")
        self.state_dir = self.root / "both"
        self.accepted_now = [(other, 3)]  # it is still there: which one is ours?
        self.refused(gr.UNKNOWN, "last_accepted_unknown")

    def test_no_probe_without_a_counter_to_compare_with(self):
        self.accepted_now = []
        self.refused(gr.UNKNOWN, "accepted_unknown")
        self.assertNotIn("send_not_before", self.state())

    def test_a_restarted_receiver_that_accepted_nothing_is_silent(self):
        self.series["last_accepted"] = [NOW - 5]  # its start time
        for increase, began in (([], []), ([0], [0])):
            with self.subTest(increase=increase):
                self.series.update({"accepted increase(": increase, "accepted unless ": began})
                self.state_dir = self.root / f"state{len(increase)}"
                self.refused(gr.PARTIAL, "gate_silent")

    def test_a_restarted_receiver_that_accepted_one_is_open(self):
        self.series.update({"accepted increase(": [], "accepted unless ": [1]})
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual(self.tries(), [1, 1, 1])

    def test_no_two_or_future_values_are_unknown(self):
        for number, answer in enumerate(([], [NOW, NOW], [({"instance": "a"}, NOW), ({"instance": "b"}, NOW)],
                                         [NOW + 61], [NOW + 1e6])):
            with self.subTest(answer=answer):
                self.state_dir = self.root / f"state{number}"
                self.series["last_accepted"] = answer
                self.refused(gr.UNKNOWN, "last_accepted_unknown")
                self.assertNotIn("seconds_since_accepted", (self.root / "m.prom").read_text())
                self.assertNotIn("send_not_before", self.state())
        self.series["last_accepted"] = lambda: [self.now + 60]  # a clock slightly ahead
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual(self.metric("seconds_since_accepted"), 0)

    def test_the_rest_waits_until_the_probe_is_in_the_spool(self):
        self.series["last_accepted"] = [NOW - MINUTE]
        self.gh.on_post = lambda path: self.assertEqual(
            self.state().get("send_not_before"), NOW + 20 * MINUTE if len(self.gh.posts) == 1 else None)
        asked = self.execute

        def execute(argv, data, timeout):
            if argv[0] != "gh" and self.gh.posts:
                self.assertEqual((len(self.gh.posts), data.decode()), (1, guid(2) + "\n"))
                self.assertLessEqual(timeout, gr.PROBE_CALL)
                self.stored = {guid(2)} if self.now >= NOW + 30 else {}
            return asked(argv, data, timeout)
        with mock.patch.object(self, "execute", execute):
            self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual(self.sleeps, [gr.PROBE_POLL] * 6 + [12] * 2)
        self.assertEqual(self.tries(), [1, 1, 1])
        self.assertNotIn("send_not_before", self.state())

    def looks(self, *looks, before=(3, -60)):
        """Send with an empty spool. Look N for the probe sees looks[N], later ones the last.

        A look is (counter, last accepted relative to NOW[, labels]), or None for no series.
        """
        def look():
            sample = looks[min(len(self.sleeps), len(looks)) - 1] if self.gh.posts else before
            return sample and (*sample, {})[:3]
        self.series["last_accepted"] = lambda: [(look()[2], NOW + look()[1])] if look() else []
        self.accepted_now = lambda: [(look()[2], look()[0])] if look() and look()[0] is not None else []
        self.state_dir = Path(tempfile.mkdtemp(dir=self.root)) / "state"
        self.now, self.sleeps = NOW, []
        self.gh.calls.clear()
        return self.run_pass("send")

    def test_the_table_of_counter_states(self):
        """Each row of the runbook's table: may the rest be sent? Only after two rises."""
        other = {"instance": "b"}
        newer = (4, 1), (5, 6), (6, 11)
        for name, looks, released in (
                ("same", [(3, -60)], False),
                ("newer once", [(3, -60), (4, 6)], False),
                ("newer once, late", [(4, 1)], False),
                ("newer, first look does not count", [(4, 1), (5, 6)], False),
                ("newer twice", newer, True),
                ("newer twice after an equal look", [(3, -60), (4, 6), (4, 6), (5, 16)], True),
                ("older", [(2, -90), *newer], False),
                ("reset, nothing accepted", [(0, 2), (0, 2)], False),
                ("reset, no series", [(None, 2)], False),
                ("reset, then counting", [(1, 2), (2, 7), (3, 12), (4, 17), (5, 22), (6, 27)], False),
                ("reset between two rises", [(3, -60), (4, 6), (1, 11), (5, 16), (6, 21)], False),
                ("missing", [None], False),
                ("missing, then newer once", [None, (4, 6), (5, 11)], False),
                ("missing, then newer twice", [None, (4, 6), (5, 11), (6, 16)], True),
                ("other receiver", [(4, 1, other), (5, 6, other), (6, 11, other)], False),
                ("other receiver for one look", [(3, -60, other), *newer], False),
                ("counter only", [(4, -60), (5, -60), (6, -60)], False),
                ("time only", [(3, 2), (3, 7), (3, 12)], False),
                ("time only, then newer", [(3, 2), *newer], False),
                ("time goes back", [(4, -61), *newer], False),
                ("future", [(4, 90), (5, 95), (6, 100)], False)):
            with self.subTest(name=name):
                summary = self.looks(*looks)
                self.assertEqual(summary["reasons"], [] if released else ["probe_not_arrived"])
                self.assertEqual(self.tries(), [1, 1, 1] if released else [0, 0, 1])
                self.assertEqual(summary["posted"], 3 if released else 1)
                self.assertEqual("send_not_before" in self.state(), not released)

    def test_each_counter_state_has_its_name(self):
        one, other = frozenset({("instance", "a")}), frozenset({("instance", "b")})
        before = gr.Receiver(one, 3, 100)
        for after, name in ((None, "missing"), (gr.Receiver(one, None, 200), "missing"),
                            (gr.Receiver(other, 9, 200), "other_receiver"), (gr.Receiver(one, 3, 100), "same"),
                            (gr.Receiver(one, 4, 101), "newer"), (gr.Receiver(one, 2, 90), "older"),
                            (gr.Receiver(one, 2, 100), "older"), (gr.Receiver(one, 0, 101), "reset"),
                            (gr.Receiver(one, 3, 101), "unclear"), (gr.Receiver(one, 4, 100), "unclear"),
                            (gr.Receiver(one, 4, 99), "unclear"), (gr.Receiver(one, 3, 99), "unclear")):
            with self.subTest(after=after):
                self.assertEqual(gr.counter_state(before, after), name)
        self.assertEqual(gr.counter_state(gr.Receiver(one, None, 100), gr.Receiver(one, 4, 101)), "missing")

    def test_a_clock_ahead_and_a_value_from_before_the_probe_are_no_arrival(self):
        self.assertEqual(self.looks((3, 2), before=(3, 2))["reasons"], ["probe_not_arrived"])
        self.assertEqual(self.tries(), [0, 0, 1])
        # Accepted before the probe, scraped after it, by a clock 30 seconds ahead.
        self.assertEqual(self.looks((3, -30), (4, 25), before=(3, -30))["reasons"], ["probe_not_arrived"])
        self.assertEqual(self.tries(), [0, 0, 1])

    def test_the_spool_answers_also_when_the_counter_cannot(self):
        def post(path):
            self.stored = {guid(2)}
        self.gh.on_post = post
        for looks in ([(3, -60)], [(0, 2)], [None], [(9, 5, {"instance": "b"})]):
            with self.subTest(looks=looks):
                self.stored = {}
                self.assertEqual(self.looks(*looks)["reasons"], [])
                self.assertEqual(self.tries(), [1, 1, 1])

    def test_the_probe_is_chosen_before_the_limit_cuts(self):
        """Two silences, one request for each pass: no delivery loses both tries."""
        self.accepted_now, self.series["last_accepted"] = [3], lambda: [self.now - MINUTE]
        for tries in ([0, 0, 1], [0, 1, 1], [1, 1, 1]):
            self.assertEqual(self.run_pass("send", "--max-sends", "1", code=gr.PARTIAL)["reasons"],
                             ["probe_not_arrived"])
            self.assertEqual(self.tries(), tries)
            self.now += 25 * MINUTE

    def test_the_limit_counts_every_request_and_a_guid_gets_one_for_each_pass(self):
        self.looks((3, -60))  # guid 2, the oldest, lost one try
        self.assertEqual(self.tries(), [0, 0, 1])
        self.now += 25 * MINUTE
        self.series["last_accepted"], self.accepted_now = lambda: [self.now], lambda: [3 + self.now - NOW]
        self.gh.calls.clear()
        self.assertEqual(self.run_pass("send", "--max-sends", "2", code=gr.COMPLETE)["posted"], 2)
        # The probe has the fewest tries; the other place goes to the oldest.
        self.assertEqual([int(path.split("/")[-2]) - 1000 for path in self.gh.posts], [1, 2])
        self.assertEqual(self.tries(), [0, 1, 2])

    def test_a_probe_that_does_not_arrive_uses_exactly_one_try(self):
        self.series["last_accepted"] = [NOW - MINUTE]
        summary = self.run_pass("send", code=gr.PARTIAL)
        self.assertEqual((summary["reasons"], summary["posted"]), (["probe_not_arrived"], 1))
        self.assertEqual(self.tries(), [0, 0, 1])
        self.assertLessEqual(self.now - NOW, 60)
        self.assertEqual(self.metric("last_success_timestamp_seconds"), 0)
        self.assertIn('reason{reason="probe_not_arrived"} 1', (self.root / "m.prom").read_text())

    def test_answers_that_cannot_be_read_are_no_arrival_and_the_wait_is_bounded(self):
        def post(path):
            self.lookup_reply, self.series["last_accepted"] = (255, b""), OSError(SECRET)
        self.gh.on_post = post
        slow, fetch = self.execute, self.fetch

        def execute(argv, data, timeout):
            self.now += timeout if self.gh.posts and argv[0] != "gh" else 0
            return slow(argv, data, timeout)

        def slow_fetch(url, timeout):
            self.now += timeout if self.gh.posts else 0
            return fetch(url, timeout)
        with mock.patch.object(self, "execute", execute), mock.patch.object(self, "fetch", slow_fetch):
            self.assertEqual(self.run_pass("send", code=gr.PARTIAL)["reasons"], ["probe_not_arrived"])
        self.assertLessEqual(self.now - NOW, 61)
        self.assertEqual(self.tries(), [0, 0, 1])

    def test_a_refusal_by_github_is_no_silence(self):
        self.gh.post_status = 429
        self.run_pass("send", code=gr.PARTIAL)
        self.assertNotIn("send_not_before", self.state())

    def test_an_outage_that_begins_shortly_before_the_pass(self):
        """The line breaks at minute 0; nothing arrives from minute 6 to 19."""
        def minute():
            return (self.now - NOW) / MINUTE

        def accepted():  # one accepted delivery each second, outside the silence
            return [NOW + 6 * MINUTE if 6 <= minute() < 19 else self.now]
        self.series["last_accepted"] = accepted
        self.accepted_now = lambda: [accepted()[0] - NOW + 3]

        self.now = NOW + 8 * MINUTE  # the last accepted delivery is 2 minutes old: the gate is open
        self.assertEqual(self.run_pass("send", code=gr.PARTIAL)["reasons"], ["probe_not_arrived"])
        self.assertEqual((len(self.gh.posts), self.tries()), (1, [0, 0, 1]))

        self.now, self.queries = NOW + 12 * MINUTE, []
        self.assertEqual(self.run_pass("send", code=gr.PARTIAL)["reasons"], ["wait_after_silence"])
        self.assertEqual((len(self.gh.posts), self.tries(), self.queries), (1, [0, 0, 1], []))

        self.now = NOW + 30 * MINUTE
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual(self.tries(), [1, 1, 2])
        # The delivery that lost a try to the silence is not the probe again.
        self.assertEqual([int(path.split("/")[-2]) - 1000 for path in self.gh.posts], [2, 1, 2, 0])
        self.assertNotIn("send_not_before", self.state())

    def test_the_wait_ends_after_20_minutes_and_does_not_touch_report_mode(self):
        self.series["last_accepted"] = [NOW - HOUR]
        self.run_pass("send", code=gr.PARTIAL)
        self.series["last_accepted"] = lambda: [self.now]
        self.now = NOW + 20 * MINUTE - 1
        self.run_pass("report", code=gr.COMPLETE)
        self.refused(gr.PARTIAL, "wait_after_silence")
        self.now = NOW + 20 * MINUTE
        self.run_pass("send", code=gr.COMPLETE)
        self.assertEqual(self.tries(), [1, 1, 1])

    def test_the_newest_attempt_of_any_status_and_repository_is_a_metric(self):
        self.gh.repo("o/b", [delivery(8, 5, 200), delivery(9, HOUR)])
        self.gh.repo("o/c", [delivery(10, 1)])
        self.gh.repo("o/d", [delivery(11, HOUR)])
        self.gh.status = {"o/c": 500}
        self.run_pass(code=gr.PARTIAL)
        self.assertEqual(self.metric("newest_attempt_timestamp_seconds"), NOW - 5)
        self.gh.status = dict.fromkeys(self.gh.hooks, 500)
        self.run_pass(code=gr.UNKNOWN)
        self.assertNotIn("newest_attempt", (self.root / "m.prom").read_text())


class SafetyTests(Base):
    def test_off_does_nothing_at_all(self):
        def forbidden(*args, **kwargs):
            self.fail("mode off must not act")
        for argv in (["run"], ["run", "--state", str(self.state_dir), "--metrics-file", str(self.root / "m"),
                               "--report-file", str(self.root / "r"), "--lookup-command", "x"]):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = gr.main(argv, run=forbidden, get=forbidden, clock=forbidden, sleep=forbidden)
            self.assertEqual((code, json.loads(out.getvalue())), (0, {"mode": "off", "outcome": "off"}))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_report_mode_cannot_post(self):
        self.gh.repo("o/a", [delivery(n, HOUR) for n in range(3)])
        self.run_pass("report", code=gr.COMPLETE)  # the fake fails the test at any call but GET
        self.assertEqual({method for method, _ in self.gh.calls}, {"GET"})
        self.assertEqual(self.queries, [])
        reader = gr.GitHub(self.execute, 100, 60)
        self.assertFalse(hasattr(reader, "redeliver"))
        self.gh.calls.clear()
        for method in ("POST", "PUT", "PATCH", "DELETE", "post"):
            with self.assertRaises(PermissionError):
                reader.request(method, "repos/o/a/hooks/7/deliveries/1/attempts")
        with mock.patch.object(gr, "SendingGitHub", side_effect=AssertionError("built in report mode")):
            self.run_pass("report", code=gr.COMPLETE)

    def test_send_mode_posts_only_redelivery_requests(self):
        sender = gr.SendingGitHub(self.execute, 100, 60)
        for method, path in (("POST", "repos/o/a/hooks"), ("DELETE", "repos/o/a/hooks/7/deliveries/1/attempts"),
                             ("POST", "repos/o/a/hooks/7/deliveries/1/attempts?x=1")):
            with self.assertRaises(PermissionError):
                sender.request(method, path)
        self.assertEqual(self.gh.calls, [])

    def test_a_second_process_changes_nothing(self):
        self.gh.repo("o/a", [delivery(1, HOUR)])
        self.run_pass(code=gr.COMPLETE)
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        self.gh.calls.clear()
        with open(self.state_dir / "lock") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(self.run_pass("send", code=gr.REFUSED)["outcome"], "refused")
        self.assertIn("another pass holds the lock", self.err)
        self.assertEqual(self.gh.calls, [])
        self.assertEqual({path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}, before)

    def test_a_corrupt_unknown_or_missing_state_is_refused(self):
        self.gh.repo("o/a", [delivery(1, HOUR)])
        self.run_pass("send", code=gr.COMPLETE)
        path = self.state_dir / "state.json"
        good, posts = self.state(), len(self.gh.posts)
        entry = good["guids"][guid(1)]
        bad = ["", "{", "[]", "{}", json.dumps({**good, "schema": "other/2"}), json.dumps({**good, "guids": []}),
               json.dumps({**good, "hooks": {"7": "x"}}), json.dumps({**good, "guids": {"x": entry}}),
               json.dumps({**good, "send_not_before": "soon"}), json.dumps({**good, "other": 1})]
        bad += [json.dumps({**good, "guids": {guid(1): {**entry, **change}}}) for change in (
            {"tries": "1"}, {"tries": 0}, {"result": "new"}, {"repo": "../x"}, {"delivery": "1"}, {"extra": 1})]
        self.gh.calls.clear()
        self.now += HOUR
        for text in bad:
            with self.subTest(text=text[:60]):
                path.write_text(text)
                self.run_pass("send", code=gr.REFUSED)
                self.assertEqual(path.read_text(), text)
        path.unlink()
        self.run_pass("send", code=gr.REFUSED)
        self.assertFalse(path.exists())
        self.assertEqual((self.gh.calls, posts), ([], 1))

    def test_a_failed_pass_does_not_renew_the_success_time(self):
        self.gh.repo("o/a", [delivery(1, HOUR)])
        self.run_pass(code=gr.COMPLETE)
        self.now += HOUR
        self.lookup_reply = (1, b"")
        self.run_pass(code=gr.UNKNOWN)
        self.assertEqual(self.metric("last_success_timestamp_seconds"), NOW)
        self.assertEqual(self.metric("open_gaps"), 1)
        self.assertEqual(self.metric("oldest_open_gap_age_seconds"), 2 * HOUR)

    def test_no_output_repeats_a_body_a_header_or_a_guid_out_of_place(self):
        self.gh.repo("o/a", [delivery(1, HOUR)])
        self.gh.repo("o/b")
        self.gh.status = {"o/b": 500}
        self.run_pass("send", code=gr.PARTIAL)
        files = {path.name: path.read_text() for path in self.root.rglob("*") if path.is_file()}
        for name, text in {**files, "stdout": self.out, "stderr": self.err}.items():
            with self.subTest(name=name):
                self.assertNotIn(SECRET, text)
                self.assertNotIn(URL, text)
                if name in ("stdout", "stderr", "m.prom"):
                    self.assertNotIn(guid(1), text)
        self.assertEqual(self.gaps(), [{
            "guid": guid(1), "repo": "o/a", "hook_id": 7, "delivery_id": 1001, "event": "issues",
            "action": "opened", "status": 503, "delivered_at": gr.iso(NOW - HOUR), "result": "sent"}])
        self.assertIn('camayoc_github_redelivery_mode{mode="send"} 1', files["m.prom"])

    def test_file_modes(self):
        self.gh.repo("o/a", [delivery(1, HOUR)])
        old = os.umask(0)
        try:
            self.run_pass(code=gr.COMPLETE)
        finally:
            os.umask(old)
        for path, mode in ((self.state_dir / "state.json", 0o600), (self.root / "report.json", 0o600),
                           (self.root / "m.prom", 0o644), (self.state_dir, 0o700)):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode, path)
        self.assertEqual([path for path in self.root.rglob("*.tmp")], [])

    def test_missing_arguments_and_bad_input_files(self):
        base = ["run", "--url", URL, "--repos", str(self.root / "repos"), "--state", str(self.state_dir)]
        command = ["--lookup-command", "x"]
        for argv in (["run", "--mode", "report"], [*base, "--mode", "report"], [*base, "--mode", "send", *command],
                     [*base, "--mode", "report", "--keep-days", "3", *command],
                     [*base, "--mode", "report", "--max-tries", "0", *command],
                     [*base, "--mode", "report", "--overlap-hours", "0", *command],
                     [*base, "--mode", "report", "--prometheus", "http://u:p@metrics.example", *command]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    gr.main(argv)
                self.assertEqual(caught.exception.code, 2)
        for text in ("", "# none\n", "o/a\nO/A\n", "../a/b\n", "../a\n", "o/..\n", "o/a?x\n"):
            (self.root / "repos").write_text(text)
            with self.subTest(text=text), contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gr.main([*base, "--mode", "report", *command]), gr.REFUSED)
        self.assertFalse(self.state_dir.exists())


class FileTests(unittest.TestCase):
    def test_a_write_is_synced_before_and_after_the_replace(self):
        steps, real = [], {name: getattr(os, name) for name in ("fsync", "replace")}

        def step(name):
            return lambda *args: (steps.append(name), real[name](*args))[1]
        with tempfile.TemporaryDirectory() as root:
            with mock.patch.object(gr.os, "fsync", step("fsync")), mock.patch.object(gr.os, "replace", step("replace")):
                gr.atomic_write(Path(root) / "x", "data", 0o600)
            self.assertEqual((Path(root) / "x").read_text(), "data")
        self.assertEqual(steps, ["fsync", "replace", "fsync"])


class LookupTests(unittest.TestCase):
    """The receiver host's half, as its own process against a real spool."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.path = cls.root / "spool #1.sqlite"
        spool = gi.Spool(str(cls.path))
        cls.addClassCleanup(spool.conn.close)
        for number, state in ((1, "pending"), (2, "written"), (3, "hydrate"), (4, "quarantined")):
            spool.add(guid(number), "issues", {"action": SECRET}, state=state)
        spool.add(guid(5), "issues", {}, verified_webhook=True)
        spool.conn.execute("DELETE FROM deliveries WHERE id=?", (guid(5),))
        cls.spool = spool

    def ask(self, text, path=None):
        return subprocess.run([sys.executable, gr.__file__, "lookup", "--spool", str(path or self.path)],
                              input=text.encode(), capture_output=True)

    def test_states_pending_and_no_body(self):
        before = self.spool.conn.execute("SELECT * FROM deliveries ORDER BY id").fetchall()
        done = self.ask("".join(f"{guid(n)}\n" for n in range(1, 7)))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {
            "schema": gr.LOOKUP_SCHEMA, "asked": 6, "pending": 2,
            "stored": {guid(1): "pending", guid(2): "written", guid(3): "hydrate", guid(4): "quarantined",
                       guid(5): "purged"}})
        self.assertNotIn(SECRET.encode(), done.stdout + done.stderr)
        self.assertEqual(self.spool.conn.execute("SELECT * FROM deliveries ORDER BY id").fetchall(), before)

    def test_it_answers_while_the_receiver_writes(self):
        self.spool.conn.execute("BEGIN IMMEDIATE")
        self.addCleanup(self.spool.conn.execute, "ROLLBACK")
        self.assertEqual(self.ask(guid(2) + "\n").returncode, 0)

    def test_invalid_input_prints_no_json(self):
        many = "".join(f"{guid(n)}\n" for n in range(gr.MAX_GUIDS + 1))
        for text in ("x\n", f"{guid(1)}\n\n", f"{guid(1)}\n{guid(1)}\n", f"{guid(1)} {guid(2)}\n",
                     "' OR 1=1 --\n", "\u00e9\n", many):
            with self.subTest(text=text[:50]):
                done = self.ask(text)
                self.assertEqual((done.returncode, done.stdout), (gr.REFUSED, b""))
        self.assertEqual(self.ask(many[:-len(guid(1)) - 1]).returncode, 0)

    def test_an_unreadable_spool_prints_no_json_and_is_not_created(self):
        garbage = self.root / "garbage"
        garbage.write_bytes(b"not a database" * 100)
        empty = self.root / "empty.sqlite"
        with contextlib.closing(sqlite3.connect(empty)) as db:
            db.execute("CREATE TABLE other (x)")
        for path in (self.root / "missing", garbage, empty):
            done = self.ask(guid(1) + "\n", path)
            self.assertEqual((done.returncode, done.stdout), (gr.UNKNOWN, b""), path)
        self.assertFalse((self.root / "missing").exists())

    def test_both_halves_as_processes(self):
        """The real command line: a `gh` program on PATH and the real lookup."""
        (self.root / "bin").mkdir()
        gh = self.root / "bin" / "gh"
        gh.write_text(f"""#!{sys.executable}
import json, sys, time
assert sys.argv[1:5] == ["api", "-i", "-X", "GET"], sys.argv
sys.stderr.write({SECRET!r})
at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
page = [dict(id=n, guid="00000000-0000-4000-8000-%012d" % n, delivered_at=at, redelivery=False,
             status_code=503, event="issues", action="opened") for n in (2, 9)]
body = [dict(id=7, config=dict(url={URL!r}))] if "deliveries" not in sys.argv[5] else page
print("HTTP/2.0 200 OK\\r\\nX-Ratelimit-Remaining: 400\\r\\nX-Ratelimit-Resource: webhook_deliveries\\r\\n\\r")
print(json.dumps(body))
""")
        gh.chmod(0o755)
        (self.root / "repos").write_text("o/a\n")
        done = subprocess.run(
            [sys.executable, gr.__file__, "run", "--mode", "report", "--url", URL, "--repos", self.root / "repos",
             "--state", self.root / "state", "--report-file", self.root / "report.json", "--lookup-command",
             sys.executable, gr.__file__, "lookup", "--spool", self.path],
            env={**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"}, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["results"]["stored"], 1)
        self.assertEqual([gap["guid"] for gap in json.loads((self.root / "report.json").read_text())["gaps"]],
                         [guid(9)])
        self.assertEqual(done.stderr, "")


if __name__ == "__main__":
    unittest.main()
