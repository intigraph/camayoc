"""Offline census against synthetic ingress schema copies."""

import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    from github_ingress import SCHEMA
finally:
    sys.path.pop(0)

START = datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp()
END = START + 86400


def receipt(key, stamp, name="org/a", node="A"):
    body = json.dumps({"repository": {"full_name": name, "node_id": node}}).encode()
    return key, stamp, body


class CensusTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = []
        self.manifest = {"watches": {"org/a": "A", "org/old": "A", "org/b": "B"}}

    def copy(self, *rows):
        path = self.root / f"copy #{len(self.paths)}.sqlite"
        self.paths.append(path)
        db = sqlite3.connect(path)
        try:
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO deliveries(id,received_at,body,event,occurred_at) "
                           "VALUES(?,?,?,'push','2000-01-01T00:00:00Z')", rows)
            db.commit()
        finally:
            db.close()
        path.chmod(0o440)
        return path

    def attest(self):
        self.manifest["coverage"] = {
            "sha256": [hashlib.sha256(p.read_bytes()).hexdigest() for p in self.paths],
            "intervals": [["2025-01-01", "2025-01-03"]],
            "history_complete": True,
        }

    def run_cli(self, code, end="2025-01-03"):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps(self.manifest))

        def files():
            return {p.name: (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
                    for p in self.root.iterdir()}

        before = files()
        result = subprocess.run([sys.executable, "-B", SCRIPTS / "github_spool_census.py",
                                 "--manifest", manifest, "--start", "2025-01-02", "--end", end,
                                 *self.paths], capture_output=True, text=True, timeout=10)
        self.assertEqual(files(), before)
        self.assertEqual(result.returncode, code, result.stderr)
        if code == 2:
            self.assertEqual(result.stdout, "")
            self.assertNotIn("private", result.stderr)
        else:
            return json.loads(result.stdout)

    def test_first_before_window_and_peak(self):
        self.copy(receipt("aaaaaaaa", START), receipt("bbbbbbbb", START),
                  receipt("cccccccc", START + 3599.99), receipt("dddddddd", START + 3600),
                  receipt("eeeeeeee", END - .01, "org/b", "B"), receipt("ffffffff", END),
                  receipt("poll:run:123", START), receipt("poll:123", END))
        self.copy(receipt("aaaaaaaa", START - .01), receipt("bbbbbbbb", END, "org/old"))
        self.attest()
        self.assertEqual(self.run_cli(0), {
            "status": "COMPLETE", "history_complete": True, "retention_gaps": [], "poll_records": 1,
            "conflicting_ids": 0, "unmapped_ids": 0,
            "observed_daily": [
                {"day": "2025-01-02", "node_id": "A", "total": 3, "peak_hourly": 2},
                {"day": "2025-01-02", "node_id": "B", "total": 1, "peak_hourly": 1},
            ],
        })

    def test_exclusions(self):
        self.copy(receipt("aaaaaaaa", START), receipt("bbbbbbbb", START, node="B"),
                  receipt("cccccccc", START, "other/a"), ("dddddddd", START, b"{}"))
        self.copy(receipt("aaaaaaaa", END, "org/b", "B"))
        report = self.run_cli(1)
        self.assertEqual(report["status"], "UNKNOWN")
        self.assertIsNone(report["retention_gaps"])
        self.assertEqual(report["conflicting_ids"], 2)
        self.assertEqual(report["unmapped_ids"], 2)
        self.assertEqual(sum(r["total"] for r in report["observed_daily"]), 0)

    def test_retention(self):
        self.copy()
        self.attest()
        self.assertEqual(self.run_cli(1, "2025-01-04")["retention_gaps"],
                         [["2025-01-03", "2025-01-04"]])
        self.manifest["coverage"]["history_complete"] = False
        self.assertEqual(self.run_cli(1)["status"], "UNKNOWN")
        self.manifest["coverage"]["sha256"] = []
        self.run_cli(2)

    def test_interior_gap_and_complete_empty_day(self):
        self.copy()
        self.attest()
        self.assertEqual(self.run_cli(0)["observed_daily"][0]["total"], 0)
        self.manifest["coverage"]["intervals"] = [
            ["2025-01-02", "2025-01-03"], ["2025-01-04", "2025-01-05"]]
        report = self.run_cli(1, "2025-01-05")
        self.assertEqual(report["retention_gaps"], [["2025-01-03", "2025-01-04"]])
        self.assertEqual(len(report["observed_daily"]), 6)

    def test_partial_schema(self):
        path = self.root / "partial.sqlite"
        self.paths.append(path)
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE deliveries(id TEXT, received_at REAL, body BLOB)")
        db.close()
        self.attest()
        self.run_cli(2)

    def test_sidecar_and_partial_copy(self):
        path = self.copy()
        sidecar = Path(str(path) + "-wal")
        sidecar.touch()
        self.run_cli(2)
        sidecar.unlink()
        path.chmod(0o600)
        path.write_bytes(path.read_bytes()[:4096])
        self.run_cli(2)

    def test_bad_rows_even_outside_window(self):
        self.copy(receipt("aaaaaaaa", START))
        for row in [("bbbbbbbb", END, b"private"), ("bbbbbbbb", END, b'{"a":1,"a":2}'),
                    receipt("bbbbbbbb", float("inf")), receipt("private", START)]:
            with self.subTest(row=row):
                self.copy(row)
                self.run_cli(2)
                self.paths.pop().unlink()
