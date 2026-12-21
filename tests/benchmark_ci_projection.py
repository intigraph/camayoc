"""Offline comparison driver. Run beside test_github_ci_projection.py."""

import json
import math
import sqlite3
import statistics
import tempfile
import time
from contextlib import closing
from pathlib import Path

from test_github_ci_projection import ci, event


def workloads():
    workflow, check = event(0, 1), event(1, 2, check=True)
    rows = []
    for i in range(38580):
        head = 0 if i < 215 else 1 + (i - 215) % 876
        rows.append(dict(workflow if (i // 877 + i) % 3 else check, sha=f"{head:040x}",
                         a=f"urn:a:{i}", e=f"urn:e:{i}", name=f"job-{i}"))
    yield "dispersed", [], rows, 50
    yield "clustered", [], sorted(rows, key=lambda r: r["sha"]), 50

    def checks(head):
        return [dict(check, sha=f"{head:040x}", name=f"job-{i}",
                     a=f"urn:a:{head}:{i}", e=f"urn:e:{head}:{i}") for i in range(215)]

    yield "hot", [], checks(0), 50
    yield "burst", [], checks(0), 215
    seed = [r for h in range(50) for r in checks(h)]
    changes = [dict(r, a=r["a"] + ":new", conclusion="failure",
                    at="2026-01-01T00:03:00Z", completed="2026-01-01T00:03:00Z",
                    ts=r["ts"] + 60) for r in seed[::215]]
    yield "sparse", seed, changes, 1
    yield "retry", seed + changes, changes * 2, 50


def measure(seed, rows, size):
    with tempfile.TemporaryDirectory() as directory, closing(
        sqlite3.connect(path := Path(directory) / "ci.db")
    ) as db:
        db.execute("PRAGMA page_size=4096")
        if db.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
            raise RuntimeError("WAL unavailable")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        ci.initialize(db)
        if seed:
            ci.apply_batch(db, seed)
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        before = path.stat().st_size
        elapsed = []
        inputs = outputs = writes = 0
        for i in range(0, len(rows), size):
            batch = rows[i:i + size]
            start = time.perf_counter()
            cost = ci.apply_batch(db, batch)
            elapsed.append(time.perf_counter() - start)
            inputs += cost.input_bytes
            outputs += cost.output_bytes
            writes += cost.writes
        wal = Path(str(path) + "-wal").stat().st_size
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        return dict(input=inputs, payload=outputs, upserts=writes, wal=wal,
                    db_before=before, db_after=path.stat().st_size), elapsed


if __name__ == "__main__":
    print(sqlite3.sqlite_version)
    for name, seed, rows, size in workloads():
        runs = [measure(seed, rows, size) for _ in range(3)]
        counts = runs[0][0]
        assert all(c == counts for c, _ in runs)
        times = sorted(t for _, run in runs for t in run)
        print(name, json.dumps(dict(
            **counts, events=len(rows), batches=len(runs[0][1]),
            logical_x=counts["payload"] / counts["input"], wal_x=counts["wal"] / counts["input"],
            median_ms=1000 * statistics.median(times),
            p95_ms=1000 * times[math.ceil(.95 * len(times)) - 1],
            events_s=3 * len(rows) / sum(times),
            events_hour=3600 * 3 * len(rows) / (480 * len(times) + sum(times)),
        )), flush=True)
