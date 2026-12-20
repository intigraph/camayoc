import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from scripts import github_graph_census as tool


def quad(s, p, o, graph="urn:g"):
    return f"{s} <{p}> {o} <{graph}> .\n"


MEMBER = "urn:inGitHubRepository"
BASE = quad("<urn:s>", MEMBER, "<urn:r>")
REF = quad("<urn:s>", "urn:ref", "<urn:o>")
FORK = quad("<urn:o>", MEMBER, "<urn:t>")


class CensusTests(unittest.TestCase):
    def run_tool(self, data, expected, status=0):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.nq"
            path.write_bytes(data.encode() if isinstance(data, str) else data)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = tool.main([str(path), "--graph", "urn:g", "--namespace", "urn:",
                                  "--expected", str(expected)])
            self.assertEqual(code, status)
            if status == 2:
                self.assertEqual(out.getvalue(), "")
                return
            return json.loads(out.getvalue())

    def test_foreign_reference_counted_once_at_source(self):
        result = self.run_tool(BASE + REF + FORK + REF, 3)
        self.assertEqual(result["memberships"], 2)
        self.assertEqual(result["assigned"], 3)
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(result["repositories"], {
            "urn:r": {"quads": 2, "foreign_references": 1},
            "urn:t": {"quads": 1, "foreign_references": 0},
        })

    def test_shared_subject_and_unknown_block_even_when_reconciled(self):
        data = BASE + REF + quad("<urn:s>", MEMBER, "<urn:t>")
        data += quad("<urn:o>", MEMBER, "<urn:r>", "urn:other")
        data += quad("<urn:o>", "urn:name", '"unknown"') + quad("<urn:r>", "urn:name", '"repo"')
        result = self.run_tool(data, 5, 1)
        self.assertTrue(result["reconciled"])
        self.assertEqual((result["assigned"], result["ambiguous"], result["unassigned"]), (1, 3, 1))

    def test_episode_activity_and_blank_node_chain(self):
        data = quad("_:b", "urn:label", '"one"') + quad("_:b", "urn:label", '"two"')
        data += quad("_:b", tool.DERIVED.value, "_:episode")
        data += quad("_:episode", "urn:name", '"event"')
        data += quad("<urn:s>", tool.GENERATED.value, "_:episode")
        data += quad("<urn:s>", tool.TYPE.value, "<urn:GitHubActivity>") + BASE
        data += quad("_:b", MEMBER, "<urn:t>", "urn:other")
        data += quad("<urn:t>", tool.TYPE.value, "<urn:GitHubRepository>")
        result = self.run_tool(data, 8)
        self.assertEqual(result["repositories"]["urn:r"]["quads"], 7)
        self.assertEqual(result["repositories"]["urn:t"]["quads"], 1)

    def test_conflicting_provenance_and_cycle(self):
        data = BASE + FORK + quad("<urn:s>", tool.GENERATED.value, "<urn:o>")
        data += quad("_:a", tool.DERIVED.value, "_:b") + quad("_:b", tool.DERIVED.value, "_:a")
        result = self.run_tool(data, 5, 1)
        self.assertEqual((result["ambiguous"], result["unassigned"]), (2, 2))

    def test_rdf_identity(self):
        integer = "^^<http://www.w3.org/2001/XMLSchema#integer>"
        data = BASE + "".join(quad("<urn:s>", "urn:n", value + integer)
                              for value in ('"01"', '"1"', r'"\u0031"'))
        self.assertEqual(self.run_tool(data, 3)["duplicates"], 1)

    def test_partial_or_empty(self):
        self.assertFalse(self.run_tool(BASE, 2, 1)["reconciled"])
        self.assertFalse(self.run_tool("", 0, 1)["qualified"])

    def test_malformed_tail_never_emits_totals(self):
        for tail in (b"<urn:broken>", b"#\xff", b"\xff", quad("<urn:o>", MEMBER, '"bad"').encode(),
                     b'<urn:s> <urn:p> "bad\\q" <urn:other> .'):
            with self.subTest(tail=tail):
                self.run_tool(BASE.encode() + tail, 1, 2)
