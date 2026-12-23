"""Decision classification and the legacy reuse boundary on a disposable store."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from urllib.error import HTTPError

import test_cy_cli as cy


@cy.requires_quipu_server
class DecisionDoors(unittest.TestCase):
    post = classmethod(cy.LocalStoreTests.post.__func__)

    def test_original(self):
        self.run_store(cy.A)

    def test_quechua(self):
        self.run_store("https://w3id.org/intigraph/quechua/ns#")

    def run_store(self, ns):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp, ".bobbin")
            config.mkdir()
            (config / "config.toml").write_text(f'[quipu]\nbase_ns = "{ns}"\n')
            bind = f"127.0.0.1:{cy.free_port()}"
            type(self).base = "http://" + bind
            with subprocess.Popen([cy.QUIPU_SERVER_BIN, "--db", "store.db", "--bind", bind],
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

    def check_writes(self, ns):
        def episode(name, **properties):
            return self.post("/episode", {
                "name": "capture-" + name, "episode_body": "Reference a decision", "source": "test",
                "nodes": [{"name": name, "type": "Decision", "properties": properties},
                          {"name": "other", "type": "Other"}],
                "edges": [{"source": name, "target": "other", "relation": "links"}]})

        def knot(body):
            return self.post("/knot", {"actor": "test", "turtle": f"@prefix a: <{ns}> . " + body})

        def load(name, shape):
            self.post("/shapes", {"action": "load", "name": name, "turtle": shape})

        def refused(name, **props):
            with self.assertRaises(HTTPError) as error:
                episode(name, **props)
            with error.exception as response:
                self.assertEqual(response.code, 400)
                self.check_prompt(json.load(response)["violations"], full=props == common)

        prefixes = f"@prefix a: <{ns}> . @prefix sh: <http://www.w3.org/ns/shacl#> . "

        common = {"sourceKind": "observed", "chose": "Use paper"}

        def decision(name, **props):
            fields = "".join(f" ; a:{key} {json.dumps(value)}" for key, value in {**common, **props}.items())
            return knot(f'a:{name} a a:Decision ; <http://www.w3.org/2000/01/rdf-schema#label> "{name}"{fields} .')

        def values(name, field):
            query = f"SELECT ?v WHERE {{ <{ns}{name}> <{ns}{field}> ?v }}"
            return [row["v"] for row in self.post("/query", {"query": query, "verbose": True})["rows"]]

        self.assertTrue(decision("legacy")["conforms"])
        load("other", prefixes + "a:OtherShape a sh:NodeShape ; sh:targetClass a:Other .")
        load("core", (cy.ROOT / "shapes/core.shapes.ttl").read_text())
        self.assertEqual("created", episode("legacy")["outcome"])
        self.assertTrue(knot('a:legacy a:description "Added later" .')["conforms"])
        self.assertTrue(knot("a:legacy a:links a:another .")["conforms"])
        self.assertTrue(knot('a:legacy a:door "two-way" .')["conforms"])

        self.assertEqual(["two-way"], values("legacy", "door"))
        self.assertIn(ns + "another", values("legacy", "links"))
        self.assertIn(ns + "other", values("legacy", "links"))
        for i, props in enumerate(({"door": "one-way"}, {"door": "two-way"},
                                   {"door": "override", "doorOverride": "archive"})):
            with self.subTest(valid=props):
                self.assertEqual("created", episode(f"ok{i}", **common, **props)["outcome"])
                self.assertTrue(decision(f"raw{i}", **props)["conforms"])
                for key, value in props.items():
                    self.assertEqual([value], values(f"ok{i}", key))
                    self.assertEqual([value], values(f"raw{i}", key))
        for i, props in enumerate(({}, {"door": "unknown"}, {"door": "override"},
                                   {"doorOverride": "archive"},
                                   {"door": "override", "doorOverride": " "},
                                   {"door": "override", "doorOverride": ""},
                                   {"door": "one-way", "doorOverride": "why"})):
            with self.subTest(invalid=props):
                refused(f"bad{i}", **common, **props)
                result = decision(f"invalid{i}", **props)
                self.assertFalse(result["conforms"], result)
                self.check_prompt(result["issues"], full=not props)
                self.assertEqual([], values(f"bad{i}", "chose"))
                self.assertEqual([], values(f"invalid{i}", "chose"))

    def check_prompt(self, issues, full=False):
        self.assertIn("--door", str(issues))
        if full:
            for part in ("two-way", "rollback", "one-way", "operator", "--door-override"):
                self.assertIn(part, str(issues))
