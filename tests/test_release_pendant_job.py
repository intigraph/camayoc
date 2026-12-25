"""Guard the release job that verifies the repository pendant; no network.

A release without a verified pendant must fail its run. These tests refuse a
workflow that drops the job, lets it fail softly, or no longer runs the real
verifier, and they run the job's own shell step against a fake `gh`.
"""

import copy
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
JOB = "repository-pendant"
TAG = "${{ github.event.inputs.tag || github.ref_name }}"
VERIFIER = "scripts/verify-repository-share.py"
COMMAND = f'python3 {VERIFIER} "$RELEASE_TAG" "$(git rev-parse HEAD)"'


def load_workflow():
    return yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())


def problems(workflow, root=ROOT):
    """Every way the workflow fails to gate a release on its pendant."""
    job = workflow["jobs"].get(JOB)
    if job is None:
        return ["job is missing"]
    found = []
    # An exact key set also refuses keys that change what a failure means,
    # such as `strategy`, `defaults`, `container` or `continue-on-error`.
    if set(job) != {"name", "needs", "if", "runs-on", "timeout-minutes", "permissions", "steps"}:
        found.append("unexpected job keys")
    if job.get("needs") != "publish" or job.get("if") != "needs.publish.result == 'success'":
        found.append("job does not follow every successful publication")
    if "publish" not in workflow["jobs"]:
        found.append("publish job is missing")
    if job.get("permissions") != {"contents": "read"}:
        found.append("job permissions changed")
    if "defaults" in workflow:
        found.append("workflow defaults can change the step shell")
    steps = job.get("steps", [])
    if any("continue-on-error" in part for part in (job, *steps)):
        found.append("failure is soft")
    if len(steps) != 2:
        return [*found, "unexpected steps"]
    checkout, verify = steps
    if (set(checkout) != {"uses", "with"} or not checkout["uses"].startswith("actions/checkout@")
            or checkout["with"] != {"ref": "refs/tags/" + TAG, "fetch-depth": 0}):
        found.append("job does not check out the release tag")
    if set(verify) != {"name", "env", "run"} or verify["run"].strip() != COMMAND:
        found.append("verifier command changed")
    if verify.get("env") != {"GH_TOKEN": "${{ github.token }}", "RELEASE_TAG": TAG}:
        found.append("verifier environment changed")
    if not (root / VERIFIER).is_file():
        found.append("verifier is missing")
    return found


class ReleasePendantJob(unittest.TestCase):
    def test_workflow_gates_release_on_pendant(self):
        self.assertEqual(problems(load_workflow()), [])

    def test_guard_refuses_each_weakening(self):
        def job(edit):
            return lambda workflow: edit(workflow["jobs"][JOB])

        def step(**values):
            return job(lambda j: j["steps"][1].update(values))

        cases = {
            "removed": (lambda w: w["jobs"].pop(JOB), "job is missing"),
            "soft job": (job(lambda j: j.update({"continue-on-error": True})), "failure is soft"),
            "soft step": (step(**{"continue-on-error": True}), "failure is soft"),
            "soft expression": (step(**{"continue-on-error": "${{ always() }}"}), "failure is soft"),
            "never runs": (job(lambda j: j.update({"if": "false"})), "job does not follow every successful publication"),
            "skipped step": (step(**{"if": "false"}), "verifier command changed"),
            "detached": (job(lambda j: j.pop("needs")), "job does not follow every successful publication"),
            "masked exit": (step(run=COMMAND + " || true"), "verifier command changed"),
            "stubbed": (step(run="true"), "verifier command changed"),
            "no verifier step": (job(lambda j: j["steps"].pop()), "unexpected steps"),
            "lenient shell": (step(shell="bash {0} || true"), "verifier command changed"),
            "default shell": (lambda w: w.update({"defaults": {"run": {"shell": "bash {0} || true"}}}),
                              "workflow defaults can change the step shell"),
            "wrong revision": (job(lambda j: j["steps"][0]["with"].pop("ref")),
                               "job does not check out the release tag"),
        }
        for name, (edit, expected) in cases.items():
            with self.subTest(case=name):
                workflow = copy.deepcopy(load_workflow())
                edit(workflow)
                self.assertIn(expected, problems(workflow))

    def test_guard_refuses_missing_verifier(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertIn("verifier is missing", problems(load_workflow(), Path(temp)))

    def run_step(self, tag, lookups):
        """Run the job's own step as Actions does, with a `gh` that has no network."""
        with tempfile.TemporaryDirectory() as temp:
            fake = Path(temp) / "gh"
            fake.write_text(
                "#!/bin/sh\n"
                f'echo "$*" >> "{temp}/calls"\n'
                'while [ "$#" -gt 0 ]; do case "$1" in\n'
                '  --dir) dir=$2; shift;;\n'
                '  --pattern) echo synthetic > "$dir/$2"; shift;;\n'
                "esac; shift; done\n"
            )
            fake.chmod(0o755)
            step = load_workflow()["jobs"][JOB]["steps"][1]["run"]
            result = subprocess.run(
                ["bash", "-e", "-c", step], cwd=ROOT, capture_output=True, text=True, timeout=60,
                env={"PATH": temp + os.pathsep + os.environ["PATH"], "HOME": temp, "GH_TOKEN": "",
                     "RELEASE_TAG": tag, "GITHUB_REPOSITORY": "intigraph/camayoc"},
            )
            calls = Path(temp) / "calls"
            self.assertEqual(len(calls.read_text().splitlines()) if calls.exists() else 0, lookups)
            return result

    def test_step_fails_on_invalid_assets(self):
        result = self.run_step("v1.2.3", lookups=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("archive checksum mismatch", result.stderr)

    def test_step_fails_on_invalid_tag_before_any_lookup(self):
        result = self.run_step("not-a-version", lookups=0)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid release identity", result.stderr)


if __name__ == "__main__":
    unittest.main()
