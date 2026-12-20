"""Count first webhook receipts in standalone offline GitHub spool backups."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat

from github_ingress import MAX_BODY, SCHEMA, _DELIVERY

MAX_ROWS = 500_000
MAX_BYTES = 8 << 30
CONFLICT = object()


def require(condition):
    if not condition:
        raise ValueError("invalid census input")


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def finite(value):
    number = float(value)
    require(math.isfinite(number))
    return number


def decode(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                     parse_constant=finite, parse_float=finite)
    require(isinstance(obj, dict))
    return obj


def day(value):
    parsed = date.fromisoformat(value)
    require(parsed.isoformat() == value)
    return parsed


def epoch(value):
    return (value - date(1970, 1, 1)).days * 86400


def valid_name(name):
    return isinstance(name, str) and re.fullmatch(r"[\w.-]{1,100}/[\w.-]{1,100}", name, re.ASCII)


def valid_node(node):
    return isinstance(node, str) and re.fullmatch(r"[!-~]{1,256}", node)


def identity(body, watches):
    repo = body.get("repository")
    if repo is None:
        return None, None
    require(isinstance(repo, dict))
    name, node = repo.get("full_name"), repo.get("node_id")
    require(name is None or valid_name(name))
    require(node is None or valid_node(node))
    if name in watches and node and watches[name] != node:
        return CONFLICT, node
    return (node if name in watches else None), node


def coverage(evidence, hashes, start, end):
    if evidence is None:
        return "UNKNOWN", None
    require(isinstance(evidence, dict) and set(evidence) == {"sha256", "history_complete", "intervals"})
    require(evidence["sha256"] == hashes and type(evidence["history_complete"]) is bool)
    intervals = evidence["intervals"]
    require(isinstance(intervals, list))
    cursor = start
    gaps = []
    previous = None
    for interval in intervals:
        require(isinstance(interval, list) and len(interval) == 2)
        left, right = map(day, interval)
        require(left < right and (previous is None or previous <= left))
        previous = right
        if right <= start or left >= end:
            continue
        if cursor < left:
            gaps.append([str(cursor), str(left)])
        cursor = min(right, end)
    if cursor < end:
        gaps.append([str(cursor), str(end)])
    return ("COMPLETE" if not gaps and evidence["history_complete"] else "UNKNOWN"), gaps


def snapshot(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_BYTES)
    require(not any(os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")))
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def delivery_columns(db):
    return [row[1:3] for row in db.execute("PRAGMA table_info(deliveries)")]


def rows(path):
    # Opening a normal Spool can initialize schema, change modes or create WAL sidecars.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        with closing(sqlite3.connect(":memory:")) as schema:
            schema.executescript(SCHEMA)
            require(delivery_columns(db) == delivery_columns(schema))
        require(db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",))
        require(db.execute("SELECT type FROM sqlite_master WHERE name='deliveries'").fetchone() == ("table",))
        # Bound values before materializing them in Python.
        for key, stamp, body in db.execute("""
            SELECT CASE WHEN typeof(id)='text' AND length(CAST(id AS blob)) <= 1024 THEN id END,
                   CASE WHEN typeof(received_at) IN ('real','integer') THEN received_at END,
                   CASE WHEN typeof(body)='blob' AND length(body) <= ? THEN body END
            FROM deliveries NOT INDEXED
        """, (MAX_BODY,)):
            require(key and body and stamp is not None and 0 <= stamp < 253402300800)
            yield key, stamp, decode(body)


def census(paths, manifest, start, end):
    days = (end - start).days
    require(1 <= days <= 366 and 1 <= len(paths) <= 32)
    require(set(manifest) in ({"watches"}, {"watches", "coverage"}))
    if "coverage" in manifest:
        require(isinstance(manifest["coverage"], dict))
    watches = manifest["watches"]
    require(isinstance(watches, dict) and 0 < len(watches) <= 1000)
    require(all(valid_name(k) and valid_node(v) for k, v in watches.items()))
    nodes = sorted(set(watches.values()))
    require(days * len(nodes) <= 100_000)
    begin, stop = epoch(start), epoch(end)
    first = {}
    polls = count = size = 0
    hashes = []
    for path in paths:
        before = snapshot(path)
        size += before[2]
        require(size <= MAX_BYTES)
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            remaining = before[2]
            while remaining:
                chunk = stream.read(min(1 << 20, remaining))
                require(chunk)
                remaining -= len(chunk)
                digest.update(chunk)
        hashes.append(digest.hexdigest())
        for key, stamp, body in rows(path):
            count += 1
            require(count <= MAX_ROWS)
            owner, node = identity(body, watches)
            if key.startswith("poll:"):
                require(re.fullmatch(r"poll:[!-~]+", key))
                polls += begin <= stamp < stop
                continue
            require(_DELIVERY.fullmatch(key))
            if key in first:
                prior, old_owner, old_node = first[key]
                stamp = min(prior, stamp)
                if CONFLICT in (owner, old_owner) or (node and old_node and node != old_node):
                    owner = CONFLICT
                elif owner is None or old_owner is None:
                    owner = None
                node = node or old_node
            first[key] = stamp, owner, node
        require(snapshot(path) == before)
    status, gaps = coverage(manifest.get("coverage"), hashes, start, end)
    hourly = Counter()
    conflicts = unmapped = 0
    for stamp, owner, _ in first.values():
        if not begin <= stamp < stop:
            continue
        if owner is CONFLICT:
            conflicts += 1
        elif owner is None:
            unmapped += 1
        else:
            hourly[owner, int(stamp) // 3600] += 1
    daily = []
    for offset in range(days):
        current = start + timedelta(days=offset)
        hour = epoch(current) // 3600
        for node in nodes:
            counts = [hourly[node, hour + h] for h in range(24)]
            daily.append(dict(day=str(current), node_id=node, total=sum(counts), peak_hourly=max(counts)))
    return dict(status=status, retention_gaps=gaps, poll_records=polls,
                history_complete=manifest.get("coverage", {}).get("history_complete"),
                conflicting_ids=conflicts, unmapped_ids=unmapped, observed_daily=daily)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("copies", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        require(stat.S_ISREG(args.manifest.lstat().st_mode))
        with args.manifest.open("rb") as stream:
            raw = stream.read(65537)
        require(len(raw) <= 65536)
        report = census(args.copies, decode(raw), day(args.start), day(args.end))
    except (OSError, ValueError, TypeError, RecursionError, sqlite3.Error):
        parser.error("invalid, incomplete or oversized census input")
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "COMPLETE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
