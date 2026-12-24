"""Offline comparison against a legacy spool. See docs/design/github-ingress.md."""

from collections import Counter
import json
from pathlib import Path
import resource
import sqlite3
import tempfile
from time import perf_counter
from unittest.mock import patch

import github_ingress as gi


PAIRS = 21000
FIXTURES = Path(__file__).resolve().parents[1] / "tests/fixtures/github/deliveries"


def deliveries():
    fixtures = {event: json.loads((FIXTURES / f"{event}.completed.json").read_text())["body"]
                for event in ("check_run", "workflow_run")}
    for i in range(2 * PAIRS):
        event = "check_run" if i % 2 else "workflow_run"
        payload = fixtures[event]
        run = payload[event]
        run.update(id=i + 1, node_id=f"run_{i % PAIRS}", head_sha=f"{i % PAIRS + 1:040x}")
        run["completed_at" if event == "check_run" else "updated_at"] = (
            f"2026-11-01T0{1 + i // PAIRS}:00:00Z")
        body = gi.redact(payload)
        body[event].pop("app", None)  # original spool did not retain check app IDs
        yield str(i), event, json.dumps(body, sort_keys=True).encode(), i


def replay(path):
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE deliveries (
        id TEXT PRIMARY KEY, event TEXT NOT NULL, body BLOB NOT NULL, occurred_at TEXT,
        received_at REAL NOT NULL, state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
        next_at REAL NOT NULL DEFAULT 0, activity TEXT, reason TEXT)""")
    with db:
        db.executemany("INSERT INTO deliveries(id,event,body,received_at) VALUES(?,?,?,?)", deliveries())
    db.close()
    start = perf_counter()
    spool = gi.Spool(str(path))
    counters = Counter()
    first = None

    def post(body):
        nonlocal first
        if first is None:
            first = perf_counter() - start
            counters["superseded_before_first_post"] = spool.counts().get("superseded", 0)
        counters["posts"] += 1
        counters["bytes"] += len(json.dumps(body).encode())

    post.batch = True
    for cycle in range(1000):
        out = gi.drain_once(spool, actor="offline", writer=post, now=50000 + cycle, batch_limit=50)
        assert out.get("written", 0) <= 50
        counters.update(out)
        if not out:
            break
    expected = PAIRS if hasattr(gi, "run_candidate") else 0
    assert counters["superseded_before_first_post"] == counters["superseded"] == expected, counters
    assert counters["written"] == 2 * PAIRS - expected and spool.pending() == 0, counters
    if expected:
        assert not spool.conn.execute(
            "SELECT 1 FROM deliveries WHERE (received_at<?) != (state='superseded') LIMIT 1", (PAIRS,)
        ).fetchone()
    spool.conn.close()
    print(json.dumps(dict(counters, passes=cycle, first_post_s=round(first, 3),
                          wall_s=round(perf_counter() - start, 3), db_bytes=path.stat().st_size,
                          max_rss_kib_linux=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=".") as tmp, patch(
            "socket.socket.connect", side_effect=AssertionError("offline only")):
        replay(Path(tmp) / "queue.db")
