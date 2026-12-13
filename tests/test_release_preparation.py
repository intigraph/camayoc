"""Offline release evidence. No tag creation, hosted calls or publication."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from scripts import release_preparation as proof


TAG = "v1.2.10"
PARENT, HEAD, MERGE, TREE = (c * 40 for c in "abcd")
REPO = "example/camayoc"
ROOT = Path(__file__).resolve().parents[1]


class ReleasePreparation(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, GITHUB_REPOSITORY=REPO, GITHUB_SHA=MERGE,
                                     GITHUB_REF="refs/tags/" + TAG))
        self.pr = dict(number=42, state="closed", merged=True, merge_commit_sha=MERGE,
                       base=dict(ref="main", sha=PARENT, repo=dict(full_name=REPO)),
                       head=dict(sha=HEAD))
        self.pulls = [dict(number=42)]
        self.responses = {
            f"commits/{MERGE}/pulls?per_page=2": self.pulls,
            "pulls/42": self.pr,
            "git/commits/" + HEAD: dict(sha=HEAD, tree=dict(sha=TREE)),
            "git/ref/tags/" + TAG: dict(ref="refs/tags/" + TAG,
                                        object=dict(type="commit", sha=MERGE)),
        }
        self.commands = {
            ("rev-parse", "refs/tags/" + TAG + "^{commit}"): MERGE,
            ("merge-base", "--is-ancestor", MERGE, "refs/remotes/origin/main"): "",
            ("show", "-s", "--format=%P", MERGE): PARENT,
            ("rev-parse", MERGE + "^{tree}"): TREE,
        }
        for rev, version in [(PARENT, "1.2.9"), (MERGE, TAG[1:])]:
            plugin = dict(name="camayoc", version=version, description="fixed")
            for path, data in zip(proof.MANIFESTS, [plugin, dict(plugins=[plugin])]):
                self.commands["ls-tree", rev, "--", path] = f"100644 blob {TREE}\t{path}"
                self.commands["show", rev + ":" + path] = json.dumps(data)
        self.enterContext(patch.object(proof, "git", side_effect=lambda *args: self.commands[args]))
        self.enterContext(patch.object(proof, "api", side_effect=self.responses.__getitem__))

    def refused(self):
        for trigger in ("push", "workflow_dispatch"):
            with self.subTest(trigger=trigger), self.assertRaises(ValueError):
                proof.verify(TAG, trigger)

    def test_both_triggers_bind_peeled_commit(self):
        self.assertEqual(proof.verify(TAG, "push"), MERGE)
        with patch.dict(os.environ, GITHUB_SHA=HEAD, GITHUB_REF="refs/heads/main"):
            self.assertEqual(proof.verify(TAG, "workflow_dispatch"), MERGE)
            with self.assertRaises(ValueError):
                proof.verify(TAG, "push")

    def test_missing_ambiguous_unreadable(self):
        self.pulls.clear()
        self.refused()
        self.pulls.extend([dict(number=42), dict(number=43)])
        self.refused()
        with patch.object(proof, "api", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                proof.verify(TAG, "workflow_dispatch")

    def test_exact_merged_main_pr(self):
        for obj, key, bad in [
            (self.pr, "state", "open"), (self.pr, "merged", False),
            (self.pr, "merge_commit_sha", HEAD), (self.pr["base"], "ref", "other"),
            (self.pr["base"], "sha", HEAD), (self.pr["base"]["repo"], "full_name", "other/repo"),
            (self.responses["git/commits/" + HEAD]["tree"], "sha", PARENT),
            (self.commands, ("show", "-s", "--format=%P", MERGE), PARENT + " " + HEAD),
        ]:
            with self.subTest(key=key), patch.dict(obj, {key: bad}):
                self.refused()

    def test_forge_tag_must_be_lightweight_ref_to_revision(self):
        # The producer never creates annotated tags, so one was cut by hand.
        ref = self.responses["git/ref/tags/" + TAG]
        for obj, key, bad in [
            (ref["object"], "type", "tag"), (ref["object"], "sha", HEAD),
            (ref, "ref", "refs/tags/v1.2.11"),
        ]:
            with self.subTest(key=key, bad=bad), patch.dict(obj, {key: bad}):
                self.refused()
        del self.responses["git/ref/tags/" + TAG]
        self.refused_with(KeyError)

    def refused_with(self, error):
        for trigger in ("push", "workflow_dispatch"):
            with self.subTest(trigger=trigger), self.assertRaises(error):
                proof.verify(TAG, trigger)

    def test_missing_tag_or_unreachable_main(self):
        for command in ("rev-parse", "merge-base"):
            def fail(*args):
                if args[0] == command:
                    raise subprocess.CalledProcessError(1, args)
                return self.commands[args]
            with patch.object(proof, "git", side_effect=fail), self.assertRaises(subprocess.CalledProcessError):
                proof.verify(TAG, "workflow_dispatch")

    def test_manifest_contract(self):
        for path in proof.MANIFESTS:
            key = ("show", MERGE + ":" + path)
            good = self.commands[key]
            for bad in [good.replace("fixed", "changed"), good.replace("1.2.10", "1.2.11"),
                        good.replace('"version":', '"version":"0","version":'), "{",
                        good.replace("camayoc", "other")]:
                with self.subTest(path=path, bad=bad), patch.dict(self.commands, {key: bad}):
                    self.refused()
            mode = ("ls-tree", MERGE, "--", path)
            with patch.dict(self.commands, {mode: self.commands[mode].replace("100644", "120000")}):
                self.refused()
            old = ("show", PARENT + ":" + path)
            for version in ("1.2.8", "1.2.10", "1.2.11", "1.2.09"):
                with patch.dict(self.commands, {old: self.commands[old].replace("1.2.9", version)}):
                    self.refused()

    def test_publication_depends_on_proof_and_rechecks_revision(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
        for job in ("verify", "desktop"):
            self.assertEqual(jobs[job]["needs"], "preparation")
        proof_step = jobs["preparation"]["steps"][-1]
        self.assertEqual(proof_step["run"], "python3 scripts/release_preparation.py")
        self.assertEqual(proof_step["env"]["RELEASE_TAG"], "${{ github.event.inputs.tag || github.ref_name }}")
        self.assertEqual(set(jobs["publish"]["needs"]), {"preparation", "verify", "desktop"})
        step = jobs["publish"]["steps"][-1]
        self.assertEqual(step["env"]["PREPARED_REVISION"], "${{ needs.preparation.outputs.revision }}")
        for name in ("current_revision", "PREPARED_REVISION"):
            check = f'test "${name}" = "$expected_revision"'
            self.assertLess(step["run"].index(check), step["run"].index("gh release create"))

    def test_revision_comparison_offline(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
        script = jobs["publish"]["steps"][-1]["run"]
        checks = script[script.index("current_revision="):script.index("python3 -c 'import hashlib")]
        # Exercise only the revision checks. Never run the release command.
        shell = 'set -euo pipefail\ngh() { test "$1" = api && echo "$TAG_SHA"; }\n' + checks
        with tempfile.TemporaryDirectory() as directory:
            for tag, artifact, prepared, expected in [
                (MERGE, MERGE, MERGE, True), (HEAD, MERGE, MERGE, False),
                (HEAD, HEAD, MERGE, False), (MERGE, HEAD, MERGE, False),
                (MERGE, MERGE, "", False),
            ]:
                with self.subTest(tag=tag, artifact=artifact, prepared=prepared):
                    Path(directory, "source.json").write_text(json.dumps({"source_revision": artifact}))
                    env = dict(PATH=os.environ["PATH"], GH_REPO=REPO, RELEASE_TAG=TAG,
                               TAG_SHA=tag, PREPARED_REVISION=prepared)
                    result = subprocess.run(["bash", "-c", shell], cwd=directory, env=env)
                    self.assertEqual(result.returncode == 0, expected)

    def test_invalid_release_inputs(self):
        for tag in ("", "1.2.10", "v01.2.10", "v1.2.10-rc1", "v1.2.10\n"):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                proof.verify(tag, "workflow_dispatch")
        with self.assertRaises(ValueError):
            proof.verify(TAG, "pull_request")

    def test_artifact_checkouts_cannot_follow_a_temporarily_moved_tag(self):
        # Preparation, source and final tag all agree. A desktop checkout
        # from a different commit must still fail before any build runs.
        workflows = ROOT / ".github/workflows"
        release = yaml.safe_load((workflows / "release.yml").read_text())["jobs"]
        for caller, builders in (("desktop", ("bundle", "windows-bundle")), ("verify", ("verify",))):
            job = release[caller]
            self.assertEqual(job["with"]["revision"], "${{ needs.preparation.outputs.revision }}")
            workflow = yaml.safe_load((ROOT / job["uses"]).read_text())
            for builder in builders:
                with self.subTest(builder=builder):
                    checkout, guard = workflow["jobs"][builder]["steps"][:2]
                    self.assertEqual(checkout["with"]["ref"],
                                     "${{ github.event_name == 'pull_request' && github.sha || inputs.revision }}")
                    self.assertEqual(guard["env"]["EXPECTED_REVISION"], checkout["with"]["ref"])
                    self.assertEqual(guard["shell"], "bash")
                    for actual, expected in [(MERGE, MERGE), (HEAD, MERGE), (MERGE, "")]:
                        shell = 'git() { echo "$ACTUAL"; }\n' + guard["run"]
                        result = subprocess.run(["bash", "-e", "-c", shell],
                                                env=dict(ACTUAL=actual, EXPECTED_REVISION=expected))
                        self.assertEqual(result.returncode == 0, actual == expected)
