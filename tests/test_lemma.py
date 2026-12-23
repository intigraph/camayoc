"""Lemmas: consistency, person-only acceptance, and the report by question."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

from pyshacl import validate
from rdflib import Graph, Literal, RDF, SH, URIRef

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import coverage_tables  # noqa: E402
import lemma  # noqa: E402
import test_cy_cli as cy  # noqa: E402
from quipu_bin_guard import QUIPU_REPORT, requires_quipu_memory_server, requires_quipu_report  # noqa: E402
from quipu_bin_guard import QUIPU_MEMORY_SERVER  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/lemma"
MEMORY = ROOT / "shapes/agent-memory.shapes.ttl"
CANDIDATES = lemma.PACK / "candidate-shapes.ttl"
L = "https://w3id.org/intigraph/camayoc/id/lemma/"
PERSON = URIRef("https://example.org/ana")


def pack():
    return lemma.load([lemma.PACK / "lemmas.ttl"])


def decide(graph, name, status, who=PERSON, person=True):
    node = URIRef(L + name)
    graph.set((node, lemma.SCHEMA.creativeWorkStatus, Literal(status)))
    if who is not None:
        graph.add((node, lemma.AEGIS.decidedBy, who))
        if person:
            graph.add((who, RDF.type, lemma.AEGIS.Person))
    return graph


class PackTests(unittest.TestCase):
    def setUp(self):
        self.graph = pack()
        self.memory = lemma.load([MEMORY])
        self.candidates = lemma.load([CANDIDATES])
        self.shapes = self.memory + self.candidates
        self.admission = lemma.load([ROOT / "shapes/lemma.shapes.ttl"])

    def admits(self, graph):
        return validate(graph, shacl_graph=self.admission)[0]

    def test_the_shipped_pack_is_consistent_and_admissible(self):
        self.assertEqual([], lemma.check(self.graph, self.shapes))
        self.assertTrue(self.admits(self.graph))

    def test_the_pack_declares_nothing_in_quechuas_namespace(self):
        # Shared terms belong to Quechua; using one it has not published mints it.
        quechua = "https://w3id.org/intigraph/quechua/ns#"
        terms = {str(term) for graph in (self.graph, self.candidates, self.admission)
                 for triple in graph for term in triple}
        self.assertEqual([], [term for term in terms if term.startswith(quechua)])

    def test_manifest_names_files_that_exist(self):
        manifest = json.loads((lemma.PACK / "manifest.json").read_text())
        for key in ("data", "shapes", "candidate_shapes", "vocabulary"):
            for path in manifest[key]:
                self.assertTrue((lemma.PACK / path).is_file(), path)
        self.assertTrue((lemma.PACK / manifest["competency"]).is_file())

    def test_every_memory_question_is_declared_and_has_a_lemma(self):
        asked = {q.id for q in lemma.competency.parse_suite(ROOT / "competency")
                 if q.source == "agent-memory.md"}
        self.assertEqual(asked, set(lemma.questions_in(self.graph).values()))
        used = {q for item in lemma.lemmas_in(self.graph) for q in item.questions}
        self.assertEqual(set(lemma.questions_in(self.graph)), used)

    def test_a_question_reads_the_class_its_stored_query_selects(self):
        table = coverage_tables.SLICES["agent-memory"]
        for question, identifier in lemma.questions_in(self.graph).items():
            query = table[int(identifier.split("#")[1])]["query"]
            template = json.loads((ROOT / f"queries/{query}.json").read_text())["template"]
            selected = set(re.findall(r"WHERE \{ \?iri a aegis:(\w+)", template))
            declared = {lemma.local(c) for c in self.graph.objects(question, lemma.SCHEMA.about)}
            self.assertEqual(selected, declared, identifier)

    def test_model_drafts_ship_unaccepted_and_release_nothing(self):
        for item in lemma.lemmas_in(self.graph):
            self.assertEqual(("model", "proposed"), (item.origin, item.status), item.id)
        out, released, withheld = lemma.enforceable(self.graph, self.candidates)
        self.assertEqual((0, []), (len(out), released))
        self.assertEqual(4, len(withheld))

    def test_a_persons_acceptance_releases_only_that_shape(self):
        decide(self.graph, "record-superseded-at", "accepted")
        self.assertEqual([], lemma.check(self.graph, self.shapes))
        self.assertTrue(self.admits(self.graph))
        out, released, _ = lemma.enforceable(self.graph, self.candidates)
        self.assertEqual([lemma.AEGIS.MemorySupersededAtShape], released)
        self.assertEqual(released, list(out.subjects(RDF.type, SH.NodeShape)))
        self.assertTrue(lemma.emits(out, released[0]))

    def test_acceptance_without_a_person_is_refused_by_check_and_shape(self):
        for who, person in ((None, False), (URIRef("https://example.org/agent"), False)):
            with self.subTest(who=who):
                graph = decide(pack(), "record-expiry-utc", "accepted", who, person)
                self.assertTrue(any("without exactly one deciding Person" in p
                                    for p in lemma.check(graph, self.shapes)))
                self.assertFalse(self.admits(graph))

    def test_a_shape_shared_with_an_unaccepted_lemma_is_withheld(self):
        decide(self.graph, "record-superseded-at", "accepted")
        self.graph.add((URIRef(L + "record-review-date"), lemma.CL.enforcedBy,
                        lemma.AEGIS.MemorySupersededAtShape))
        self.assertEqual([], lemma.enforceable(self.graph, self.candidates)[1])

    def test_check_finds_each_kind_of_drift(self):
        chose = URIRef(L + "decision-chose")
        later = URIRef(L + "record-superseded-at")
        question = next(q for q, i in lemma.questions_in(self.graph).items() if i.endswith("#1"))
        cases = (
            ("level and severity disagree", lambda g, s: g.set((chose, lemma.CL.level, Literal("SHOULD"))),
             "raises Violation"),
            ("path the shape does not constrain",
             lambda g, s: g.set((chose, lemma.CL.onPath, lemma.AEGIS.nope)), "no constraint on nope"),
            ("unknown enforcer", lambda g, s: g.set((chose, lemma.CL.enforcedBy, lemma.AEGIS.NoShape)),
             "NoShape is not a known"),
            ("question reworded", lambda g, s: g.set((question, lemma.SCHEMA.text, Literal("What?"))),
             "text differs"),
            ("advisory shape that /knot would refuse on",
             lambda g, s: s.remove((lemma.AEGIS.MemorySupersededAtShape, None, Literal("emit"))),
             "lacks quipu:onViolation"),
            ("MUST shape that Quipu would write past",
             lambda g, s: s.add((lemma.AEGIS.MemoryExpiryShape, lemma.ON_VIOLATION[0], Literal("emit"))),
             "is MUST but MemoryExpiryShape has quipu:onViolation"),
            ("no question", lambda g, s: g.remove((later, lemma.CL.fromQuestion, None)),
             "no question depends on it"),
        )
        for name, change, expected in cases:
            with self.subTest(name):
                graph, shapes = pack(), lemma.load([MEMORY, CANDIDATES])
                change(graph, shapes)
                self.assertTrue(any(expected in p for p in lemma.check(graph, shapes)),
                                lemma.check(graph, shapes))


class ReportTests(unittest.TestCase):
    """The recorded report is Quipu's own output for the dirty fixture."""

    def setUp(self):
        self.graph = pack()
        self.shapes = lemma.load([MEMORY, CANDIDATES])
        self.data = lemma.load([FIXTURES / "memory.ttl"])
        self.rows = lemma.read_results(json.loads((FIXTURES / "report.json").read_text()))

    def run_report(self, shapes=None, data=None, rows=None):
        result = lemma.report(self.graph, shapes or self.shapes,
                              self.data if data is None else data,
                              self.rows if rows is None else rows)
        return ({e["lemma"]: e for e in result["lemmas"]},
                {q["question"].split("#")[1]: q for q in result["questions"]}, result)

    def test_failures_land_on_the_lemma_and_node_that_caused_them(self):
        entries, _, result = self.run_report()
        failed = {k: [n.rsplit("/", 1)[-1] for n in e["failures"]]
                  for k, e in entries.items() if e["failures"]}
        self.assertEqual({"decision-chose": ["d2"], "record-label": ["d3"],
                          "record-expiry-utc": ["d3"], "record-superseded-at": ["r1"],
                          "record-recorded-at-utc": ["h1"], "record-superseded-at-utc": ["h1"]}, failed)
        # recordedBy is constrained, and no question depends on it.
        self.assertEqual(["https://example.org/r2"], [r["focus_node"] for r in result["unattributed"]])

    def test_verdicts_keep_unchecked_and_empty_apart_from_ok(self):
        entries, _, _ = self.run_report()
        self.assertEqual("OK", entries["decision-about"]["verdict"])
        self.assertEqual("NO DATA", entries["preference-prefers"]["verdict"])
        self.assertEqual("UNENFORCED", entries["record-key"]["verdict"])
        self.assertEqual("GAP", entries["record-superseded-at"]["verdict"])
        entries, _, _ = self.run_report(shapes=lemma.load([MEMORY]))
        self.assertEqual("NOT CHECKED", entries["record-expiry-utc"]["verdict"])

    def test_only_acceptance_makes_a_question_untrustworthy(self):
        _, questions, _ = self.run_report()
        self.assertEqual("UNTRUSTWORTHY IF ACCEPTED", questions["1"]["verdict"])
        decide(self.graph, "decision-chose", "accepted")
        _, questions, _ = self.run_report()
        self.assertEqual(["1", "2"], [k for k, q in questions.items() if q["verdict"] == "UNTRUSTWORTHY"])
        decide(self.graph, "decision-chose", "rejected")
        _, questions, _ = self.run_report()
        self.assertEqual([], questions["1"]["breached"])

    def test_a_defect_counts_only_against_questions_that_read_the_record(self):
        # record-label is shared by every question; only the Decision d3 breaks it.
        _, questions, _ = self.run_report()
        self.assertEqual(["1", "2", "7"],
                         [k for k, q in questions.items() if "record-label" in q["breached_proposals"]])
        self.assertEqual("UNKNOWN", questions["4"]["verdict"])

    def test_a_recording_instant_that_is_not_utc_counts_against_the_text_comparisons(self):
        # h1 is a valid xsd:dateTime, so the lemma on the same path is still OK.
        entries, questions, _ = self.run_report()
        self.assertEqual("OK", entries["record-recorded-at"]["verdict"])
        self.assertEqual(["6", "7"], [k for k, q in questions.items()
                                      if "record-recorded-at-utc" in q["breached_proposals"]])

    def test_a_breach_in_another_class_does_not_hide_an_enforcer_that_did_not_run(self):
        # d3 breaks record-label. Question 4 reads no Decision, so for it the
        # lemma is not breached, and the second enforcer decides the verdict.
        label = URIRef(L + "record-label")
        _, questions, _ = self.run_report()
        self.assertNotIn("record-label", questions["4"]["unchecked"])
        self.graph.add((label, lemma.CL.enforcedBy, URIRef("urn:quipu:query:labels")))
        _, questions, _ = self.run_report()
        self.assertIn("record-label", questions["4"]["unchecked"])
        self.assertIn("record-label", questions["1"]["breached_proposals"])

    def test_no_failures_is_still_unknown_while_a_must_is_unenforced(self):
        entries, questions, _ = self.run_report(data=Graph(), rows=[])
        self.assertEqual({"UNKNOWN"}, {q["verdict"] for q in questions.values()})
        self.assertIn("record-key", questions["6"]["unchecked"])
        self.assertNotIn("OK", {e["verdict"] for e in entries.values()})

    def test_the_question_verdicts_below_unknown(self):
        def entry(verdict, level="MUST"):
            return {"lemma": "x", "verdict": verdict, "level": level, "status": "accepted"}
        self.assertEqual("NO BREACH", lemma.judge([entry("OK")])["verdict"])
        self.assertEqual("DEGRADED", lemma.judge([entry("OK"), entry("GAP", "SHOULD")])["verdict"])
        self.assertEqual("UNKNOWN", lemma.judge([])["verdict"])

    def test_a_body_that_is_not_a_report_is_refused(self):
        for body in ({}, [], {"error": "unauthorized"}, {"conforms": False},
                     {"conforms": False, "results": []}, {"conforms": False, "results": [{}]}):
            with self.subTest(body=body), self.assertRaises(lemma.Unusable):
                lemma.read_results(body)
        self.assertEqual([], lemma.read_results({"conforms": True, "count": 1}))

    def test_the_command_exits_one_only_on_an_accepted_breach(self):
        command = [sys.executable, str(ROOT / "scripts/lemma.py"), "report", "--with-candidates",
                   "--results", str(FIXTURES / "report.json"), "--data", str(FIXTURES / "memory.ttl")]
        self.assertEqual(0, subprocess.run(command, capture_output=True).returncode)
        manifest = json.loads((lemma.PACK / "manifest.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            for key in ("shapes", "candidate_shapes"):
                manifest[key] = [str((lemma.PACK / path).resolve()) for path in manifest[key]]
            Path(tmp, "manifest.json").write_text(json.dumps(manifest))
            for name, expected in (("decision-chose", 1), ("decision-about", 0)):
                with self.subTest(name):
                    decide(pack(), name, "accepted").serialize(Path(tmp, "lemmas.ttl"), format="turtle")
                    run = subprocess.run([*command, "--pack", tmp], capture_output=True, text=True)
                    self.assertEqual(expected, run.returncode, run.stderr)
                    self.assertEqual(bool(expected), " UNTRUSTWORTHY  " in run.stdout)


@requires_quipu_report
class QuipuReportTests(unittest.TestCase):
    def test_quipu_still_prints_the_recorded_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            shapes = Path(tmp, "shapes.ttl")
            shapes.write_text(MEMORY.read_text() + "\n" + CANDIDATES.read_text())
            run = subprocess.run([QUIPU_REPORT, "validate", "--shapes", str(shapes), "--format", "json",
                                  "--data", str(FIXTURES / "memory.ttl")],
                                 cwd=tmp, capture_output=True, text=True, timeout=60)

        def keys(rows):
            return sorted((r["focus_node"], r["path"], r["severity"]) for r in rows)
        self.assertEqual(keys(json.loads((FIXTURES / "report.json").read_text())["results"]),
                         keys(json.loads(run.stdout)["results"]))


@requires_quipu_memory_server
class SeverityGateTests(unittest.TestCase):
    """What the write gate does with each severity, on both write paths.

    Only the combinations the design relies on are asserted: a Violation always
    refuses, and an emit shape never does.
    """

    post = classmethod(cy.LocalStoreTests.post.__func__)

    def writes(self, severity, emit):
        """(knot admitted, episode admitted) for a record breaking the shape."""
        shape = ("@prefix sh: <http://www.w3.org/ns/shacl#> . @prefix ex: <http://ex.org/> .\n"
                 "ex:S a sh:NodeShape ; sh:targetClass ex:Thing ;\n"
                 + ('<http://quipu.dev/ontology/onViolation> "emit" ;\n' if emit else "")
                 + f"sh:property [ sh:path ex:p ; sh:minCount 1 ; sh:severity sh:{severity} ] .\n")
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, ".bobbin").mkdir()
            Path(tmp, ".bobbin/config.toml").write_text('[quipu]\nbase_ns = "http://ex.org/"\n')
            bind = f"127.0.0.1:{cy.free_port()}"
            type(self).base = "http://" + bind
            with subprocess.Popen([QUIPU_MEMORY_SERVER, "--db", "s.db", "--bind", bind], cwd=tmp,
                                  env={"HOME": tmp, "PATH": os.environ["PATH"]},
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as server:
                try:
                    for _ in range(150):
                        try:
                            self.post("/health")
                            break
                        except OSError:
                            time.sleep(.1)
                    else:
                        self.fail("local server did not start")
                    self.post("/shapes", {"action": "load", "name": "s", "turtle": shape})
                    knot = self.post("/knot", {"actor": "t", "turtle":
                                               "@prefix ex: <http://ex.org/> . ex:a a ex:Thing ."})
                    try:
                        self.post("/episode", {"name": "e", "episode_body": "x", "source": "t",
                                               "nodes": [{"name": "b", "type": "Thing"}], "edges": []})
                        episode = True
                    except OSError as error:
                        self.assertEqual(400, error.code)
                        error.close()
                        episode = False
                    return knot["conforms"], episode
                finally:
                    server.terminate()

    def test_violation_refuses_and_emit_never_does(self):
        self.assertEqual((False, False), self.writes("Violation", emit=False))
        for severity in ("Warning", "Info"):
            with self.subTest(severity):
                self.assertEqual((True, True), self.writes(severity, emit=True))


if __name__ == "__main__":
    unittest.main()
