"""scripts/question_graphs.py: which stored questions name their own graph."""
import contextlib
import importlib.util
import io
import json
import re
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
    "SELECT ?s WHERE { ?s ?p '{words}', \"{limit}\" . <urn:{thing}> ?p ?o } LIMIT {limit}",
    "SELECT ?s WHERE { ?s ?p '''it's {words}''' . <{thing}> ?p 'a {words} b'@en }",
]
NAMED = [
    ("SELECT ?s WHERE { GRAPH ?g { ?s ?p ?o } }", "GRAPH ?g (graph from a variable)"),
    ("SELECT ?s WHERE { graph$g{ ?s ?p ?o } }", "GRAPH $g (graph from a variable)"),
    ("SELECT ?s WHERE { ?s ?p 1.GRAPH<urn:x>{ ?s ?p ?o } }", "GRAPH <urn:x>"),
    ("SELECT ?s WHERE { GRAPH ex:g { ?s ?p ?o } }", "GRAPH ex:g"),
    ("SELECT ?s WHERE { GRAPH <{thing}> { ?s ?p ?o } }", "GRAPH <{thing}> (graph from a parameter)"),
    ("SELECT ?s FROM <urn:x> WHERE { ?s ?p ?o }", "FROM <urn:x>"),
    ("SELECT ?s\nfrom # a comment\n Named <urn:x> WHERE { ?s ?p ?o }", "FROM <urn:x>"),
    ("SELECT ?s WHERE { SERVICE SILENT ?where { ?s ?p ?o } }", "SERVICE ?where (graph from a variable)"),
    ("SELECT ?s WHERE { <urn:x#y> ?p '#' . GRAPH ?g { ?s ?p ?o } }", "GRAPH ?g (graph from a variable)"),
    (r"SELECT ?s WHERE { ?s ?p 'a\\' . GRAPH ?g { ?s ?p 'b' } }", "GRAPH ?g (graph from a variable)"),
    ("SELECT ?s WHERE { ?s ?p ?o } # note\nGRAPH ?g", "GRAPH ?g (graph from a variable)"),
    (r"SELECT ?s WHERE { \u0047RAPH ?g { ?s ?p ?o } }", "GRAPH ?g (graph from a variable)"),
]
PARAMS = [{"name": "limit", "type": "int"}, {"name": "thing", "type": "iri"}, {"name": "words", "type": "text"}]
#: Each place a parameter can stand in, and the types whose values Quipu makes safe there.
PLACES = [
    ("SELECT ?s WHERE { ?s ?p '%s' }", {"text", "int"}),
    ("SELECT ?s WHERE { ?s ?p '''a ' %s''' }", {"text", "int"}),
    ('SELECT ?s WHERE { ?s ?p "%s" }', {"int"}),
    ('SELECT ?s WHERE { ?s ?p """a " %s""" }', {"int"}),
    ("SELECT ?s WHERE { ?s ?p \"it's '%s'\" }", {"int"}),
    ("SELECT ?s WHERE { ?s ?p <%s> }", {"iri", "int"}),
    ("SELECT ?s WHERE { ?s ?p <urn:x:%s#y> }", {"iri", "int"}),
    ("SELECT ?s WHERE { ?s ?p <urn:a b %s> }", {"int"}),
    ("SELECT ?s WHERE { ?s ?p ?o } LIMIT %s", {"int"}),
    ("SELECT ?s WHERE { ?s ?p ex:%s }", {"int"}),
    (r"SELECT ?s WHERE { ?s ?p ex:a\%s }", set()),
    ("SELECT ?s WHERE { ?s ?p ?o # '%s'\n }", {"int"}),
    ("SELECT ?s WHERE { ?s ?p ?o # <%s>\n }", {"int"}),
    ("SELECT ?s WHERE { ?s ?p 'open %s\n }", {"int"}),
    (r"SELECT ?s WHERE { ?s ?p \u0022%s\u0022 }", {"int"}),
    (r"SELECT ?s WHERE { ?s ?p '\%s' }", set()),
    (r"SELECT ?s WHERE { ?s ?p 'a\u00%s' }", set()),
    (r"SELECT ?s WHERE { ?s ?p <urn:\U0000003%s> }", set()),
]
#: Values that try to end the place they stand in. OTHER is the name of another parameter.
HOSTILE = ["x' . GRAPH ?g { ?a ?b ?c } #", 'x" . GRAPH ?g { ?a ?b ?c } #', "x> . GRAPH ?g { ?a ?b ?c } #",
           "x\\", "\\' GRAPH ?g", "'''", '"""', "\n} GRAPH ?g { #", "{OTHER} GRAPH ?g { ?a ?b ?c } #", "urn:x'", "7"]


def quipu_render(template, params, values):
    """Quipu's own way: one parameter after another. None when it refuses a value."""
    for p in params:
        raw = values[p["name"]]
        if p["type"] == "iri" and re.search(r'[\s\x00-\x1f<>"{}|\\^`]', raw):
            return None
        if p["type"] == "int" and not re.fullmatch(r"[+-]?\d+", raw):
            return None
        if p["type"] == "text":
            raw = raw.replace("\\", "\\\\").replace("'", "\\'")
        template = template.replace("{" + p["name"] + "}", raw)
    return template


def shape(query):
    """The query without the content of its strings, IRIs and numbers."""
    return [kind if kind in ("string", "iri", "number") else token for kind, token in check._tokens(query)]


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

    def test_a_parameter_is_safe_only_where_quipu_makes_it_safe(self):
        for place, safe in PLACES:
            for kind in ("text", "iri", "int", "float", "Text", "", None, 1, ["text"]):
                with self.subTest(place=place, kind=kind):
                    found = check.findings(place % "{x}", [{"name": "x", "type": kind}])
                    self.assertEqual(isinstance(kind, str) and kind in safe, found == [], found)
            with self.subTest(place=place, kind="not declared"):
                self.assertEqual(["{x} has no declared type"], check.findings(place % "{x}"))

    def test_one_bad_place_is_enough(self):
        for good, bad in (("'{x}'", '"{x}"'), ('"{x}"', "'{x}'")):
            found = check.findings(f"SELECT ?s WHERE {{ ?s ?p {good}, {bad} }}", [{"name": "x", "type": "text"}])
            self.assertEqual(["{x} is text and not in single quotes"], found)
        found = check.findings("SELECT ?s WHERE { ?s ?p <{x}>, '{x}' }", [{"name": "x", "type": "iri"}])
        self.assertEqual(["{x} is iri and not in <...>"], found)

    def test_an_iri_filled_in_after_a_text_can_end_its_string(self):
        template = "SELECT ?s WHERE { ?s ?p '{t}' . <{i}> ?q ?s }"
        text, iri = {"name": "t", "type": "text"}, {"name": "i", "type": "iri"}
        values = {"t": "{i} . GRAPH ?g { ?a ?b ?c } } #", "i": "urn:x'"}
        self.assertIn("GRAPH", shape(quipu_render(template, [text, iri], values)))
        self.assertNotIn("GRAPH", shape(quipu_render(template, [iri, text], values)))
        self.assertEqual(["{i} is an iri declared after the text {t}"], check.findings(template, [text, iri]))
        self.assertEqual([], check.findings(template, [iri, text]))

    def test_declarations_that_cannot_be_checked(self):
        template = "SELECT ?s WHERE { ?s ?p '{x}' }"
        x = {"name": "x", "type": "text"}
        self.assertEqual(["{x} is declared twice"], check.findings(template, [x, x]))
        for name in (None, 1, "", " ?s ?p '{x}' ", "x y"):
            with self.subTest(name):
                [found] = check.findings(template, [x, {"name": name, "type": "text"}])
                self.assertIn("can't be checked", found)

    def test_every_question_here_keeps_its_parameters_in_safe_places(self):
        """Also the questions that aren't clean, because they name a graph."""
        for folder in ("queries", "examples/queries"):
            for q in check.questions(ROOT / folder):
                params = q.get("params") or []
                with self.subTest(q["name"]):
                    types, wrong = check._declared(params)
                    self.assertEqual([], wrong + list(check._misplaced(q["template"], types)))
                    plain = {p["name"]: "7" if p["type"] == "int" else "urn:x" for p in params}
                    expected = shape(quipu_render(q["template"], params, plain))
                    # The last IRI is the one that every text before it could name.
                    iri = next((p["name"] for p in reversed(params) if p["type"] == "iri"), "none")
                    for p in params:
                        for value in HOSTILE:
                            values = {**plain, **({iri: "urn:x'"} if iri in plain else {}),
                                      p["name"]: value.replace("OTHER", iri)}
                            query = quipu_render(q["template"], params, values)
                            # A quote that opens nothing, as before a line break, is no SPARQL at all.
                            if query is not None and not {"'", '"'} & set(shape(query)):
                                self.assertEqual(expected, shape(query), values)

    def test_the_catalog_of_this_repository(self):
        code, out, _ = self.run_check(ROOT / "queries")
        report = dict(line.split(": ", 1) for line in out.splitlines() if ": " in line)
        self.assertEqual(1, code)
        self.assertEqual({p.stem for p in (ROOT / "queries").glob("*.json")}, set(report))
        self.assertIn("graph from a parameter", report["mem_directives_for"])
        self.assertIn("GRAPH", report["camayoc_work_item_burndown"])
        self.assertEqual("clean", report["camayoc_verification_population"])
        self.assertEqual("clean", report["camayoc_gp_trajectories_for_topic"])
        self.assertEqual("clean", report["camayoc_falsifiers_not_rerun"])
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
