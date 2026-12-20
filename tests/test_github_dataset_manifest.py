import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/github_dataset_manifest.py"
FIXTURES = ROOT / "tests/fixtures/github/dataset"


class DatasetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.paths = [self.home / f"{name}.json" for name in ("watch", "catalog", "pins")]
        self.watch, self.catalog, self.pins = [
            json.loads((FIXTURES / path.name).read_bytes()) for path in self.paths]
        self.sets = self.catalog["sets"]
        self.snapshots = self.pins["snapshots"]
        self.watches = self.watch["watches"]

    def invoke(self, *args, reject=False, raw=None):
        for path, data in zip(self.paths, (self.watch, self.catalog, self.pins)):
            path.write_text(json.dumps(data))
        if raw is not None:
            self.paths[0].write_bytes(raw)
        result = subprocess.run(
            [sys.executable, "-B", SCRIPT, *self.paths, *args], capture_output=True,
            env={"HOME": str(self.home), "CAMAYOC_PLANE_NS": "https://example.org/plane/"},
            timeout=10)
        self.assertEqual(result.returncode, 2 if reject else 0, result.stderr)
        if reject or args:
            self.assertEqual(result.stdout, b"")
        return result.stdout

    def test_cross_owner_and_order(self):
        original = self.invoke()
        manifest = json.loads(original)
        owners = manifest["owners"]
        self.assertEqual([(o["owner"]["store_id"], o["owner"]["log_epoch"], o["tx"])
                          for o in owners], [("store-shared", "epoch-shared", 19),
                                            ("store-other", "epoch-other", 20)])
        self.assertEqual([len(o["members"]) for o in owners], [2, 1])
        legacy = next(m for m in owners[0]["members"] if m["node_id"] == "+/=é")
        self.assertEqual(legacy["entity"], "github.b" + hashlib.sha256("+/=é".encode()).hexdigest()[:32])
        self.assertEqual(legacy["graph"], "https://example.org/operational/github/repo/Ky89w6k")
        self.assertNotIn(b"urn:quipu:graph:root", original)
        for items in (self.watches, self.sets[0]["graphs"], self.snapshots[0]["graphs"],
                      self.sets, self.snapshots):
            items.reverse()
        self.assertEqual(self.invoke(), original)

    def test_shared_owner_rename_and_validation(self):
        self.watches.pop()
        self.sets.pop()
        self.snapshots.pop()
        path = self.home / "manifest"
        path.write_bytes(self.invoke())
        self.invoke("--check", path)
        before = json.loads(path.read_bytes())["owners"]
        self.assertEqual(len(before), 1)
        row = self.watches[0]
        row["repository"]["full_name"] = "new/name"
        self.invoke(reject=True)
        self.watch["generation"] += 1
        for item in self.watches:
            item["authorization"].update(item["repository"], generation=5)
        after = json.loads(self.invoke())["owners"]
        renamed = next(m for m in before[0]["members"] if m["node_id"] == "R_1")
        renamed["full_name"] = "new/name"
        self.assertEqual(before, after)
        self.invoke("--check", path, reject=True)

    def test_bad_evidence(self):
        row = self.watches[0]
        pin = self.snapshots[0]
        owner = self.sets[1]["owner"]
        for obj, key, value in [
            (row["authorization"], "authorized", False), (row["authorization"], "generation", 3),
            (row["repository"], "node_id", ""), (row["repository"], "node_id", "R_9"),
            (self.watch, "complete", 1), (self.watch, "watches", self.watches + [row]),
            (self.catalog, "revision", 6), (self.catalog, "sets", self.sets[:1]),
            (self.catalog["budget"], "max_connections", 7),
            (self.pins, "catalog_revision", 6), (self.pins, "snapshots", [pin]),
            (self.pins, "snapshots", self.snapshots + [pin]),
            (pin, "available", False), (pin, "tx", True), (pin, "tx", -1),
            (pin, "graphs", pin["graphs"][:1]), (pin["owner"], "generation", 1),
            (pin["owner"], "log_epoch", "old"), (pin["owner"], "store_id", "other"),
            (owner, "store_id", "store-shared"), (owner, "file_id", "shared"),
            (self.sets[0], "graphs", pin["graphs"] + ["urn:foreign"]),
            (self.sets[0], "graphs", pin["graphs"] + self.sets[1]["graphs"]),
        ]:
            with self.subTest(key=key, value=value):
                old, obj[key] = obj[key], value
                try:
                    self.invoke(reject=True)
                finally:
                    obj[key] = old

    def test_malformed(self):
        for raw in (b'{', b'\xff', b'{"complete":false,"complete":true}',
                    b' ' * 65536 + json.dumps(self.watch).encode()):
            self.invoke(raw=raw, reject=True)
        del self.watches[0]["authorization"]
        self.invoke(reject=True)
