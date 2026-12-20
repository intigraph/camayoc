"""Compare GitHub owner budgets from two offline censuses and a verified scope."""

import argparse
from datetime import date, timedelta
import json
import os
import re
import stat
import sys

MAX_BYTES = 16 << 20
PER_OWNER = dict(files=1, max_read_fanout=1, connections=3, writer_workers=1, cache_mib=64)
CAPS = dict(files=3, max_read_fanout=3, connections=9, writer_workers=3, cache_mib=192)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def load(path):
    with open(path, "rb", opener=lambda p, flags: os.open(p, flags | os.O_NONBLOCK)) as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_size <= MAX_BYTES, "invalid census file")
        raw = stream.read(MAX_BYTES + 1)
        require(len(raw) == info.st_size, "file changed or too large")
    return json.loads(raw.decode("utf8"), object_pairs_hook=unique)


def fields(obj, names):
    require(isinstance(obj, dict) and obj.keys() == set(names.split()), "unexpected report fields")


def count(value):
    require(type(value) is int and 0 <= value < 2**63, "invalid count")
    return value


def day(value):
    require(isinstance(value, str) and len(value) == 10, "invalid UTC day")
    parsed = date.fromisoformat(value)
    require(str(parsed) == value, "noncanonical UTC day")
    return parsed


def iri(value):
    require(isinstance(value, str) and len(value) <= 4096 and
            re.fullmatch(r'[a-zA-Z][a-zA-Z0-9+.\-]*:[^\s<>"{}|\\^`\x00-\x1f\x7f-\x9f\ud800-\udfff]+', value),
            "invalid graph or repository IRI")


def ownership(graph, scope):
    fields(graph, "graph expected source duplicates memberships assigned ambiguous unassigned "
                  "repositories reconciled qualified")
    iri(graph["graph"])
    require(graph["graph"] == scope["graph"], "graph scope mismatch")
    count(graph["duplicates"])
    total = count(graph["source"])
    require(graph["qualified"] is True and graph["reconciled"] is True and
            total == count(scope["quads"]) == count(graph["expected"]) == count(graph["assigned"]) > 0
            and count(graph["memberships"]) <= total and
            count(graph["ambiguous"]) == count(graph["unassigned"]) == 0, "unresolved graph census")

    mapping = scope["repositories"]
    repos = graph["repositories"]
    require(isinstance(mapping, dict) and 3 <= len(mapping) <= 1000 and
            isinstance(repos, dict) and repos.keys() == mapping.keys(), "repository scope mismatch")
    quads = {}
    for key, node in mapping.items():
        iri(key)
        require(isinstance(node, str) and re.fullmatch(r"[!-~]{1,256}", node)
                and node not in quads, "invalid or ambiguous node ID")
        row = repos[key]
        fields(row, "quads foreign_references")
        quads[node] = count(row["quads"])
        require(quads[node] > 0 and count(row["foreign_references"]) <= quads[node],
                "invalid repository counts")
    require(sum(quads.values()) == total, "quad totals disagree")
    return quads


def receipts(spool, scope, nodes):
    fields(spool, "status retention_gaps poll_records history_complete conflicting_ids unmapped_ids observed_daily")
    require(spool["status"] == "COMPLETE" and spool["history_complete"] is True and
            spool["retention_gaps"] == [] and count(spool["unmapped_ids"]) ==
            count(spool["conflicting_ids"]) == 0, "incomplete coverage or unresolved deliveries")
    start = day(scope["start"])
    days = (day(scope["end"]) - start).days
    rows = spool["observed_daily"]
    require(1 <= days <= 366 and isinstance(rows, list) and
            len(rows) == days * len(nodes) <= 100_000, "invalid window or row count")
    daily = {str(start + timedelta(days=i)): {} for i in range(days)}
    expected = scope["first_receipts"]
    require(isinstance(expected, dict) and daily.keys() == expected.keys(), "daily scope mismatch")
    for row in rows:
        fields(row, "day node_id total peak_hourly")
        key, node = row["day"], row["node_id"]
        require(isinstance(key, str) and key in daily and isinstance(node, str)
                and node in nodes and node not in daily[key], "duplicate or unexpected repository-day")
        total, peak = count(row["total"]), count(row["peak_hourly"])
        require(peak <= total <= 24 * peak, "impossible hourly peak")
        daily[key][node] = (total, peak)
    for key, values in daily.items():
        require(sum(n for n, _ in values.values()) == count(expected[key]) > 0,
                "empty or inconsistent daily total")
    require(sum(expected.values()) + count(spool["poll_records"]) <= 500_000, "spool bound exceeded")
    return daily


def layout(groups, quads, daily, expected):
    owners = []
    weighted = dict.fromkeys(daily, 0)
    for group in groups:
        size = sum(quads[node] for node in group)
        loads = {}
        for key, rows in daily.items():
            total = sum(rows[node][0] for node in group)
            peaks = [rows[node][1] for node in group]
            # Peak hours may differ. The daily average also bounds the maximum from below.
            loads[key] = dict(first_receipts=total, peak_hourly_lower=max(max(peaks), (total + 23) // 24),
                              peak_hourly_upper=sum(peaks))
            weighted[key] += size * total
        owners.append(dict(node_ids=group, quads=size, daily=loads))
    require(sum(owner["quads"] for owner in owners) == sum(quads.values()), "layout lost quads")
    for key in daily:
        require(sum(owner["daily"][key]["first_receipts"] for owner in owners) == expected[key],
                "layout lost receipts")
    resources = {name: unit * len(groups) for name, unit in PER_OWNER.items()}
    exceeded = sorted(name for name, value in resources.items() if value > CAPS[name])
    return dict(owners=owners, resources=resources, exceeded_caps=exceeded,
                within_caps=not exceeded,
                receipt_weighted_quads={k: weighted[k] / expected[k] for k in daily})


def compare(graph, spool, scope):
    fields(scope, "verified graph quads repositories start end first_receipts hot")
    require(scope["verified"] is True, "scope verification missing")
    quads = ownership(graph, scope)
    nodes = sorted(quads)
    hot = scope["hot"]
    require(isinstance(hot, list) and len(hot) == 2 and hot[0] != hot[1]
            and all(node in nodes for node in hot), "select two distinct verified nodes")
    daily = receipts(spool, scope, quads)
    groups = {"A": [nodes], "B": [[node] for node in nodes],
              "C": [[node] for node in sorted(hot)] + [[node for node in nodes if node not in hot]]}
    return dict(graph=graph["graph"], quads=graph["source"], start=scope["start"], end=scope["end"],
                first_receipts=scope["first_receipts"], excluded_poll_records=spool["poll_records"],
                caps=CAPS, layouts={k: layout(v, quads, daily, scope["first_receipts"])
                                    for k, v in groups.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("graph", "spool", "scope"):
        parser.add_argument(name)
    args = parser.parse_args()
    try:
        report = compare(load(args.graph), load(args.spool), load(args.scope))
    except (OSError, ValueError, RecursionError) as exc:
        print(f"comparison refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
