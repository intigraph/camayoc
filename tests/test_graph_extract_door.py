"""The Decision example in the graph-extract skill against this repository's shapes.

It is here and not beside the skill's own test because `just test` runs this
directory, and the skill is also copied to places that do not have the shapes.
"""
import copy
import json
from pathlib import Path
import re
import unittest
from urllib.error import HTTPError

from pyshacl import validate
from rdflib import Graph, Literal, Namespace, RDF, RDFS

import test_decision_doors as doors
from quipu_bin_guard import requires_quipu_memory_server

ROOT = Path(__file__).resolve().parents[1]
NS = Namespace("http://aegis.gastown.local/ontology/")
SCHEMA = ROOT / "skills/graph-extract/references/episode-schema.md"
SHAPES = ("core", "agent-memory")


def blocks():
    """The JSON blocks of the section with the Decision example, in order."""
    section = SCHEMA.read_text().split("## Example: a Decision with its door")[1].split("\n## ")[0]
    return [json.loads(block) for block in re.findall(r"```json\n(.*?)```", section, re.S)]


def variant(**changes):
    """The example with other door properties. None removes one."""
    episode = copy.deepcopy(blocks()[0])
    properties = decision(episode)["properties"]
    for key, value in changes.items():
        properties.pop(key, None)
        if value is not None:
            properties[key] = value
    return episode


def decision(episode):
    [node] = [n for n in episode["nodes"] if n["type"] == "Decision"]
    return node


INVALID = {
    "no door": {"door": None},
    "an unknown door": {"door": "maybe"},
    "an override without a reason": {"door": "override"},
    "a reason beside a door": {"doorOverride": "Because."},
}


class ExampleShapes(unittest.TestCase):
    def check(self, episode):
        """Validate as the store does: node names are IRIs and labels, relations are predicates."""
        data = Graph()
        for node in episode["nodes"]:
            data.add((NS[node["name"]], RDF.type, NS[node["type"]]))
            data.add((NS[node["name"]], RDFS.label, Literal(node["name"])))
            for key, value in node.get("properties", {}).items():
                data.add((NS[node["name"]], NS[key], Literal(value)))
        for edge in episode["edges"]:
            data.add((NS[edge["source"]], NS[edge["relation"]], NS[edge["target"]]))
        shapes = Graph()
        for name in SHAPES:
            shapes.parse(ROOT / f"shapes/{name}.shapes.ttl")
        conforms, _, report = validate(data, shacl_graph=shapes)
        return conforms, report

    def test_the_example_and_its_override_are_accepted(self):
        for changes in ({}, blocks()[1], {"door": "one-way"}):
            with self.subTest(changes):
                conforms, report = self.check(variant(**changes))
                self.assertTrue(conforms, report)

    def test_without_a_valid_door_it_is_refused(self):
        for name, changes in INVALID.items():
            with self.subTest(name):
                conforms, report = self.check(variant(**changes))
                self.assertFalse(conforms)
                self.assertIn("--door", report)

    def test_the_version_table_is_the_one_in_the_docs(self):
        def table(path):
            return re.search(r"^\| Quipu tested .*?(?=\n\n)", path.read_text(), re.S | re.M).group()
        self.assertEqual(table(ROOT / "docs/decision-doors.md"), table(SCHEMA))


@requires_quipu_memory_server
class ExampleOnServer(doors.DoorStore, unittest.TestCase):
    """The same episodes, posted to a real server with default settings."""

    server_bin = doors.QUIPU_MEMORY_SERVER
    test_quechua = None  # The example uses the names of the original profile.

    def check_writes(self, ns):
        for name in SHAPES:
            self.post("/shapes", {"action": "load", "name": name,
                                  "turtle": (ROOT / f"shapes/{name}.shapes.ttl").read_text()})
        # A store refuses a type that no loaded shape names; these come with a deployment's own shapes.
        self.post("/shapes", {"action": "load", "name": "other", "turtle":
                  f"@prefix a: <{ns}> . @prefix sh: <http://www.w3.org/ns/shacl#> . "
                  "a:OtherShape a sh:NodeShape ; sh:targetClass a:Person , a:GitRepo ."})
        for name, changes in INVALID.items():
            with self.subTest(name):
                with self.assertRaises(HTTPError) as error:
                    self.post("/episode", variant(**changes))
                with error.exception as response:
                    self.assertEqual(400, response.code)
                    self.assertIn("--door", response.read().decode())
        iri = decision(variant())["name"]
        self.assertEqual([], self.values(ns, iri, "chose"))
        self.assertEqual("created", self.post("/episode", variant())["outcome"])
        self.assertEqual(["two-way"], self.values(ns, iri, "door"))
