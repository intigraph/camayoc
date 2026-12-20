"""Synthetic offline owner comparisons."""

from contextlib import closing
from datetime import date
import hashlib
import sqlite3
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import github_owner_layouts as tool


def fixture():
    mapping = {"urn:old-name": "A", "urn:b": "B", "urn:c": "C", "urn:d": "D"}
    repositories = {key: dict(quads=n, foreign_references=1)
                    for key, n in zip(mapping, [700, 200, 90, 10])}
    graph = dict(graph="urn:github", expected=1000, source=1000, duplicates=4, memberships=50,
                 assigned=1000, ambiguous=0, unassigned=0, repositories=repositories,
                 reconciled=True, qualified=True)
    rows = [dict(day=day, node_id=node, total=n, peak_hourly=n)
            for day, totals in [("2025-01-01", [80, 10, 6, 4]), ("2025-01-02", [0, 0, 0, 1])]
            for node, n in zip(mapping.values(), totals)]
    spool = dict(status="COMPLETE", history_complete=True, retention_gaps=[], poll_records=6,
                 unmapped_ids=0, conflicting_ids=0, observed_daily=rows)
    scope = dict(verified=True, graph="urn:github", quads=1000, repositories=mapping,
                 start="2025-01-01", end="2025-01-03", hot=["B", "A"],
                 first_receipts={"2025-01-01": 100, "2025-01-02": 1})
    return graph, spool, scope


class LayoutTests(unittest.TestCase):
    def test_skew_and_caps(self):
        result = tool.compare(*fixture())
        a, b, c = (result["layouts"][key] for key in "ABC")
        self.assertEqual(a["resources"], dict(files=1, max_read_fanout=1, connections=3,
                                               writer_workers=1, cache_mib=64))
        self.assertTrue(a["within_caps"])
        self.assertFalse(b["within_caps"])
        self.assertEqual(b["resources"], dict(files=4, max_read_fanout=4, connections=12,
                                               writer_workers=4, cache_mib=256))
        self.assertEqual(set(b["exceeded_caps"]), set(result["caps"]))
        self.assertTrue(c["within_caps"])
        self.assertEqual(c["resources"], result["caps"])
        self.assertEqual([o["quads"] for o in c["owners"]], [700, 200, 100])
        self.assertEqual(c["receipt_weighted_quads"], {"2025-01-01": 590, "2025-01-02": 100})
        self.assertEqual(c["owners"][2]["daily"]["2025-01-01"],
                         dict(first_receipts=10, peak_hourly_lower=6, peak_hourly_upper=10))
        for layout in (a, b, c):
            for key, total in result["first_receipts"].items():
                self.assertEqual(sum(o["daily"][key]["first_receipts"] for o in layout["owners"]), total)

    def test_verified_rename_and_order(self):
        graph, spool, scope = fixture()
        expected = tool.compare(graph, spool, scope)
        for obj in (graph, scope):
            repos = obj["repositories"]
            repos["urn:new-name"] = repos.pop("urn:old-name")
        scope["hot"].reverse()
        spool["observed_daily"].reverse()
        self.assertEqual(tool.compare(graph, spool, scope), expected)
        scope["hot"] = ["C", "D"]
        self.assertEqual(tool.compare(graph, spool, scope)["layouts"]["C"]["owners"][2]["quads"], 900)

    def test_refuse_incoherent_reports(self):
        for index, changes in enumerate((
            dict(qualified=False, reconciled=False, source=999, assigned=999, ambiguous=1,
                 unassigned=1, memberships=True, expected=0, graph="urn:other"),
            dict(status="UNKNOWN", history_complete=None, retention_gaps=None,
                 conflicting_ids=1, unmapped_ids=1, poll_records=-1),
            dict(verified=1, repositories={}, hot=["A", "A"], end="2025-01-04",
                 start="2025-01-02", first_receipts={"2025-01-01": 99, "2025-01-02": 1}),
        )):
            for key, value in changes.items():
                with self.subTest(key=key), self.assertRaises(ValueError):
                    inputs = fixture()
                    inputs[index][key] = value
                    tool.compare(*inputs)
        for change in (
            lambda g, r, s: g["repositories"]["urn:b"].update(quads=201),
            lambda g, r, s: g["repositories"]["urn:b"].update(foreign_references=201),
            lambda g, r, s: s["repositories"].update({"urn:b": "A"}),
            lambda g, r, s: s["repositories"].pop("urn:b"),
            lambda g, r, s: s.update(hot=["B", "unknown"]),
            lambda g, r, s: r.pop(),
            lambda g, r, s: r[0].update(node_id="B"),
            lambda g, r, s: r[0].update(day="2024-12-31"),
            lambda g, r, s: r[0].update(peak_hourly=3),
            lambda g, r, s: r[0].pop("total"),
            lambda g, r, s: (r[-1].update(total=0, peak_hourly=0),
                             s["first_receipts"].update({"2025-01-02": 0})),
        ):
            graph, spool, scope = fixture()
            change(graph, spool["observed_daily"], scope)
            with self.assertRaises(ValueError):
                tool.compare(graph, spool, scope)

    def test_cli_and_file_bounds(self):
        with tempfile.TemporaryDirectory() as home:
            paths = [Path(home) / name for name in ("graph", "spool", "scope")]
            for path, obj in zip(paths, fixture()):
                path.write_text(json.dumps(obj))
            def run():
                return subprocess.run([sys.executable, "-B", tool.__file__, *paths],
                                      env=dict(os.environ, HOME=home), capture_output=True)
            first = run()
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(first.stdout, run().stdout)
            with patch.object(tool, "MAX_BYTES", 10), self.assertRaises(ValueError):
                tool.load(paths[0])
            paths[0].write_text('{"a":1,"a":2}')
            refused = run()
            self.assertEqual((refused.returncode, refused.stdout), (2, b""))
            self.assertIn(b"duplicate", refused.stderr)

    def test_census_outputs_with_authorized_rename(self):
        from scripts import github_graph_census

        with patch.object(sys, "path", [str(Path(tool.__file__).parent), *sys.path]):
            import github_spool_census

        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
            snapshot = Path(home) / "graph.nq"
            snapshot.write_text("".join(
                f"<urn:s{i}> <urn:inGitHubRepository> <urn:{i}> <urn:g> .\n" for i in "ABC"))
            graph = github_graph_census.census(snapshot, "urn:g", "urn:", 3)
            path = Path(home) / "spool.db"
            watches = {"org/old": "A", "org/new": "A", "org/b": "B", "org/c": "C"}
            with closing(sqlite3.connect(path)) as db:
                db.executescript(github_spool_census.SCHEMA)
                for i, name in enumerate(["org/old", "org/new"]):
                    body = json.dumps({"repository": {"full_name": name, "node_id": "A"}}).encode()
                    db.execute("INSERT INTO deliveries(id,received_at,body,event,occurred_at) "
                               "VALUES(?,?,?,'push','2025-01-01T00:00:00Z')",
                               (f"{i:08d}", 1735689600 + 3600 * i, body))
                db.commit()
            start, end = "2025-01-01", "2025-01-02"
            coverage = dict(history_complete=True, intervals=[[start, end]],
                            sha256=[hashlib.sha256(path.read_bytes()).hexdigest()])
            spool = github_spool_census.census([path], dict(watches=watches, coverage=coverage),
                                               date.fromisoformat(start), date.fromisoformat(end))
            scope = dict(verified=True, graph="urn:g", quads=3, start=start, end=end,
                         repositories={f"urn:{i}": i for i in "ABC"}, hot=["A", "B"],
                         first_receipts={start: 2})
            owner = tool.compare(graph, spool, scope)["layouts"]["C"]["owners"][0]
            self.assertEqual(owner["daily"][start], dict(first_receipts=2, peak_hourly_lower=1,
                                                         peak_hourly_upper=1))
