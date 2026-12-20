import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/github/dataset"
EVIDENCE = [FIXTURES / f"{name}.json" for name in ("watch", "catalog", "pins")]
GRAPH = "https://example.org/operational/github"
BASE = GRAPH + "/repo/Ul8x"
FORK = GRAPH + "/repo/Ul8z"
MEMBER = "urn:inGitHubRepository"
TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
PROV = "http://www.w3.org/ns/prov#"
INTEGER = "^^<http://www.w3.org/2001/XMLSchema#integer>"


def quad(s, p, o, graph=BASE):
    return f"<urn:{s}> <{p}> {o} <{graph}> .\n"


LINK = quad("activity", MEMBER, "<urn:github.R_1>")
FOREIGN = quad("activity", "urn:head", "<urn:branch>")
DERIVED = quad("detail", PROV + "wasDerivedFrom", "<urn:episode>")
ROWS = [
    LINK, FOREIGN, quad("activity", TYPE, "<urn:GitHubActivity>"),
    quad("activity", PROV + "wasGeneratedBy", "<urn:episode>"),
    quad("episode", "urn:label", '"private-fixture"@en'), DERIVED,
    quad("detail", "urn:number", '"01"' + INTEGER),
    quad("branch", MEMBER, "<urn:github.R_3>", FORK),
    quad("github.R_3", TYPE, "<urn:GitHubRepository>", FORK),
]
MEMBERS = "".join(ROWS)
SOURCE = MEMBERS.replace(BASE, GRAPH).replace(FORK, GRAPH)


class GraphParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.home = Path(directory.name)
        cls.env = {"HOME": str(cls.home), "CAMAYOC_PLANE_NS": "https://example.org/plane/"}
        cls.manifest = subprocess.check_output(
            [sys.executable, "-B", ROOT / "scripts/github_dataset_manifest.py", *EVIDENCE],
            env=cls.env, timeout=10)

    def check(self, code, members=MEMBERS, source=SOURCE, expected=len(ROWS), manifest=None):
        paths = [self.home / name for name in ("manifest", "source", "members")]
        for path, data in zip(paths, (manifest or self.manifest, source.encode(), members.encode())):
            path.write_bytes(data)
        result = subprocess.run(
            [sys.executable, "-B", ROOT / "scripts/github_graph_parity.py", *EVIDENCE,
             *paths, "--namespace", "urn:", "--expected", str(expected)],
            env=self.env, timeout=10, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr)
        for secret in (b"private-fixture", b"urn:", b"example.org", b"store-shared"):
            self.assertNotIn(secret, result.stdout + result.stderr)
        if code == 2:
            self.assertEqual(result.stdout, b"")
            self.assertEqual(result.stderr, b"graph parity refused\n")
            return
        report = json.loads(result.stdout)
        self.assertEqual(report["parity"], code == 0)
        return report

    def test_round_trip(self):
        report = self.check(0)
        hashes = report["sha256"]
        self.assertEqual(hashes["source"], hashes["restored"])
        self.assertEqual(hashes["mapped"], hashes["proposed"])
        self.assertNotEqual(hashes["mapped"], hashes["source"])
        reordered = "".join(reversed(ROWS)).replace('"01"', r'"0\u0031"')
        self.assertEqual(self.check(0, reordered + LINK, SOURCE + SOURCE), report)

    def test_same_count_changes(self):
        for old, new in [('"01"', '"1"'), (INTEGER, ""), ("@en", "@fr"),
                         ("<urn:branch>", '"urn:branch"'), ("urn:head", "urn:other")]:
            with self.subTest(new=new):
                report = self.check(1, MEMBERS.replace(old, new, 1))
                self.assertFalse(report["inverse"])
                self.assertEqual((report["missing"], report["extra"]), (1, 1))

    def test_wrong_owner_and_inverse_collision(self):
        moved = FOREIGN.replace(BASE, FORK)
        report = self.check(1, MEMBERS.replace(FOREIGN, moved))
        self.assertTrue(report["inverse"])
        self.assertFalse(report["forward"])
        self.assertFalse(self.check(1, MEMBERS + moved)["inverse"])

    def test_retractions(self):
        self.assertEqual(self.check(1, MEMBERS.replace(LINK, ""))["membership_retractions"], 1)
        self.assertEqual(self.check(1, MEMBERS.replace(DERIVED, ""))["missing"], 1)

    def test_invalid_source(self):
        for extra in [quad("orphan", "urn:p", '"private-fixture"', GRAPH),
                      quad("activity", MEMBER, "<urn:github.R_3>", GRAPH),
                      quad("other", MEMBER, "<urn:github.unknown>", GRAPH)]:
            self.check(2, source=SOURCE + extra, expected=len(ROWS) + 1)
        self.check(2, expected=len(ROWS) + 1)
        self.check(2, source=SOURCE + LINK)
        self.check(2, source=SOURCE.replace("<urn:branch>", "_:b"))

    def test_refuse_malformed_or_unauthorized_candidate(self):
        for data in [MEMBERS + "private-fixture", MEMBERS.replace(BASE, GRAPH),
                     MEMBERS.replace(FORK, "urn:other"), MEMBERS.replace("<urn:branch>", "_:b")]:
            self.check(2, data)

    def test_stale_manifest(self):
        for key in ("generation", "tx"):
            manifest = json.loads(self.manifest)
            target = manifest if key == "generation" else manifest["owners"][0]
            target[key] -= 1
            self.check(2, manifest=json.dumps(manifest).encode())
