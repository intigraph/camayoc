"""scripts/question_graphs.py: which stored questions name their own graph."""
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("question_graphs", ROOT / "scripts/question_graphs.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

CLEAN = [
    "SELECT ?s WHERE { ?s ?p ?o }",
    "SELECT ?s WHERE { ?s ?p ?o } # GRAPH ?g",
    "SELECT ?s WHERE { ?s ?p 'GRAPH ?g', \"FROM <urn:x>\" }",
    "SELECT ?s WHERE { ?s ?p '''a ' GRAPH ?g''', \"\"\"a \" \n SERVICE\"\"\" }",
    r"SELECT ?s WHERE { ?s ?p 'it\'s GRAPH ?g', 'a\\' }",
    "PREFIX graph: <urn:graph#> SELECT ?from ?service $graph WHERE { ?from graph:service ex:a.GRAPH, :from, _:graph }",
    "SELECT ?s WHERE { <urn:x#GRAPH> <urn:from> 'x'@from }",
    "SELECT ?s WHERE { ?s ?p '{service}' . <urn:{graph}> ?p ?o } LIMIT {limit}",
]
NAMED = [
    ("SELECT ?s WHERE { GRAPH ?g { ?s ?p ?o } }", "GRAPH ?g (graph from a variable)"),
    ("SELECT ?s WHERE { graph$g{ ?s ?p ?o } }", "GRAPH $g (graph from a variable)"),
    ("SELECT ?s WHERE { ?s ?p 1.GRAPH<urn:x>{ ?s ?p ?o } }", "GRAPH <urn:x>"),
    ("SELECT ?s WHERE { GRAPH ex:g { ?s ?p ?o } }", "GRAPH ex:g"),
    ("SELECT ?s WHERE { GRAPH <{plane}> { ?s ?p ?o } }", "GRAPH <{plane}> (graph from a parameter)"),
    ("SELECT ?s FROM <urn:x> WHERE { ?s ?p ?o }", "FROM <urn:x>"),
    ("SELECT ?s\nfrom # a comment\n Named <urn:x> WHERE { ?s ?p ?o }", "FROM <urn:x>"),
    ("SELECT ?s WHERE { SERVICE SILENT ?where { ?s ?p ?o } }", "SERVICE ?where (graph from a variable)"),
    ("SELECT ?s WHERE { <urn:x#y> ?p '#' . GRAPH ?g { ?s ?p ?o } }", "GRAPH ?g (graph from a variable)"),
    (r"SELECT ?s WHERE { ?s ?p 'a\\' . GRAPH ?g { ?s ?p 'b' } }", "GRAPH ?g (graph from a variable)"),
    ("SELECT ?s WHERE { ?s ?p ?o } # note\nGRAPH ?g", "GRAPH ?g (graph from a variable)"),
    (r"SELECT ?s WHERE { \u0047RAPH ?g { ?s ?p ?o } }", "GRAPH ?g (graph from a variable)"),
    ("SELECT ?s WHERE { ?s ?p ?o . {words} }", "{words} stands outside a string or IRI"),
]
PARAMS = [{"name": "limit", "type": "int"}, {"name": "words", "type": "text"}]


class QuestionGraphs(unittest.TestCase):
    def run_check(self, target):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return check.main([str(target)]), out.getvalue(), err.getvalue()

    def test_comments_strings_and_names_do_not_count(self):
        for template in CLEAN:
            with self.subTest(template):
                self.assertEqual([], check.findings(template, PARAMS))

    def test_every_way_to_name_a_graph_is_found(self):
        for template, found in NAMED:
            with self.subTest(template):
                self.assertEqual([found], check.findings(template, PARAMS))

    def test_the_catalog_of_this_repository(self):
        code, out, _ = self.run_check(ROOT / "queries")
        report = dict(line.split(": ", 1) for line in out.splitlines() if ": " in line)
        self.assertEqual(1, code)
        self.assertEqual({p.stem for p in (ROOT / "queries").glob("*.json")}, set(report))
        self.assertIn("graph from a parameter", report["mem_directives_for"])
        self.assertIn("GRAPH", report["camayoc_work_item_burndown"])
        self.assertEqual("clean", report["camayoc_verification_population"])
        self.assertNotIn("SERVICE", out)  # only {service} and ?service are there

    def test_a_catalog_file_and_one_that_cannot_be_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "catalog.json")
            path.write_text(json.dumps({"queries": [{"name": "a", "template": CLEAN[0]}]}))
            self.assertEqual((0, "a: clean\n1 questions, 1 clean, 0 not\n", ""), self.run_check(path))
            for text in ('{"queries": [{"name": "a"}]}', '[{"name": "a: clean\\nb", "template": ""}]', "[]", "{", '["a"]'):
                path.write_text(text)
                code, out, err = self.run_check(path)
                self.assertEqual((2, ""), (code, out), text)
                self.assertIn("UNKNOWN", err)
            self.assertEqual(2, self.run_check(Path(tmp, "missing.json"))[0])


if __name__ == "__main__":
    unittest.main()
