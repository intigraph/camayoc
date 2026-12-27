"""The repair replaces exactly the temporary address of a published release."""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import github_ingress as gi
import github_release_address_repair as repair
import planes
from quipu_bin_guard import QUIPU_GITHUB_SERVER, requires_quipu_github_server
from test_github_release_address import BASE, ONT, ROOT, payload

TEMP = BASE + "untagged-00000000000000000001"


def line(node="RE_one", tag="v1.2.0", url=None):
    return {"node_id": node, "tag": tag, "url": url or BASE + tag}


class Input(unittest.TestCase):
    def test_only_a_published_address_that_fits_the_tag(self):
        self.assertEqual(("RE_one", "v1.2.0", BASE + "v1.2.0"), repair.wanted(line()))
        self.assertEqual("a+b", repair.wanted(line(tag="a+b", url=BASE + "a%2Bb"))[1])
        for bad in (line(url=TEMP), line(tag="untagged-1", url=BASE + "untagged-1"), line(url=BASE + "v9"),
                    line(url="https://example.org/releases/tag/v1.2.0"), line(node="x> . } #"),
                    line(tag=""), {"node_id": "RE_one"}, line(url=BASE + 'v1.2.0"')):
            with self.subTest(bad), self.assertRaises(repair.Stop):
                repair.wanted(bad)

    def test_what_is_never_replaced(self):
        for urls, tags, state in (([], [], "not-stored"), ([TEMP], ["v1.1.0"], "tag-differs"),
                                  ([], ["v1.2.0"], "no-address"), ([TEMP, BASE + "v1"], ["v1.2.0"], "several-addresses"),
                                  ([BASE + "v1.2.0"], ["v1.2.0"], "right"),
                                  ([BASE + "v1.1.0"], ["v1.2.0"], "not-a-draft-address"),
                                  ([TEMP.replace("widget", "other")], ["v1.2.0"], "repository-differs"),
                                  ([TEMP], ["v1.2.0"], "replace")):
            with self.subTest(state), mock.patch.object(repair, "stored", return_value=(urls, tags)):
                self.assertEqual(state, repair.judge("RE_one", "v1.2.0", BASE + "v1.2.0")["state"])

    def test_an_incomplete_answer_stops(self):
        for answer in ({}, {"rows": [], "truncated": True}):
            with self.subTest(answer), mock.patch.object(planes, "_post", return_value=answer), \
                    self.assertRaises(repair.Stop):
                repair.stored("RE_one")


@requires_quipu_github_server
class Store(unittest.TestCase):
    free = ("--max-per-hour", 25, "--quiet-minutes", "10-20")

    @classmethod
    def setUpClass(cls):
        """One server for all tests; each test has releases of its own."""
        from test_memory_write_safe_profiles import lab
        cls.enterClassContext(mock.patch.dict(os.environ, QUIPU_BASE_NS=ONT))
        cls.post = staticmethod(cls.enterClassContext(lab(base_ns=ONT, server=QUIPU_GITHUB_SERVER)))
        for path, body in (("/shapes", {"action": "load", "name": "github-test",
                                        "turtle": (ROOT / "shapes/github.shapes.ttl").read_text()}),
                           ("/graph/create", {"graph": gi.graph_iri()})):
            if cls.post(path, body)[0] != 200:
                raise AssertionError(f"{path} refused")

    def setUp(self):
        self.nodes = [f"RE_{self._testMethodName}_{n}" for n in ("one", "two", "three")]
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.updates = 0
        self.clock = 1_800_000_000 // 3600 * 3600 + 1800  # half past, outside the quiet minutes
        self.enterContext(mock.patch.object(repair.time, "time", lambda: self.clock))
        for node in self.nodes:
            draft = gi.episode_for("release", payload("edited", node, draft=True), actor="tester")[0]
            release, = [n for n in draft["nodes"] if n["type"] == "GitHubRelease"]
            release["properties"]["githubUrl"] = TEMP
            self.assertEqual(200, self.post("/episode", draft)[0])
        self.enterContext(mock.patch.object(planes, "_post", self.send))

    def send(self, path, body, *, client, form=False):
        self.updates += path == "/update"
        status, result = self.post(path, body, form=form)
        self.assertEqual(200, status, result)
        return result

    def cli(self, *args) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = repair.main([str(a) for a in args])
        return code, out.getvalue()

    def plan(self) -> tuple[Path, str]:
        source, plan = self.dir / "in.jsonl", self.dir / "plan.json"
        source.write_text("\n".join(json.dumps(line(n)) for n in (*self.nodes, "RE_absent")))
        code, text = self.cli("plan", source, "--out", plan, "--pause", 0)
        self.assertEqual(0, code, text)
        self.assertIn(f"replace\t{self.nodes[0]}\t{TEMP}\t{BASE}v1.2.0\n", text)
        summary = json.loads(text.splitlines()[-1])
        self.assertEqual({"replace": 3, "not-stored": 1}, summary["states"])
        return plan, summary["sha256"]

    def triples(self) -> set:
        rows = self.send("/query", {"query": f"SELECT ?s ?p ?o WHERE {{ GRAPH <{gi.graph_iri()}> {{ ?s ?p ?o }} }}"},
                         client="t")["rows"]
        return {(r["s"], r["p"], str(r["o"])) for r in rows}

    def published(self, node) -> int:
        return self.post("/episode", gi.episode_for("release", payload("published", node), actor="tester")[0])[0]

    def test_plan_check_apply_repeat_and_reverse(self):
        before = self.triples()
        self.assertEqual(400, self.published(self.nodes[0]))
        plan, sha = self.plan()
        apply = ("apply", plan, "--expect-sha256", sha, *self.free, "--actor", "tester", "--pause", 0)
        dry = [self.cli(*args) for args in (("check", plan, "--pause", 0), ("check", plan, "--pause", 0), apply)]
        self.assertEqual({(0, dry[0][1])}, set(dry))  # equal runs print the same
        first = json.loads(dry[0][1])
        self.assertEqual((False, {"planned": 3}, sha), (first["written"], first["states"], first["plan_sha256"]))
        self.assertEqual((0, before), (self.updates, self.triples()))

        self.assertEqual({"replaced": 1}, json.loads(self.cli(*apply, "--confirm", "--limit", 1)[1])["states"])
        self.assertNotEqual(first["result_sha256"], json.loads(self.cli("check", plan, "--pause", 0)[1])["result_sha256"])
        self.assertEqual({"done": 1, "replaced": 2}, json.loads(self.cli(*apply, "--confirm")[1])["states"])
        after = self.triples()
        names = ["aegis:github." + n for n in self.nodes]
        self.assertEqual({(n, "aegis:githubUrl", TEMP) for n in names}, before - after)
        self.assertEqual({(n, "aegis:githubUrl", BASE + "v1.2.0") for n in names}, after - before)
        self.assertEqual({"done": 3}, json.loads(self.cli(*apply, "--confirm")[1])["states"])
        self.assertEqual(3, self.updates)

        back = self.dir / "back.json"
        sha = json.loads(self.cli("reverse", plan, "--out", back)[1])["sha256"]
        self.assertEqual(0, self.cli("apply", back, "--expect-sha256", sha, *self.free, "--actor", "t", "--pause", 0,
                                     "--confirm")[0])
        self.assertEqual(before, self.triples())

    def test_the_hour_and_the_quiet_minutes_hold_across_runs(self):
        plan, sha = self.plan()

        def go(per_hour=2):
            code, text = self.cli("apply", plan, "--expect-sha256", sha, "--max-per-hour", per_hour,
                                  "--quiet-minutes", "10-20", "--actor", "t", "--pause", 0, "--confirm")
            self.assertEqual(0, code, text)
            return json.loads(text)["states"]
        hour = self.clock - 1800
        for minute in (9, 10, 20):  # 9: a write could still run at 10
            self.clock = hour + minute * 60 + 5
            self.assertEqual({"paused": "quiet minutes"}, go())
        self.assertEqual(0, self.updates)
        self.clock = hour + 30 * 60
        self.assertEqual({"replaced": 2, "paused": "hour used up"}, go())
        self.clock += 3599
        self.assertEqual("hour used up", go()["paused"])
        self.clock += 60
        self.assertEqual({"done": 2, "replaced": 1}, go())
        self.assertEqual(3, self.updates)

    def test_writing_needs_both_limits(self):
        plan, sha = self.plan()
        for given in ((), ("--max-per-hour", 25), ("--quiet-minutes", "10-20"),
                      ("--max-per-hour", 0, "--quiet-minutes", "10-20"), ("--max-per-hour", 25, "--quiet-minutes", "x")):
            with self.subTest(given), self.assertRaises(SystemExit):
                self.cli("apply", plan, "--expect-sha256", sha, *given, "--actor", "t", "--confirm")
        self.assertEqual(0, self.updates)

    def write(self, plan, sha, *limits) -> tuple[int, str]:
        return self.cli("apply", plan, "--expect-sha256", sha, *(limits or self.free), "--actor", "t",
                        "--pause", 0, "--confirm")

    def test_a_write_with_a_lost_answer_is_noted_and_counts_after_a_restart(self):
        plan, sha = self.plan()
        log, noted = plan.with_name(plan.name + ".writes"), []

        def lost(path, body, **how):
            if path == "/update":
                noted.extend(json.loads(text)["node_id"] for text in
                             (log.read_text().splitlines() if log.exists() else []))
            answer = self.send(path, body, **how)
            if path == "/update":
                raise planes.PlaneError("no answer")
            return answer
        with mock.patch.object(planes, "_post", lost):
            self.assertEqual(2, self.write(plan, sha)[0])
        self.assertEqual(([self.nodes[0]], 1), (noted, self.updates))  # noted before it was sent
        code, text = self.write(plan, sha, "--max-per-hour", 1, "--quiet-minutes", "10-20")
        self.assertEqual((0, {"done": 1, "paused": "hour used up"}), (code, json.loads(text)["states"]))
        self.assertEqual(1, self.updates)

    def test_it_stops_after_one_write_that_is_not_confirmed(self):
        plan, sha = self.plan()
        good = {"conforms": True, "asserted": 1, "retracted": 1}
        # The first answer is right but nothing was stored: only the read after the write shows it.
        for arrives, answer in ((False, good), (True, good | {"asserted": 2}), (True, good | {"retracted": 0}),
                                (True, good | {"conforms": False})):
            def odd(path, body, **how):
                if path != "/update":
                    return self.send(path, body, **how)
                if arrives:
                    self.send(path, body, **how)
                else:
                    self.updates += 1
                return answer
            self.updates = 0
            with self.subTest(arrives=arrives, answer=answer), mock.patch.object(planes, "_post", odd):
                code, text = self.write(plan, sha)
                self.assertEqual((2, 1), (code, self.updates), text)
                self.assertIn("replacement not confirmed", text)

    def test_the_update_changes_nothing_if_another_address_is_stored(self):
        plan, _ = self.plan()
        rows = repair.load(plan)
        for row, other in zip(rows, (BASE + "untagged-00000000000000000002", None)):
            who = f"{repair.subject(row['node_id'])} <{ONT}githubUrl>"
            graph = f"GRAPH <{gi.graph_iri()}>"
            put = f"INSERT {{ {graph} {{ {who} {json.dumps(other)} }} }} " if other else ""
            self.send("/update", {"actor": "t", "source": "t", "update":
                                  f"DELETE {{ {graph} {{ {who} ?old }} }} {put}WHERE {{ {graph} {{ {who} ?old }} }}"},
                      client="t", form=True)
            self.assertEqual([other] if other else [], repair.stored(row["node_id"])[0])
            before = self.triples()
            with self.subTest(other):
                status, answer = self.post("/update", {"actor": "t", "source": "t", "update": repair.update_for(row)},
                                           form=True)
                self.assertEqual((200, before), (status, self.triples()), answer)
                self.assertEqual((0, 0), (answer["asserted"], answer["retracted"]))

    def test_quiet_minutes_across_the_hour(self):
        plan, sha = self.plan()
        hour = self.clock - 1800

        def go(minute):
            self.clock = hour + minute * 60 + 5
            code, text = self.write(plan, sha, "--max-per-hour", 25, "--quiet-minutes", "59-5", "--limit", 1)
            self.assertEqual(0, code, text)
            return json.loads(text)["states"]
        for minute in (58, 59, 60, 65):  # 58: a write could still run at 59
            with self.subTest(minute):
                self.assertEqual({"paused": "quiet minutes"}, go(minute))
        self.assertEqual(0, self.updates)
        self.assertEqual({"replaced": 1}, go(57))
        self.assertEqual({"done": 1, "replaced": 1}, go(66))

    def test_after_the_repair_the_refused_delivery_is_accepted(self):
        plan, sha = self.plan()
        self.assertEqual(0, self.cli("apply", plan, "--expect-sha256", sha, *self.free, "--actor", "t",
                                     "--pause", 0, "--confirm")[0])
        self.assertEqual([200] * 3, [self.published(n) for n in self.nodes])

    def test_it_stops_when_the_store_or_the_plan_changed(self):
        plan, sha = self.plan()
        apply = (*self.free, "--actor", "t", "--pause", 0, "--confirm")
        self.assertEqual(2, self.cli("apply", plan, "--expect-sha256", "0" * 64, *apply)[0])
        changed = json.loads(plan.read_text())
        changed["releases"][0]["new"] = BASE + "v6"
        other = self.dir / "other.json"
        other.write_text(json.dumps(changed))
        self.assertEqual(2, self.cli("apply", other, "--expect-sha256", sha, *apply)[0])
        self.assertEqual(2, self.cli("plan", self.dir / "in.jsonl", "--out", plan, "--pause", 0)[0])
        row = dict(repair.load(plan)[0], new=BASE + "v7")
        self.send("/update", {"actor": "t", "source": "t", "update": repair.update_for(row)}, client="t", form=True)
        self.updates = 0
        self.assertEqual(1, self.cli("check", plan, "--pause", 0)[0])
        code, text = self.cli("apply", plan, "--expect-sha256", sha, *apply)
        self.assertEqual((2, 0), (code, self.updates), text)


if __name__ == "__main__":
    unittest.main()
