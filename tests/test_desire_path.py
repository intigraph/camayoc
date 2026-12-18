#!/usr/bin/env python3
"""Tests for scripts/dp-desires-to-quipu.py against the dp store fixture.

The committed Turtle fixtures under tests/fixtures/desire-path/ are what the
shape and stored-query tests validate, so this also proves they are the
connector's current output rather than a hand-edited copy.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "desire-path"
SPEC = importlib.util.spec_from_file_location("dp_connector", ROOT / "scripts" / "dp-desires-to-quipu.py")
dp = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = dp  # dataclasses resolve annotations through sys.modules
SPEC.loader.exec_module(dp)


class ConnectorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "desires.db"
        conn = sqlite3.connect(self.db)
        conn.executescript((FIXTURES / "desires.sql").read_text())
        conn.close()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def groups(self, include_uncategorized: bool = False) -> dict[tuple, object]:
        found = dp.read_groups(self.db, include_uncategorized, None)
        return {(g.category, g.subject): g for g in found}

    def test_committed_fixtures_are_current_output(self) -> None:
        groups = dp.read_groups(self.db, False, None)
        for host in ("alpha", "beta"):
            expected = (FIXTURES / f"groups-{host}.ttl").read_text()
            self.assertEqual(dp.to_turtle(host, groups), expected, f"regenerate groups-{host}.ttl")

    def test_new_categories_from_dp_column_or_metadata(self) -> None:
        groups = self.groups()
        missing = groups[("missing-command", "st work item comments")]
        self.assertEqual((missing.count, len(missing.sessions)), (2, 2))
        access = groups[("access-request", "quipu:write graph=urn:aegis:feedback")]
        self.assertEqual(access.tool, "mcp__quipu__quipu_knot")
        rejected = groups[("rejected-call", "gh:api")]
        self.assertEqual(rejected.reason, "unspecified")
        self.assertEqual(rejected.count, 2)

    def test_existing_categories_keep_their_structural_subject(self) -> None:
        groups = self.groups()
        self.assertEqual(groups[("env-need", "cargo-nextest")].count, 2)
        # dp records a turn pattern's session spread in metadata, not session_id.
        self.assertEqual(groups[("turn-pattern", "Read -> Grep -> Read")].session_count, 3)
        self.assertIn(("argument-desire", "st-inbox-stdin"), groups)

    def test_uncategorized_and_unknown_categories(self) -> None:
        categories = {c for c, _ in self.groups()}
        self.assertNotIn("uncategorized", categories)
        self.assertNotIn("future-category", categories)
        with_uncategorized = self.groups(include_uncategorized=True)
        self.assertEqual(with_uncategorized[("uncategorized", "Bash")].count, 1)

    def test_no_raw_call_content_is_emitted(self) -> None:
        turtle = dp.to_turtle("alpha", dp.read_groups(self.db, True, None))
        self.assertNotIn("hunter2", turtle)
        self.assertNotIn("second line", turtle)
        self.assertNotIn("s1", turtle.replace("desire-group-", ""))

    def test_rejection_reason_uses_only_metadata_codes(self) -> None:
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE desires SET error = ? WHERE id = 'd5'",
                         ("RAW-ERROR-SENTINEL /srv/example/path\nmore output",))
        for flags in ([], ["--knot-json"]):
            with self.subTest(flags=flags), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(dp.main(["--db", str(self.db), "--host", "alpha", *flags]), 0)
                output = out.getvalue()
                self.assertNotIn("RAW-ERROR-SENTINEL", output)
                turtle = json.loads(output)["turtle"] if flags else output
                self.assertIn('aegis:rejectionReason "unspecified"', turtle)
                self.assertNotIn("refused: direct", turtle)

        for value in ("policy_denied", "bad/path", "a" * 513, 42):
            meta = {"rejection_reason": value}
            expected = value if value == "policy_denied" else "unspecified"
            self.assertEqual(dp.reason_of("rejected-call", meta), expected)
            self.assertEqual(dp.reason_of("env-need", meta), "")

    def test_since_is_preview_only(self) -> None:
        args = ["--db", str(self.db), "--since", "2026-12-01T10:00:00Z"]
        for flags in (["--post", "unused"], ["--knot-json"]):
            with self.subTest(flags=flags), contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as caught:
                    dp.main(args + flags)
                self.assertEqual(caught.exception.code, 2)
                self.assertIn("--since", err.getvalue())
                self.assertIn(flags[0], err.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(dp.main(args), 0)
            self.assertIn("cargo-nextest", out.getvalue())

    def test_since_compares_inclusive_instants(self) -> None:
        with sqlite3.connect(self.db) as conn:
            conn.execute("DELETE FROM desires WHERE id NOT IN ('d1', 'd2')")
            conn.execute("UPDATE desires SET timestamp = '2026-12-01T11:59:59+02:00' WHERE id = 'd2'")
        for cutoff, expected in [
            ("10:00:00Z", 1),
            ("11:59:59+02:00", 2),
            ("12:00:00.123456789+02:00", 1),
            ("10:00:00.123456790Z", 0),
        ]:
            with self.subTest(cutoff=cutoff):
                groups = dp.read_groups(self.db, False, "2026-12-01T" + cutoff)
                self.assertEqual(sum(g.count for g in groups), expected)

    def test_unsafe_command_tokens_are_dropped(self) -> None:
        self.assertEqual(dp.command_name('{"command": "A=1 B=2 cargo build"}'), "cargo")
        self.assertEqual(dp.command_name('{"command": "$(cat secret) x"}'), "")
        self.assertEqual(dp.command_name("not json"), "")

    def test_knot_body_replaces_one_snapshot_per_host(self) -> None:
        body = dp.knot_body("alpha", "", True)
        self.assertTrue(body["replace_snapshot"])
        self.assertEqual(body["snapshot"], "desire-path:alpha")
        self.assertIn("aegis:DesireGroupShape", body["shapes"])
        self.assertNotIn("shapes", dp.knot_body("alpha", "", False))
        json.dumps(body)

    def test_group_iris_are_stable_and_host_scoped(self) -> None:
        group = dp.read_groups(self.db, False, None)[0]
        self.assertEqual(dp.group_iri("alpha", group), dp.group_iri("alpha", group))
        self.assertNotEqual(dp.group_iri("alpha", group), dp.group_iri("beta", group))

    def test_timestamps_normalise_to_utc_seconds(self) -> None:
        self.assertEqual(dp.timestamp("2026-12-01T10:00:00.123456789Z"), "2026-12-01T10:00:00Z")
        self.assertEqual(dp.timestamp("2026-12-01T12:00:00+02:00"), "2026-12-01T10:00:00Z")

    def test_store_is_opened_read_only(self) -> None:
        before = self.db.read_bytes()
        dp.read_groups(self.db, True, None)
        self.assertEqual(self.db.read_bytes(), before)

    def test_since_filters_rows(self) -> None:
        found = dp.read_groups(self.db, False, "2026-12-07T00:00:00Z")
        self.assertEqual({g.category for g in found}, {"access-request", "turn-pattern", "argument-desire"})

    def test_missing_store_is_refused(self) -> None:
        self.assertEqual(dp.main(["--db", str(Path(self.tmp.name) / "absent.db")]), 2)


class FeedbackPackTest(unittest.TestCase):
    def test_shape(self):
        from pyshacl import validate
        from rdflib import Graph

        shape = Graph().parse(dp.SHAPES)
        for host in ("alpha", "beta"):
            data = Graph().parse(FIXTURES / f"groups-{host}.ttl")
            ok, _, report = validate(data, shacl_graph=shape)
            self.assertTrue(ok, report)

        alpha = (FIXTURES / "groups-alpha.ttl").read_text()
        for old, new in [
            ('desireCategory "rejected-call"', 'desireCategory "missing-command"'),
            ('desireCategory "missing-command"', 'desireCategory "rejected-call"'),
            ('desireCategory "env-need"', 'desireCategory "future-category"'),
            ('desireHost "alpha"', 'desireHost "alpha", "beta"'),
            ('desireHost "alpha"', 'toolInput "raw" ; aegis:desireHost "alpha"'),
            ('desireHost "alpha"', 'sessionId "raw" ; aegis:desireHost "alpha"'),
            ('occurrenceCount "1"', 'occurrenceCount "0"'),
            ('firstSeen "2026', 'firstSeen "2027'),
        ]:
            with self.subTest(new=new):
                self.assertIn(old, alpha)
                invalid = Graph().parse(data=alpha.replace(old, new, 1), format="turtle")
                self.assertFalse(validate(invalid, shacl_graph=shape)[0])

    def test_proposals(self):
        from rdflib import Graph

        data = Graph()
        for host in ("alpha", "beta"):
            data.parse(FIXTURES / f"groups-{host}.ttl")
        manifest = json.loads((ROOT / "queries/desire_proposals.json").read_text())

        def proposals(**kwargs):
            query = manifest["template"]
            for param in manifest["params"]:
                name = param["name"]
                query = query.replace("{" + name + "}", kwargs.get(name, param["default"]))
            return [(str(r.category), str(r.subject), int(r.hosts), int(r.sessionTotal))
                    for r in data.query(query)]

        rows = proposals()
        self.assertEqual(rows[0], ("turn-pattern", "Read -> Grep -> Read", 2, 6))
        self.assertEqual([r[2:] for r in rows], [(2, 6)] + [(2, 4)] * 3 + [(2, 2)] * 2)
        self.assertEqual(proposals(category="rejected-call"), [("rejected-call", "gh:api", 2, 4)])
        self.assertEqual(proposals(min_sessions="4"), rows[:4])


if __name__ == "__main__":
    unittest.main()
