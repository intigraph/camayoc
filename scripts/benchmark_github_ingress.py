"""Offline drain comparison. Run with python3 scripts/benchmark_github_ingress.py.

Ten bursts of 100 accepted rows, one burst per 480 simulated seconds.
Each ten rows contain two check triples, a workflow pair and two single
checks. One repository metadata change per burst forces a write boundary.
The fault run refuses the first merged POST and loses the next response.
Timing arrays report p50 and p95 in milliseconds. Timers include real mapping, SQLite and JSON encoding, no network or server.
"""

from collections import Counter
import json
from math import ceil
from pathlib import Path
from time import perf_counter

import github_ingress as gi


class Before(gi.Spool):
    """Original unbounded plan with selection frozen before supersession."""

    def select_due(self, now, limit, *, actor, repos, mapping, mapping_sha, counts=None):
        rows = self.due(now, limit, events=("ping", *mapping["events"]))
        plan = self.supersession_plan(now, actor=actor, repos=repos, mapping=mapping,
                                      mapping_sha=mapping_sha)
        for delivery, winner in plan.items():
            self.settle(delivery, "superseded", reason=f"superseded pending state by delivery {winner}")
        changed = plan
        return [row for row in rows if row[0] not in changed], len(changed)


def trace():
    fixtures = Path(__file__).resolve().parents[1] / "tests/fixtures/github/deliveries"
    check, workflow = [json.loads((fixtures / f"{event}.completed.json").read_text())["body"]
                       for event in ("check_run", "workflow_run")]
    for i in range(1000):
        slot = i % 10
        event, payload = ("workflow_run", workflow) if slot in (6, 7) else ("check_run", check)
        group = (0, 0, 0, 1, 1, 1, 2, 2, 3, 4)[slot]
        run = dict(payload[event], id=1000 + i, node_id=f"run_{5 * (i // 10) + group}",
                   head_sha=f"{5 * (i // 10) + group + 1:040x}")
        stamp = f"2026-11-01T01:00:0{slot}Z"
        run["updated_at" if event == "workflow_run" else "completed_at"] = stamp
        repo = dict(payload["repository"])
        if i % 100 >= 70:
            repo["html_url"] += "-renamed"
        yield event, {**payload, event: run, "repository": repo}


def milliseconds(values, percentile):
    return round(1000 * sorted(values)[ceil(len(values) * percentile / 100) - 1], 3)


def replay(spool_type, faults):
    spool = spool_type(":memory:")
    counters = Counter(retry=0, timeout=0, splits=0, deferred=0)
    elapsed, encoding, sizes, names = [], [], [], set()
    rows = iter(trace())

    def post(body):
        start = perf_counter()
        sizes.append(len(json.dumps(body, sort_keys=True).encode()))
        encoding.append(perf_counter() - start)
        names.add(body["name"])
        if faults and len(sizes) == 1:
            counters["splits"] += 1
            raise gi.EpisodeRefused("synthetic batch refusal")
        if faults and len(sizes) == 2:
            exc = TimeoutError("synthetic lost response")
            exc.transport = "timeout"
            raise exc

    post.batch = True
    backlog, selections = [], []
    for cycle in range(40):
        now = 480 * cycle
        if cycle < 10:
            for offset in range(100):
                event, payload = next(rows)
                result = spool.add(f"d{cycle:02}-{offset:02}", event, payload, now=now)
                counters[result] += 1
        start = perf_counter()
        out = gi.drain_once(spool, actor="offline", writer=post, now=now)
        elapsed.append(perf_counter() - start)
        selections.append(sum(out.get(k, 0) for k in ("written", "retry", "deferred")))
        counters.update(out)
        backlog.append(spool.pending())
        if out.get("stopped"):
            assert len(sizes) == 2
        if cycle >= 9 and not backlog[-1]:
            break
    assert spool.counts() == {"written": 500, "superseded": 500}, spool.counts()
    counters["timeout"] = spool.get_state(gi.STOPPED_STATE + "timeout")
    evidence = spool.conn.execute(
        "SELECT id,state,body,activity,reason FROM deliveries ORDER BY id").fetchall()
    spool.conn.close()
    return dict(counters, passes=len(elapsed), pending=backlog, posts_per_1000=len(sizes),
                distinct_posts=len(names), bytes=sum(sizes), max_bytes=max(sizes),
                selected=sum(selections), selected_by_pass=selections,
                pass_ms=[milliseconds(elapsed, p) for p in (50, 95)],
                encode_ms=[milliseconds(encoding, p) for p in (50, 95)],
                wall_ms=round(sum(elapsed) * 1000, 3), query_guard="offline, unmeasured"), evidence


if __name__ == "__main__":
    for faults in (False, True):
        before, original = replay(Before, faults)
        after, current = replay(gi.Spool, faults)
        assert original == current
        for result in (before, after):
            assert result["accepted"] == 1000 and max(result["selected_by_pass"]) <= 50
            assert result["timeout"] == result["splits"] == int(faults)
            assert bool(result["retry"]) == bool(result["deferred"]) == faults
        if not faults:
            assert after["selected_by_pass"] == [50] * 10
            assert after["posts_per_1000"] < before["posts_per_1000"]
        print(json.dumps(dict(faults=faults, before=before, after=after), sort_keys=True))
