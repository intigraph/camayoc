"""ask_signed_answers_v1 on a disposable Quipu: results, read cost, truncation and timeout."""
import json
import re
import time
import unittest
import urllib.request

import ask_answer_fixture as fx
import ask_answer_reader as reader
from test_ask_signed_answers import QUERY, calls, changed_seen, expected_states, render, states
from test_github_queries import A, SERVER, _guard, lab

GRAPHS = (fx.PROJECT, fx.REQUESTS, fx.ANSWERS)
# Peak allocation by number of Asks. Measured: about 0.1 MB for 1 and 0.55 MB for 50, whatever the graph holds.
BUDGET = {1: 512 * 1024, 50: 2 * 1024 * 1024}


class Store:
    def __init__(self, post):
        self.post, self.log = post, post.db_path.parent / "server.log"
        self.base = "http://" + re.search(r"listening on (\S+)", self.log.read_text()).group(1)
        for graph in GRAPHS:
            self.ok("/graph/create", {"graph": graph})
        self.ok("/queries", QUERY)

    def ok(self, path, body, **kw):
        status, result = self.post(path, body, **kw)
        if status != 200:
            raise AssertionError((path, status, result))
        return result

    def load(self, quads):
        for graph in GRAPHS:
            lines = fx.nquads(graph, quads).splitlines()
            for i in range(0, len(lines), 400):
                body = "\n".join(lines[i:i + 400])
                self.ok("/update", dict(actor="fixture", source="fixture",
                                        update=f"INSERT DATA {{ GRAPH <{graph}> {{ {body} }} }}"), form=True)

    def listing(self, graph=fx.ANSWERS):
        request = urllib.request.Request(f"{self.base}/graphs?graph={graph}", headers={"X-Quipu-Client": "agent-adhoc"})
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response)

    def trust(self):
        graph, = self.listing()["graphs"]
        return dict(fx.TRUST, graph=dict(g=graph["g"], creation=graph["creation"]))

    def ask(self, asks, answers=fx.ANSWERS):
        params = dict(project=fx.PROJECT, requests=fx.REQUESTS, answers=answers)
        params.update({f"ask{i}": ask for i, ask in enumerate(asks, 1)})
        return self.post("/ask", dict(name=QUERY["name"], params=params))

    def cost(self, asks):
        with self.log.open() as log:
            log.seek(0, 2)
            start = time.perf_counter()
            status, result = self.ask(asks)
            elapsed = (time.perf_counter() - start) * 1000
            time.sleep(0.05)
            events = [json.loads(line) for line in log if line.startswith("{")]
        done, = [e for e in events if e.get("event") == "request_complete" and e["path"] == "/ask"]
        assert status == 200, result
        return result, done, elapsed


class AskSignedAnswersEngine(unittest.TestCase):
    maxDiff = None

    def test_every_case_and_absent_graph(self):
        with lab(base_ns=A, server=SERVER) as post:
            store, asks = Store(post), list(fx.want)
            store.load(fx.quads)
            trust = store.trust()
            status, response = store.ask(asks)
            self.assertEqual(status, 200, response)
            got = reader.read(response, render(asks), asks, trust, fx.SEEN, store.listing())
            self.assertEqual({a: (v["state"], v["reason"]) for a, v in got.items()}, fx.want)

            # A graph that does not exist: HTTP 200, every Ask covered, no decision.
            absent = "https://example.test/absent"
            status, response = store.ask(asks, absent)
            self.assertEqual((status, {"decision" in r for r in response["rows"]}), (200, {False}))
            self.assertEqual(response["count"], len(fx.SEEN) + 1)  # two-revisions has two rows
            self.assertEqual(store.listing(absent)["count"], 0)
            for listing, reason in ((store.listing(absent), "graph_not_verified"), (store.listing(), "control_missing")):
                got = reader.read(response, render(asks, answers=absent), asks, trust, fx.SEEN, listing)
                self.assertEqual({(v["state"], v["reason"]) for v in got.values()}, {("unknown", reason)})

    def test_full_call_and_each_changed_fact(self):
        control = fx.TRUST["control"]["ask"]
        with lab(base_ns=A, server=SERVER) as post:
            store, (quads, expected) = Store(post), fx.full_call()
            store.load(fx.quads + quads)
            trust, listing = store.trust(), store.listing()
            seen = dict(fx.SEEN)
            seen.update({s: o for g, s, p, o in quads if p == fx.S + "version"})

            def check(asks, want):
                status, response = store.ask(asks)
                self.assertEqual(status, 200, response)
                got = reader.read(response, render(asks), asks, trust, seen, listing)
                self.assertEqual(fx.summary(got.pop(control)), ("unanswered", None, None, None, [("Yes", 3, 1893456000)]))
                self.assertEqual({a: fx.summary(v) for a, v in got.items()}, want)

            asks = list(expected) + [control]
            self.assertEqual(len(asks), 50)
            check(asks, expected)
            # One of the 49 is not in the store, so its row is missing.
            lost, absent = asks[24], fx.PREFIX + "absent"
            want = {absent if a == lost else a: ("unknown", "not_covered", None, None, []) if a == lost else v
                    for a, v in expected.items()}
            check([absent if a == lost else a for a in asks], want)

            # Loaded only now: the changed facts also make one of the shared Asks unknown.
            parts, (changed, labels) = fx.second_link_without_one_fact("part"), fx.changed_facts()
            store.load(parts + changed)
            labels.update({s: ("second attestation", s) for g, s, p, o in parts if g == fx.PROJECT})
            got = {}
            for asks in calls(labels):
                status, response = store.ask(asks)
                self.assertEqual(status, 200, response)
                got.update(reader.read(response, render(asks), asks, trust, changed_seen(asks), listing))
            self.assertEqual(states(got, labels), expected_states(labels))
            self.assertEqual((got[control]["state"], got[fx.PREFIX + "waiting"]["state"]), ("unanswered", "unknown"))

    def test_cost_follows_the_asks_and_not_the_graph(self):
        with lab(base_ns=A, server=SERVER) as post:
            store, cost, have = Store(post), {}, 0
            for size in (50, 250, 2000):
                start = time.perf_counter()
                store.load(fx.answered(have, size))
                print(f"loaded {size - have} decisions in {time.perf_counter() - start:.1f} s", flush=True)
                have = size
                for n in BUDGET:
                    asks = [f"{fx.PREFIX}n{i * (size // 50)}" for i in range(n)]
                    store.cost(asks)
                    result, done, elapsed = store.cost(asks)
                    self.assertEqual([r["ask"] for r in result["rows"] if r.get("manifest")], sorted(asks))
                    cost[size, n] = done["request_peak_alloc_bytes"]
                    print(f"decisions={size} asks={n} ms={elapsed:.1f} "
                          f"alloc_bytes={done.get('request_alloc_bytes', 'not reported')} "
                          f"peak_bytes={done['request_peak_alloc_bytes']} response_bytes={done['response_bytes']}", flush=True)
            for n, limit in BUDGET.items():
                self.assertLess(cost[2000, n], limit)
                self.assertLess(cost[2000, n], cost[50, n] * 1.5, "read cost grows with the graph")

    def test_row_limit_is_unknown_although_the_server_reports_no_truncation(self):
        with lab(base_ns=A, server=SERVER) as post:
            store, ask = Store(post), fx.PREFIX + "wide"
            store.load(fx.quads + fx.wide("wide", 8))
            asks = [fx.TRUST["control"]["ask"], ask]
            status, response = store.ask(asks)
            self.assertEqual((status, response["count"], response["truncated"]), (200, reader.CAP, False))
            got = reader.read(response, render(asks), asks, store.trust(), fx.SEEN, store.listing())
            self.assertEqual({(v["state"], v["reason"]) for v in got.values()}, {("unknown", "incomplete")})

    def test_timeout_is_an_error_status_and_never_an_empty_answer(self):
        with lab(base_ns=A, server=SERVER, config="[quipu.search]\nquery_timeout_ms = 1\n") as post:
            store = Store(post)
            store.load(fx.answered(0, 50))
            status, response = store.ask([f"{fx.PREFIX}n{i}" for i in range(50)])
            print(f"timeout status={status} body={str(response)[:200]}", flush=True)
            self.assertNotEqual(status, 200)


AskSignedAnswersEngine = _guard(AskSignedAnswersEngine, SERVER, "QUIPU_GITHUB_SERVER_BIN", "quipu-server")


if __name__ == "__main__":
    unittest.main()
