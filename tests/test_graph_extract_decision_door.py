"""The portable graph-extract skill answers the Decision door question.

The worked episode in skills/graph-extract/references/episode-schema.md is
projected the way Quipu writes an episode (node name as rdfs:label, type and
property keys in the store's base namespace) and validated against the
Decision shapes in shapes/core.shapes.ttl, in both namespaces they target.
The same example without a door must be refused with the prompt.
"""
import copy
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/graph-extract"
SCHEMA = SKILL / "references/episode-schema.md"
SHAPES = ROOT / "shapes/core.shapes.ttl"
NAMESPACES = ("http://aegis.gastown.local/ontology/",
              "https://w3id.org/intigraph/quechua/ns#")

try:
    import pyshacl
    from rdflib import RDF, RDFS, Graph, Literal, URIRef
except ImportError:  # pragma: no cover
    pyshacl = None


def example_episode():
    text = SCHEMA.read_text()
    section = text.split("## Example: a Decision with its door", 1)[1]
    block = re.search(r"```json\n(.*?)\n```", section, re.S).group(1)
    return json.loads(block)


def decision_node(episode):
    (node,) = [n for n in episode["nodes"] if n.get("type") == "Decision"]
    return node


def project(episode, ns):
    graph = Graph()
    for node in episode["nodes"]:
        subject = URIRef(ns + node["name"])
        graph.add((subject, RDF.type, URIRef(ns + node["type"])))
        graph.add((subject, RDFS.label, Literal(node["name"])))
        for key, value in node.get("properties", {}).items():
            graph.add((subject, URIRef(ns + key), Literal(value)))
    for edge in episode["edges"]:
        graph.add((URIRef(ns + edge["source"]), URIRef(ns + edge["relation"]),
                   URIRef(ns + edge["target"])))
    return graph


@unittest.skipUnless(pyshacl, "pyshacl not installed")
class GraphExtractDecisionDoor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shapes = Graph().parse(SHAPES)

    def validate(self, episode, ns):
        conforms, _, report = pyshacl.validate(project(episode, ns),
                                               shacl_graph=self.shapes)
        return conforms, report

    def test_example_validates(self):
        episode = example_episode()
        self.assertIn(decision_node(episode)["properties"]["door"], ("two-way", "one-way"))
        for ns in NAMESPACES:
            with self.subTest(ns=ns):
                conforms, report = self.validate(episode, ns)
                self.assertTrue(conforms, report)

    def test_example_without_door_is_refused_with_the_prompt(self):
        episode = copy.deepcopy(example_episode())
        del decision_node(episode)["properties"]["door"]
        for ns in NAMESPACES:
            with self.subTest(ns=ns):
                conforms, report = self.validate(episode, ns)
                self.assertFalse(conforms)
                for part in ("--door two-way", "--door one-way", "--door-override",
                             "does not grant approval"):
                    self.assertIn(part, report)

    def test_override_needs_a_reason_and_excludes_a_door_reason(self):
        cases = ({"door": "override", "doorOverride": "archive"}, True), \
                ({"door": "override"}, False), \
                ({"door": "one-way"}, True), \
                ({"door": "two-way", "doorOverride": "why"}, False)
        for props, expected in cases:
            episode = copy.deepcopy(example_episode())
            node = decision_node(episode)["properties"]
            node.pop("door")
            node.update(props)
            for ns in NAMESPACES:
                with self.subTest(props=props, ns=ns):
                    self.assertEqual(expected, self.validate(episode, ns)[0])

    def test_skill_explains_the_door_without_granting_approval(self):
        text = (SKILL / "SKILL.md").read_text()
        for part in ("`door`", "`doorOverride`", "`two-way`", "`one-way`", "`override`",
                     "grants no approval", "needs the operator", "v0.16.1",
                     "episode-schema.md"):
            self.assertIn(part, text)
        doc = (ROOT / "docs/decision-doors.md").read_text()
        table = [line for line in doc.splitlines() if line.startswith("| v0.1")]
        self.assertTrue(table)
        for row in table:
            self.assertIn(row, text)


if __name__ == "__main__":
    unittest.main()
