"""Decision classification and the legacy reuse boundary on a disposable store.

Quipu 0.16.1 is the oldest tested server that refuses an unclassified episode by
default and still lets a Decision older than the rule be reused. The full
contract therefore runs on the separately pinned memory server. The older
compatibility server has its own suite below, with what it does guarantee.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from urllib.error import HTTPError

import test_cy_cli as cy
from quipu_bin_guard import QUIPU_MEMORY_SERVER, _guard

COMMON = {"sourceKind": "observed", "chose": "Use paper"}
VALID = ({"door": "one-way"}, {"door": "two-way"},
         {"door": "override", "doorOverride": "archive"})
INVALID = ({}, {"door": "unknown"}, {"door": "override"},
           {"doorOverride": "archive"},
           {"door": "override", "doorOverride": " "},
           {"door": "override", "doorOverride": ""},
           {"door": "one-way", "doorOverride": "why"})

# Only the rule pairing a door with its reason refuses these two.
MISMATCHED = ({"door": "override"}, {"door": "one-way", "doorOverride": "why"})


class DoorStore:
    """One disposable server per namespace; subclasses choose the server."""

    post = classmethod(cy.LocalStoreTests.post.__func__)
    server_bin = None
    extra_config = ""

    def test_original(self):
        self.run_store(cy.A)

    def test_quechua(self):
        self.run_store("https://w3id.org/intigraph/quechua/ns#")

    def run_store(self, ns):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp, ".bobbin")
            config.mkdir()
            (config / "config.toml").write_text(f'[quipu]\nbase_ns = "{ns}"\n{self.extra_config}')
            bind = f"127.0.0.1:{cy.free_port()}"
            type(self).base = "http://" + bind
            with subprocess.Popen([self.server_bin, "--db", "store.db", "--bind", bind],
                                  cwd=tmp, env={"HOME": tmp, "PATH": os.environ["PATH"]},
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
                    self.check_writes(ns)
                finally:
                    server.terminate()

    def episode(self, name, **properties):
        return self.post("/episode", {
            "name": "capture-" + name, "episode_body": "Reference a decision", "source": "test",
            "nodes": [{"name": name, "type": "Decision", "properties": properties},
                      {"name": "other", "type": "Other"}],
            "edges": [{"source": name, "target": "other", "relation": "links"}]})

    def knot(self, ns, body):
        return self.post("/knot", {"actor": "test", "turtle": f"@prefix a: <{ns}> . " + body})

    def decision(self, ns, name, **props):
        fields = "".join(f" ; a:{key} {json.dumps(value)}" for key, value in {**COMMON, **props}.items())
        return self.knot(ns, f'a:{name} a a:Decision ; '
                             f'<http://www.w3.org/2000/01/rdf-schema#label> "{name}"{fields} .')

    def values(self, ns, name, field):
        query = f"SELECT ?v WHERE {{ <{ns}{name}> <{ns}{field}> ?v }}"
        return [row["v"] for row in self.post("/query", {"query": query, "verbose": True})["rows"]]

    def load_shapes(self, ns):
        for name, shape in (
                ("other", f"@prefix a: <{ns}> . @prefix sh: <http://www.w3.org/ns/shacl#> . "
                          "a:OtherShape a sh:NodeShape ; sh:targetClass a:Other ."),
                ("core", (cy.ROOT / "shapes/core.shapes.ttl").read_text())):
            self.post("/shapes", {"action": "load", "name": name, "turtle": shape})

    def check_valid(self, ns):
        for i, props in enumerate(VALID):
            with self.subTest(valid=props):
                self.assertEqual("created", self.episode(f"ok{i}", **COMMON, **props)["outcome"])
                self.assertTrue(self.decision(ns, f"raw{i}", **props)["conforms"])
                for key, value in props.items():
                    self.assertEqual([value], self.values(ns, f"ok{i}", key))
                    self.assertEqual([value], self.values(ns, f"raw{i}", key))

    def check_invalid(self, ns, prompts):
        for i, props in enumerate(INVALID):
            with self.subTest(invalid=props):
                with self.assertRaises(HTTPError) as error:
                    self.episode(f"bad{i}", **COMMON, **props)
                with error.exception as response:
                    self.assertEqual(response.code, 400)
                    body = json.load(response)
                    self.assertIn("SHACL validation failed", body["error"])
                    if prompts:
                        self.check_prompt(body["violations"], full=not props)
                result = self.decision(ns, f"invalid{i}", **props)
                self.assertFalse(result["conforms"], result)
                if prompts or props not in MISMATCHED:
                    self.check_prompt(result["issues"], full=not props)
                else:
                    self.assertEqual(["http://www.w3.org/ns/shacl#OrConstraintComponent"],
                                     [issue["component"] for issue in result["issues"]])
                self.assertEqual([], self.values(ns, f"bad{i}", "chose"))
                self.assertEqual([], self.values(ns, f"invalid{i}", "chose"))

    def check_prompt(self, issues, full=False):
        self.assertIn("--door", str(issues))
        if full:
            for part in ("two-way", "rollback", "one-way", "operator", "--door-override"):
                self.assertIn(part, str(issues))


class DecisionDoors(DoorStore, unittest.TestCase):
    """The whole contract under server defaults: 14 refusals, prompt text, legacy reuse."""

    server_bin = QUIPU_MEMORY_SERVER

    def check_writes(self, ns):
        self.assertTrue(self.decision(ns, "legacy")["conforms"])
        self.load_shapes(ns)
        self.assertEqual("created", self.episode("legacy")["outcome"])
        self.assertTrue(self.knot(ns, 'a:legacy a:description "Added later" .')["conforms"])
        self.assertTrue(self.knot(ns, "a:legacy a:links a:another .")["conforms"])
        self.assertTrue(self.knot(ns, 'a:legacy a:door "two-way" .')["conforms"])

        self.assertEqual(["two-way"], self.values(ns, "legacy", "door"))
        self.assertIn(ns + "another", self.values(ns, "legacy", "links"))
        self.assertIn(ns + "other", self.values(ns, "legacy", "links"))
        self.check_valid(ns)
        self.check_invalid(ns, prompts=True)


DecisionDoors = _guard(
    DecisionDoors, QUIPU_MEMORY_SERVER, "QUIPU_MEMORY_SERVER_BIN", "quipu-server",
    where="Default episode refusal and legacy reuse need Quipu 0.16.1 or newer. They run in "
          "the `integration` job of .github/workflows/ci.yml, which exports {env_var}. "
          "To run them here, set {env_var} to such a {program}.")


@cy.requires_quipu_server
class DecisionDoorsCompatibility(DoorStore, unittest.TestCase):
    """What the oldest supported server guarantees when validate_on_write is set.

    The desktop extension, `cy init` and bootstrap all set it. Without it, Quipu
    0.14.1 validates /knot but writes an invalid episode. With it, the episode is
    refused, but the response counts violations without carrying the prompt. Its
    /knot refusals carry the prompt except where the door and reason mismatch:
    there it names the failed constraint and drops the shape's own message.
    """

    server_bin = cy.QUIPU_SERVER_BIN
    extra_config = "[quipu.shacl]\nvalidate_on_write = true\n"

    def check_writes(self, ns):
        self.assertTrue(self.decision(ns, "legacy")["conforms"])
        self.load_shapes(ns)
        self.assertTrue(self.knot(ns, "a:legacy a:links a:another .")["conforms"])
        self.assertTrue(self.knot(ns, 'a:legacy a:door "two-way" .')["conforms"])
        self.assertEqual(["two-way"], self.values(ns, "legacy", "door"))
        self.check_valid(ns)
        self.check_invalid(ns, prompts=False)
