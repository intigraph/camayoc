#!/usr/bin/env python3
"""Packaging/readback refusal controls; synthetic data is not native acceptance.

# arming: ci; release asset publication contract invokes this script.
"""

import contextlib
import sys
import hashlib
import inspect
import io
import itertools
import tarfile
import importlib.util
import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
# Suffixes of the three release assets, and every nonempty incomplete subset.
ASSETS = ("", ".sha256", ".provenance.json")
PARTIAL_SETS = [subset for size in (1, 2) for subset in itertools.combinations(ASSETS, size)]
assert len(PARTIAL_SETS) == 6
STATUS = "camayoc-v1.2.3-repository-share-status.json"


def status(state, failure_class=None):
    return json.dumps({
        "schema": "repository-share-status/v1", "repository": "intigraph/camayoc", "release_tag": "v1.2.3",
        "state": state, "queued_ahead": 2 if state == "queued" else None, "failure_class": failure_class,
        "updated_at": "2026-12-25T00:00:00Z"}).encode()


FAILED = status("failed", "content-rejected")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


publisher = load("publisher_test", ROOT / "publish_repository_share.py")
verifier = load("verifier_test", ROOT / "verify-repository-share.py")


class ReleaseInventory(unittest.TestCase):
    def test_tagged_inventory_wins_over_different_verifier_checkout(self):
        import shutil
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp)
            shutil.copytree(ROOT.parent / "packs/jobs", source / "packs/jobs")
            def git(*args):
                return subprocess.run(["git", "-C", str(source), *args],
                                      check=True, capture_output=True, text=True).stdout.strip()
            git("init")
            git("add", "packs/jobs")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.org",
                "commit", "-m", "fixture")
            revision = git("rev-parse", "HEAD")
            expected = publisher.jobs_inventory(source)
            manifest = source / "packs/jobs/manifest.json"
            data = json.loads(manifest.read_text())
            data["version"] = "different-checkout"
            manifest.write_text(json.dumps(data))
            checkout_inventory = publisher.jobs_inventory(source)
            self.assertNotEqual(expected, checkout_inventory)
            with patch.object(verifier, "__file__", str(source / "scripts/verify-repository-share.py")):
                self.assertEqual(verifier.release_jobs_inventory(revision), expected)
                self.assertNotEqual(verifier.release_jobs_inventory(revision), checkout_inventory)
                self.root = source
                self.stage = source / "stage"
                self.stage.mkdir()
                recipe = {"model": "model.onnx", "model_sha256": "a" * 64,
                          "tokenizer_sha256": "b" * 64, "dimension": 384}
                (self.stage / "manifest.json").write_text(json.dumps({"embedding": recipe}))
                for name in ("export.nt", "manifest.ttl", "shapes.ttl", "queries.ttl"):
                    (self.stage / name).write_text("# synthetic fixture only\n")
                self.archive = source / "camayoc-v1.2.3-repository.pendant.tar.gz"
                self.revision = revision
                Publication.prepare(self)
                with patch.dict(os.environ, {"GITHUB_REPOSITORY": "intigraph/camayoc"}):
                    verifier.verify(source, "v1.2.3", revision)
                    self.proof["jobs_pack"] = checkout_inventory
                    self.proof_path.write_text(json.dumps(self.proof))
                    with self.assertRaisesRegex(ValueError, "jobs source inventory"):
                        verifier.verify(source, "v1.2.3", revision)
                with self.assertRaises(subprocess.CalledProcessError):
                    verifier.release_jobs_inventory("0" * 40)


class Publication(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {"GITHUB_REPOSITORY": "intigraph/camayoc"})
        environment.start()
        self.addCleanup(environment.stop)
        identity_patch = patch.object(
            verifier.subprocess, "run",
            return_value=SimpleNamespace(stdout=json.dumps({"id": 1324782492, "full_name": "intigraph/camayoc"})),
        )
        inventory_patch = patch.object(verifier, "release_jobs_inventory",
                                       return_value=publisher.jobs_inventory(ROOT.parent))
        inventory_patch.start()
        self.addCleanup(inventory_patch.stop)
        self.identity_api = identity_patch.start()
        self.addCleanup(identity_patch.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.stack_map_path = self.root / "stack-owner-map.json"
        self.stack_map_path.write_text(json.dumps({
            "legacy_owner": "scbrown", "target_owner": "intigraph",
            "repositories": {"camayoc": "intigraph"},
        }))
        map_environment = patch.dict(os.environ, {"REPOSITORY_SHARE_STACK_MAP": str(self.stack_map_path)})
        map_environment.start()
        self.addCleanup(map_environment.stop)
        self.stage = self.root / "stage"
        self.stage.mkdir()
        recipe = {"model": "model.onnx", "model_sha256": "a" * 64, "tokenizer_sha256": "b" * 64, "dimension": 384}
        (self.stage / "manifest.json").write_text(json.dumps({"embedding": recipe}))
        for name in ("export.nt", "manifest.ttl", "shapes.ttl", "queries.ttl"):
            (self.stage / name).write_text("# synthetic fixture only\n")
        self.archive = self.root / "camayoc-v1.2.3-repository.pendant.tar.gz"
        self.revision = "1" * 40

    def prepare(self):
        publisher.package(self.stage, self.archive)
        sha = publisher.digest(self.archive)
        self.archive.with_name(self.archive.name + ".sha256").write_text(sha + "  " + self.archive.name + "\n")
        self.proof = {
            "schema": "quipu.repository-share-producer/v1",
            "source_repository": "intigraph/camayoc",
            "source_revision": self.revision,
            "release_tag": "v1.2.3",
            "archive_sha256": sha,
            "destination": "outward",
            "jobs_pack": publisher.jobs_inventory(ROOT.parent),
            "member_sha256": {p.name: publisher.digest(p) for p in self.stage.iterdir()},
            "quipu_sha256": "2" * 64,
            "quipu_server_sha256": "5" * 64,
            "bobbin_sha256": "3" * 64,
            "engine_source_revision": "4" * 40,
        }
        self.proof_path = self.archive.with_name(self.archive.name + ".provenance.json")
        self.proof_path.write_text(json.dumps(self.proof))

    def test_deterministic_archive_and_exact_readback(self):
        self.prepare()
        other = self.root / "second.tar.gz"
        publisher.package(self.stage, other)
        self.assertEqual(self.archive.read_bytes(), other.read_bytes())
        self.assertEqual(verifier.verify(self.root, "v1.2.3", self.revision)["source_revision"], self.revision)

    def test_jobs_source_flows_through_native_members_and_tampering_refuses(self):
        from rdflib import Dataset, Graph, Literal, Namespace, RDF, URIRef
        builder = load("jobs_builder", ROOT / "build-repository-share.py")
        data = Dataset(default_union=True)
        shapes = Graph()
        definitions = []

        def engine(args):
            operation = args[1]
            if operation == "validate":
                self.assertIn(Path(args[3]).name, {"recruitment-shapes.ttl", "profile-shapes.ttl"})
            elif operation == "shapes":
                shapes.parse(args[4])
            elif operation == "knot":
                data.graph(URIRef(args[4])).parse(args[2])
            else:
                self.fail("unexpected engine operation")

        with patch.object(builder, "register_queries", side_effect=lambda b, d, q: definitions.extend(q)):
            builder.load_jobs(ROOT.parent, "fixture-engine", "fixture-db", engine)
        # The receiver admits only classes a carried shape names; the profile
        # and verdict nodes are sh:NodeShape, which the vendored shapes never name.
        self.assertIn(URIRef("http://www.w3.org/ns/shacl#NodeShape"),
                      set(shapes.objects(None, URIRef("http://www.w3.org/ns/shacl#targetClass"))))
        provisional = next(d for d in definitions if d["name"] == "camayoc_jobs_run_conclusion")
        self.assertIn("provisional", provisional["description"])
        query = (ROOT.parent / "queries/repository-share-camayoc.rq").read_text()
        exported = data.query(query).graph
        source = Graph().parse(ROOT.parent / "packs/jobs/jobs.ttl")
        from rdflib.compare import isomorphic
        self.assertTrue(isomorphic(exported, source), "profiles and RDF lists must survive")
        (self.stage / "export.nt").write_text(exported.serialize(format="nt"))
        (self.stage / "shapes.ttl").write_text(shapes.serialize(format="turtle"))
        q = Namespace("https://quipu.dev/ontology/")
        carried = Graph()
        for definition in definitions:
            node = URIRef("urn:fixture:" + definition["name"])
            carried.add((node, RDF.type, q.StoredQuery))
            carried.add((node, q.queryName, Literal(definition["name"])))
            carried.add((node, q.sparqlTemplate, Literal(definition["template"])))
        (self.stage / "queries.ttl").write_text(carried.serialize(format="turtle"))
        self.prepare()
        verifier.verify(self.root, "v1.2.3", self.revision)
        with tarfile.open(self.archive) as archive:
            receiver = Graph().parse(data=archive.extractfile("export.nt").read(), format="nt")
            registry = Graph().parse(data=archive.extractfile("queries.ttl").read(), format="turtle")
        template = registry.value(next(registry.subjects(q.queryName, Literal("camayoc_jobs_by_kind"))),
                                  q.sparqlTemplate)
        self.assertEqual({str(row.kind) for row in receiver.query(str(template))},
                         {"task", "review", "merge", "triage"})
        # Re-seal the outer archive digest: the retained producer member hashes
        # must still catch a changed jobs payload, shapes, or stored query.
        for name in ("export.nt", "shapes.ttl", "queries.ttl"):
            original = (self.stage / name).read_bytes()
            (self.stage / name).write_bytes(original + b"\n# tampered jobs member\n")
            self.archive.unlink()
            publisher.package(self.stage, self.archive)
            sha = publisher.digest(self.archive)
            self.archive.with_name(self.archive.name + ".sha256").write_text(sha + "  " + self.archive.name + "\n")
            self.proof_path.write_text(json.dumps({**self.proof, "archive_sha256": sha}))
            with self.subTest(member=name), self.assertRaisesRegex(ValueError, "member digest"):
                verifier.verify(self.root, "v1.2.3", self.revision)
            (self.stage / name).write_bytes(original)

    def test_jobs_manifest_pin_is_required(self):
        self.prepare()
        self.proof["jobs_pack"]["version"] = "wrong"
        self.proof_path.write_text(json.dumps(self.proof))
        with self.assertRaisesRegex(ValueError, "jobs source inventory"):
            verifier.verify(self.root, "v1.2.3", self.revision)

    def test_required_members_and_recipe(self):
        (self.stage / "queries.ttl").unlink()
        with self.assertRaisesRegex(ValueError, "required nonempty"):
            publisher.check_share(self.stage)
        (self.stage / "queries.ttl").write_text("# query")
        (self.stage / "manifest.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "provider-byte"):
            publisher.check_share(self.stage)

    def test_text_line_span_and_private_members_refuse(self):
        for predicate in ("content", "startLine", "endLine"):
            (self.stage / "export.nt").write_text(
                "<https://example.org/s> <http://aegis.gastown.local/ontology/" + predicate + '> "body" .\n'
            )
            with self.subTest(predicate=predicate), self.assertRaisesRegex(ValueError, "duplicates source"):
                publisher.check_share(self.stage)
        (self.stage / "export.nt").write_text("# empty synthetic")
        (self.stage / "policy-token").write_text("not a real token")
        with self.assertRaisesRegex(ValueError, "unexpected"):
            publisher.check_share(self.stage)

    def test_foreign_repository_and_wrong_source_refuse(self):
        self.prepare()
        for field, value in [
            ("source_repository", "scbrown/quipu"),
            ("source_revision", "f" * 40),
            ("release_tag", "v9.9.9"),
            ("archive_sha256", "f" * 64),
        ]:
            self.proof_path.write_text(json.dumps({**self.proof, field: value}))
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "provenance mismatch"):
                verifier.verify(self.root, "v1.2.3", self.revision)

    def test_checksum_refuses(self):
        self.prepare()
        self.archive.with_name(self.archive.name + ".sha256").write_text("wrong")
        with self.assertRaisesRegex(ValueError, "checksum"):
            verifier.verify(self.root, "v1.2.3", self.revision)

    def test_hold_absence_presence_symlink_and_unknown(self):
        path = self.root / "operator-hold"
        with patch.dict(os.environ, {"QUIPU_SHARE_HOLD_FILE": str(path)}):
            self.assertFalse(publisher.held())
            path.write_text("hold")
            self.assertTrue(publisher.held())
            path.unlink()
            path.symlink_to(self.root / "missing")
            self.assertTrue(publisher.held())
            with patch.object(Path, "lstat", side_effect=PermissionError("fixture")):
                with self.assertRaisesRegex(ValueError, "hold state unreadable"):
                    publisher.held()

    def test_repository_context_and_origin_validation(self):
        for identity in ("intigraph/camayoc", "another-owner/renamed-repo"):
            with self.subTest(identity=identity), patch.dict(os.environ, {"GITHUB_REPOSITORY": identity}):
                self.assertEqual(publisher.repository_identity(), identity)
        for identity in ("", "../camayoc", "owner/repo/extra", "https://github.com/owner/repo", "owner/repo\n"):
            with self.subTest(identity=identity), patch.dict(os.environ, {"GITHUB_REPOSITORY": identity}):
                with self.assertRaisesRegex(ValueError, "invalid GITHUB_REPOSITORY"):
                    publisher.repository_identity()
        with patch.dict(os.environ):
            os.environ.pop("GITHUB_REPOSITORY", None)
            for remote in ("https://github.com/intigraph/camayoc.git", "git@github.com:intigraph/camayoc.git"):
                with patch("subprocess.check_output", return_value=remote):
                    self.assertEqual(publisher.repository_identity(), "intigraph/camayoc")
            with patch("subprocess.check_output", return_value="https://example.org/intigraph/camayoc.git"):
                with self.assertRaisesRegex(ValueError, "origin must identify"):
                    publisher.repository_identity()

    def test_exact_repository_retains_literal_offline_contract(self):
        self.prepare()
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "another-owner/renamed-repo"}):
            with self.assertRaisesRegex(ValueError, "provenance mismatch"):
                verifier.verify(self.root, "v1.2.3", self.revision)
            self.proof_path.write_text(json.dumps({**self.proof, "source_repository": "another-owner/renamed-repo"}))
            self.assertEqual(verifier.verify(self.root, "v1.2.3", self.revision)["source_repository"],
                             "another-owner/renamed-repo")
        self.identity_api.assert_not_called()

    def test_undeclared_alias_same_id_is_refused(self):
        self.prepare()
        self.proof_path.write_text(json.dumps({**self.proof, "source_repository": "scbrown/camayoc"}))
        with patch.dict(os.environ, {"REPOSITORY_SHARE_STACK_MAP": str(self.root / "absent-map.json")}):
            with self.assertRaisesRegex(ValueError, "map|declared"):
                verifier.verify(self.root, "v1.2.3", self.revision)
        self.identity_api.assert_not_called()

    def test_declared_alias_receipt_requires_same_numeric_repository(self):
        self.prepare()
        self.proof_path.write_text(json.dumps({**self.proof, "source_repository": "scbrown/camayoc"}))
        self.assertEqual(verifier.verify(self.root, "v1.2.3", self.revision)["source_repository"],
                         "intigraph/camayoc")
        self.assertEqual({call.args[0][2] for call in self.identity_api.call_args_list},
                         {"repos/scbrown/camayoc", "repos/intigraph/camayoc"})

    def test_wrong_id_or_canonical_name_refuses_alias(self):
        self.prepare()
        self.proof_path.write_text(json.dumps({**self.proof, "source_repository": "scbrown/camayoc"}))
        for identity in (
            {"id": 1324782493, "full_name": "intigraph/camayoc"},
            {"id": "1324782492", "full_name": "intigraph/camayoc"},
            {"id": True, "full_name": "intigraph/camayoc"},
            {"id": 1324782492, "full_name": "other/camayoc"},
            {"id": 1324782492, "full_name": []}, {}, [],
        ):
            with self.subTest(identity=identity):
                self.identity_api.return_value.stdout = json.dumps(identity)
                with self.assertRaisesRegex(ValueError, "provenance mismatch"):
                    verifier.verify(self.root, "v1.2.3", self.revision)

    def test_both_alias_lookups_must_succeed(self):
        self.prepare()
        self.proof_path.write_text(json.dumps({**self.proof, "source_repository": "scbrown/camayoc"}))
        good = SimpleNamespace(stdout=json.dumps({"id": 1324782492, "full_name": "intigraph/camayoc"}))
        for bad in (subprocess.TimeoutExpired("gh", 20),
                    subprocess.CalledProcessError(1, "gh"), OSError("fixture unavailable")):
            with self.subTest(error=type(bad).__name__):
                self.identity_api.side_effect = [good, bad]
                with self.assertRaisesRegex(ValueError, "lookup unavailable"):
                    verifier.verify(self.root, "v1.2.3", self.revision)
        self.identity_api.side_effect = None

    def test_malformed_identity_response_refuses(self):
        self.prepare()
        self.proof_path.write_text(json.dumps({**self.proof, "source_repository": "scbrown/camayoc"}))
        for response in ("", "not json", "x" * 65537):
            with self.subTest(response_length=len(response)):
                self.identity_api.return_value.stdout = response
                with self.assertRaisesRegex(ValueError, "lookup unavailable"):
                    verifier.verify(self.root, "v1.2.3", self.revision)

    def test_undeclared_delivered_alias_refuses_before_api(self):
        self.prepare()
        for name in ("another-owner/camayoc", "intigraph/quipu", "scbrown/camayoc-extra", None, []):
            with self.subTest(name=name):
                self.proof_path.write_text(json.dumps({**self.proof, "source_repository": name}))
                self.identity_api.reset_mock()
                with self.assertRaisesRegex(ValueError, "provenance mismatch"):
                    verifier.verify(self.root, "v1.2.3", self.revision)
                self.identity_api.assert_not_called()

    def test_map_must_explicitly_declare_both_aliases(self):
        self.prepare()
        self.proof_path.write_text(json.dumps({**self.proof, "source_repository": "scbrown/camayoc"}))
        for data in ({}, {"legacy_owner": "scbrown", "target_owner": "intigraph", "repositories": {}},
                     {"legacy_owner": "scbrown", "target_owner": "other", "repositories": {"camayoc": "other"}},
                     {"legacy_owner": "scbrown", "target_owner": "intigraph", "repositories": {"camayoc": []}}):
            with self.subTest(data=data):
                self.stack_map_path.write_text(json.dumps(data))
                self.identity_api.reset_mock()
                with self.assertRaisesRegex(ValueError, "map|declared"):
                    verifier.verify(self.root, "v1.2.3", self.revision)
                self.identity_api.assert_not_called()

    def test_alias_id_mismatch_refuses(self):
        self.prepare()
        self.proof_path.write_text(json.dumps({**self.proof, "source_repository": "scbrown/camayoc"}))
        self.identity_api.side_effect = [SimpleNamespace(stdout=json.dumps({"id": 1324782492, "full_name": "intigraph/camayoc"})),
                                         SimpleNamespace(stdout=json.dumps({"id": 99, "full_name": "intigraph/camayoc"}))]
        with self.assertRaisesRegex(ValueError, "provenance mismatch"):
            verifier.verify(self.root, "v1.2.3", self.revision)

    def test_wait_is_bounded(self):
        calls, pauses = [], []

        class Result:
            returncode = 1

        def run(args, **kwargs):
            calls.append(args)
            return Result()

        with self.assertRaisesRegex(ValueError, "bounded"):
            verifier.wait("v1.2.3", self.revision, attempts=2, pause=pauses.append, run=run)
        self.assertTrue(all(args[args.index("--repo") + 1] == "intigraph/camayoc" for args in calls))
        # Each attempt reads the three files first, then the producer status.
        patterns = [[args[i + 1] for i, arg in enumerate(args) if arg == "--pattern"] for args in calls]
        self.assertEqual(patterns, [[self.archive.name + suffix for suffix in ASSETS],
                                    ["camayoc-v1.2.3-repository-share-status.json"]] * 2)
        self.assertEqual(pauses, [30])

    def replay(self, script, attempts=None, statuses=()):
        """Drive wait() with one scripted read per attempt; no process or network.

        A step is the set of suffixes the read delivers, a nonzero exit code, or
        an exception to raise. Each status read takes the next of `statuses`,
        and finds no file after the last. Time passes only in pauses. Returns
        the result or error, reads of the three files, and pauses.
        """
        statuses = iter(statuses)
        sources = {suffix: self.archive.with_name(self.archive.name + suffix) for suffix in ASSETS}
        folders, pauses = [], []

        def run(args, **kwargs):
            folder = Path(args[args.index("--dir") + 1])
            if args[-1] == STATUS:
                document = next(statuses, None)
                if document is None:
                    return SimpleNamespace(returncode=1)
                (folder / STATUS).write_bytes(document)
                return SimpleNamespace(returncode=0)
            self.assertEqual(list(folder.iterdir()), [], "each read must start from an empty folder")
            self.assertEqual([args[i + 1] for i, arg in enumerate(args) if arg == "--pattern"],
                             [source.name for source in sources.values()])
            step = script[len(folders)]
            folders.append(folder)
            if isinstance(step, Exception):
                raise step
            if isinstance(step, int):
                return SimpleNamespace(returncode=step)
            for suffix in step:
                (folder / sources[suffix].name).write_bytes(sources[suffix].read_bytes())
            return SimpleNamespace(returncode=0)

        try:
            with contextlib.redirect_stderr(io.StringIO()):
                outcome = verifier.wait("v1.2.3", self.revision, attempts=attempts or len(script),
                                        pause=pauses.append, run=run, clock=lambda: sum(pauses))
        except ValueError as error:
            outcome = error
        return outcome, len(folders), pauses

    def test_each_partial_set_then_complete_verifies(self):
        self.prepare()
        for partial in PARTIAL_SETS:
            with self.subTest(partial=partial):
                outcome, reads, pauses = self.replay([partial, ASSETS], attempts=5)
                self.assertNotIsInstance(outcome, Exception, outcome)
                self.assertEqual(outcome["source_revision"], self.revision)
                self.assertEqual((reads, pauses), (2, [30]))

    def test_each_partial_set_that_never_completes_refuses_within_bound(self):
        self.prepare()
        for partial in PARTIAL_SETS:
            with self.subTest(partial=partial):
                outcome, reads, pauses = self.replay([partial] * 3)
                self.assertIsInstance(outcome, ValueError)
                self.assertIn("unverified after bounded", str(outcome))
                absent = [self.archive.name + suffix for suffix in ASSETS if suffix not in partial]
                self.assertTrue(str(outcome).endswith("absent: " + ", ".join(absent)), outcome)
                self.assertEqual((reads, pauses), (3, [30, 30]))

    def test_mixed_attempts_reach_a_complete_set(self):
        self.prepare()
        mixed = [1, *PARTIAL_SETS, subprocess.TimeoutExpired("gh", 45), ("",), 1]
        outcome, reads, pauses = self.replay([*mixed, ASSETS], attempts=80)
        self.assertNotIsInstance(outcome, Exception, outcome)
        self.assertEqual(outcome["source_revision"], self.revision)
        self.assertEqual((reads, pauses), (len(mixed) + 1, [30] * len(mixed)))

    def test_mixed_attempts_never_combine_partial_reads(self):
        # The union of these reads is complete, but no single read is.
        self.prepare()
        outcome, reads, _ = self.replay([("",), (".sha256",), 1, (".provenance.json",),
                                         subprocess.TimeoutExpired("gh", 45), ("", ".sha256")])
        self.assertIsInstance(outcome, ValueError)
        self.assertIn("unverified after bounded", str(outcome))
        self.assertEqual(reads, 6)

    def test_default_deadline_is_unchanged_for_partial_sets(self):
        self.prepare()
        outcome, reads, pauses = self.replay([("",)] * 81, attempts=80)
        self.assertIsInstance(outcome, ValueError)
        self.assertEqual((reads, pauses), (80, [30] * 79))
        self.assertEqual(inspect.signature(verifier.wait).parameters["attempts"].default, 80)

    def test_complete_but_invalid_set_refuses_without_retry(self):
        self.prepare()
        good = self.proof_path.read_text()
        for field, value, message in (
            ("archive_sha256", "f" * 64, "provenance mismatch"),
            ("source_revision", "f" * 40, "provenance mismatch"),
            ("member_sha256", {}, "member digest"),
        ):
            self.proof_path.write_text(json.dumps({**self.proof, field: value}))
            with self.subTest(field=field):
                outcome, reads, pauses = self.replay([ASSETS, ASSETS])
                self.assertIsInstance(outcome, ValueError)
                self.assertIn(message, str(outcome))
                self.assertEqual((reads, pauses), (1, []))
        self.proof_path.write_text(good)
        self.archive.with_name(self.archive.name + ".sha256").write_text("wrong")
        # Integrity is judged on the first complete read, also after a partial one.
        outcome, reads, _ = self.replay([(".sha256",), ASSETS, ASSETS])
        self.assertIsInstance(outcome, ValueError)
        self.assertIn("checksum mismatch", str(outcome))
        self.assertEqual(reads, 2)

    def test_complete_set_verifies_before_any_status_is_read(self):
        self.prepare()
        for document in (FAILED, b"broken", None):
            with self.subTest(document=document):
                unread = iter([document])
                outcome, reads, pauses = self.replay([ASSETS], statuses=unread)
                self.assertNotIsInstance(outcome, Exception, outcome)
                self.assertEqual((reads, pauses), (1, []))
                self.assertEqual(list(unread), [document])

    def test_set_that_completes_beside_a_failed_status_wins(self):
        self.prepare()
        for first in (1, subprocess.TimeoutExpired("gh", 45), *PARTIAL_SETS):
            with self.subTest(first=first):
                outcome, reads, pauses = self.replay([first, ASSETS], statuses=[FAILED])
                self.assertNotIsInstance(outcome, Exception, outcome)
                self.assertEqual((reads, pauses), (2, []))
        # The integrity refusal of that set is the reason, not the status.
        self.archive.with_name(self.archive.name + ".sha256").write_text("wrong")
        outcome, reads, pauses = self.replay([1, ASSETS], statuses=[FAILED])
        self.assertIsInstance(outcome, ValueError)
        self.assertIn("checksum mismatch", str(outcome))
        self.assertNotIn("content-rejected", str(outcome))

    def test_failed_status_ends_an_incomplete_wait_without_a_pause(self):
        self.prepare()
        for partial in (1, *PARTIAL_SETS):
            with self.subTest(partial=partial):
                outcome, reads, pauses = self.replay([partial] * 3, statuses=[FAILED])
                self.assertIsInstance(outcome, ValueError)
                self.assertIn("producer failed: content-rejected: ", str(outcome))
                self.assertEqual((reads, pauses), (2, []))

    def test_other_states_wait_for_a_verified_set(self):
        self.prepare()
        waiting = [status("queued"), status("building"), b"broken", None, status("published")]
        outcome, reads, pauses = self.replay([1, 1, 1, 1, ("",), ASSETS], statuses=waiting)
        self.assertNotIsInstance(outcome, Exception, outcome)
        self.assertEqual((reads, pauses), (6, [30] * 5))

    def test_published_status_never_replaces_the_files(self):
        self.prepare()
        for partial in PARTIAL_SETS:
            with self.subTest(partial=partial):
                outcome, _, _ = self.replay([partial] * 2, statuses=[status("published")] * 2)
                self.assertIsInstance(outcome, ValueError)
                self.assertIn("last known producer state: published; absent: ", str(outcome))
        self.proof_path.write_text(json.dumps({**self.proof, "member_sha256": {}}))
        outcome, reads, _ = self.replay([1, ASSETS, ASSETS], statuses=[status("published")] * 3)
        self.assertIsInstance(outcome, ValueError)
        self.assertIn("member digest", str(outcome))
        self.assertEqual(reads, 2)


def load_tests(loader, tests, pattern):
    provider_tests = load("repository_embedding_controls", ROOT / "test-repository-share-embedding.py")
    tests.addTests(loader.loadTestsFromModule(provider_tests))
    return tests


class CommandStderr(unittest.TestCase):
    """A failed tool's own stderr must reach this process's stderr."""

    def run_command(self, code):
        import contextlib
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                return publisher.command([sys.executable, "-c", code]), err.getvalue(), None
            except subprocess.CalledProcessError as error:
                return None, err.getvalue(), error

    def test_failed_command_surfaces_its_stderr_and_still_raises(self):
        out, err, error = self.run_command(
            "import sys; sys.stderr.write('HTTP 422: asset name already exists'); sys.exit(3)")
        self.assertIsNotNone(error)
        self.assertEqual(error.returncode, 3)
        self.assertIn("HTTP 422: asset name already exists", err)
        self.assertIn("exited 3", err)

    def test_failed_command_stderr_is_bounded(self):
        _, err, error = self.run_command("import sys; sys.stderr.write('x' * 20000 + 'TAIL'); sys.exit(1)")
        self.assertIsNotNone(error)
        self.assertIn("TAIL", err)
        self.assertLess(len(err), 8500)

    def test_success_returns_stdout_and_stays_quiet(self):
        out, err, error = self.run_command("print('ok')")
        self.assertIsNone(error)
        self.assertEqual(out, "ok\n")
        self.assertEqual(err, "")


if __name__ == "__main__":
    unittest.main()
