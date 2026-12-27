"""Guard the release job that verifies the repository pendant; no network.

A release without a verified pendant must fail its run. These tests refuse a
workflow that drops the job, lets it fail softly, or no longer runs the real
verifier, and they run the job's own shell step against a fake `gh`.
"""

import contextlib
import copy
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
JOB = "repository-pendant"
TAG = "${{ github.event.inputs.tag || github.ref_name }}"
VERIFIER = "scripts/verify-repository-share.py"
COMMAND = f'python3 {VERIFIER} "$RELEASE_TAG" "$(git rev-parse HEAD)"'


# Copied unchanged from the producer, which owns the status contract.
VECTORS = json.loads((ROOT / "tests/fixtures/repository-share-status-vectors.json").read_text())

spec = importlib.util.spec_from_file_location("pendant_verifier", ROOT / VERIFIER)
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)


def accepted(name):
    return next(copy.deepcopy(v["document"]) for v in VECTORS["accept"] if v["name"] == name)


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

    def run_step(self, tag, lookups, status=None):
        """Run the job's own step as Actions does, with a `gh` that has no network.

        With a `status`, the release has that status file and no pendant files.
        """
        with tempfile.TemporaryDirectory() as temp:
            fake = Path(temp) / "gh"
            only_status = ""
            if status is not None:
                (Path(temp) / "status").write_text(json.dumps(status))
                only_status = (f'case "$*" in *{VECTORS["asset_name"]}) cp "{temp}/status" "$7/{VECTORS["asset_name"]}"; exit 0;;\n'
                               '*) echo "no assets match" >&2; exit 1;; esac\n')
            fake.write_text(
                "#!/bin/sh\n"
                f'echo "$*" >> "{temp}/calls"\n'
                + only_status +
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

    def test_step_ends_at_once_on_a_planted_content_error(self):
        started = time.monotonic()
        result = self.run_step("v1.2.3", lookups=3, status=accepted("failed: content-rejected"))
        elapsed = time.monotonic() - started
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("producer failed: content-rejected: the receiver check refused the archive content", result.stderr)
        self.assertLess(elapsed, 300)


class ProducerStatus(unittest.TestCase):
    """The producer's public status can only end the wait early with a failure."""

    def setUp(self):
        environment = patch.dict(os.environ, {"GITHUB_REPOSITORY": VECTORS["repository"]})
        environment.start()
        self.addCleanup(environment.stop)

    def wait(self, status, cost=0.0, attempts=80):
        """wait() on a release without pendant files, on a clock of our own.

        `status(now)` gives the bytes, exit code or exception of a status read.
        Every read lasts `cost` seconds, or its own timeout when that is less.
        """
        now = [0.0]
        self.timeouts = []

        def run(args, **options):
            self.timeouts.append(options["timeout"])
            answer = status(now[0]) if args[-1] == VECTORS["asset_name"] else 1
            now[0] += min(cost, options["timeout"])
            if cost > options["timeout"]:
                raise subprocess.TimeoutExpired("gh", options["timeout"])
            if isinstance(answer, Exception):
                raise answer
            if isinstance(answer, int):
                return SimpleNamespace(returncode=answer)
            (Path(args[args.index("--dir") + 1]) / VECTORS["asset_name"]).write_bytes(answer)
            return SimpleNamespace(returncode=0)

        def pause(seconds):
            now[0] += seconds

        log = io.StringIO()
        with contextlib.redirect_stderr(log), self.assertRaises(ValueError) as caught:
            verifier.wait(VECTORS["release_tag"], "1" * 40, attempts=attempts, pause=pause, run=run, clock=lambda: now[0])
        return str(caught.exception), log.getvalue(), now[0]

    def test_every_accepted_vector(self):
        classes = set()
        for vector in VECTORS["accept"]:
            document = vector["document"]
            with self.subTest(vector["name"]):
                error, log, elapsed = self.wait(lambda now: json.dumps(document).encode(), attempts=3)
                if document["state"] == "failed":
                    name = document["failure_class"]
                    classes.add(name)
                    self.assertEqual(error, f"repository pendant producer failed: {name}: {verifier.FAILURE_CLASSES[name]}")
                    self.assertEqual((log, elapsed), ("", 0))
                else:
                    shown = {"queued": "queued, builds ahead: 2"}.get(document["state"], document["state"])
                    self.assertEqual(log, f"repository pendant producer: {shown}\n")
                    self.assertIn(f"last known producer state: {shown}; exit=1", error)
                    self.assertEqual(elapsed, 60)
        self.assertEqual(classes, set(verifier.FAILURE_CLASSES))

    def assert_unknown(self, status):
        error, log, elapsed = self.wait(status, attempts=2)
        self.assertEqual(error, "repository pendant unverified after bounded trusted-producer wait; "
                                "last known producer state: unknown; exit=1")
        self.assertEqual((log, elapsed), ("", 30))

    def test_every_refused_vector_is_unknown(self):
        for vector in VECTORS["refuse"]:
            with self.subTest(vector["name"]):
                self.assert_unknown(lambda now: json.dumps(vector["document"]).encode())

    def test_malformed_status_is_unknown(self):
        failed = json.dumps(accepted("failed: timeout"))
        self.assertIsNotNone(verifier.parse_status(failed.encode(), VECTORS["repository"], VECTORS["release_tag"]))
        cases = {
            "empty": b"",
            "not JSON": b"/home/planted token",
            "cut short": failed[:-1].encode(),
            "not UTF-8": failed.encode() + b"\xff",
            "UTF-16": failed.encode("utf-16"),
            "duplicate field": failed.replace('"state"', '"state": "building", "state"').encode(),
            "duplicate equal field": failed.replace('"state"', '"state": "failed", "state"').encode(),
            "too long": failed.encode() + b" " * verifier.STATUS_BYTES,
            "too deep": b"[" * verifier.STATUS_BYTES,
            "class is a list": failed.replace('"timeout"', '["timeout"]').encode(),
            "class is an object": failed.replace('"timeout"', '{"timeout": 1}').encode(),
            "state is a list": failed.replace('"failed"', '["failed"]').encode(),
            "count of one hundred": json.dumps({**accepted("queued behind two"), "queued_ahead": 100}).encode(),
            "count is a float": json.dumps({**accepted("queued behind two"), "queued_ahead": 2.0}).encode(),
            "count with a failure": json.dumps({**accepted("failed: timeout"), "queued_ahead": 1}).encode(),
            "time with other digits": failed.replace("2026", "\u0662\u0660\u0662\u0666").encode(),
            "time with a new line": failed.replace("00Z", "00Z\\n").encode(),
            "other owner": failed.replace("intigraph/", "another/").encode(),
        }
        for name, raw in cases.items():
            with self.subTest(name):
                self.assert_unknown(lambda now: raw)

    def test_failed_reads_are_unknown(self):
        for answer in (1, 4, subprocess.TimeoutExpired("gh", 45), PermissionError("/home/planted"),
                       subprocess.SubprocessError("planted")):
            with self.subTest(answer=answer):
                self.assert_unknown(lambda now: answer)

    def test_exit_zero_without_a_file_is_unknown(self):
        def run(args, **options):
            return SimpleNamespace(returncode=0 if args[-1] == VECTORS["asset_name"] else 1)

        with self.assertRaisesRegex(ValueError, "producer state: unknown; exit=1"):
            verifier.wait(VECTORS["release_tag"], "1" * 40, attempts=1, run=run)

    def test_planted_text_never_reaches_the_output(self):
        planted = "/home/planted::error::token"
        for name in ("queued behind two", "failed: content-rejected"):
            document = accepted(name)
            for field in (*document, "log"):
                with self.subTest(document=name, field=field):
                    error, log, _ = self.wait(lambda now: json.dumps({**document, field: planted}).encode(), attempts=2)
                    self.assertNotIn("planted", error + log)
                    self.assertIn("producer state: unknown", error)

    def test_changes_are_printed_once_and_the_last_known_state_survives(self):
        first, second = accepted("queued behind two"), {**accepted("queued behind two"), "queued_ahead": 0}
        timeline = [first, first, second, accepted("building"), None, accepted("building")]
        def status(now):
            document = timeline[int(now // 30)] if now < 180 else None
            return 1 if document is None else json.dumps(document).encode()
        error, log, _ = self.wait(status, attempts=10)
        self.assertEqual(log.splitlines(), ["repository pendant producer: " + shown for shown in (
            "queued, builds ahead: 2", "queued, builds ahead: 0", "building")])
        self.assertIn("last known producer state: building; exit=1", error)

    def test_whole_wait_with_reads_stays_within_forty_minutes(self):
        queued = json.dumps(accepted("queued behind two")).encode()
        for cost in (0, 1, 7, 20, 44, 45, 1000):
            with self.subTest(cost=cost):
                error, _, elapsed = self.wait(lambda now: queued, cost=cost)
                self.assertIn("unverified after bounded", error)
                self.assertLessEqual(elapsed, 2400)
                self.assertGreaterEqual(elapsed, 2400 - 30 - 2 * 45)
                self.assertTrue(all(0 < timeout <= 45 for timeout in self.timeouts))

    def test_planted_content_error_ends_the_wait_under_five_minutes(self):
        # The producer has built for two minutes when it publishes the failure.
        # Every start time within one poll, and reads up to their limit.
        failed, building = (json.dumps(accepted(name)).encode() for name in ("failed: content-rejected", "building"))
        for cost in (0, 2, 45):
            for failure in range(120, 120 + 30 + 2 * 45 + 1, 5):
                with self.subTest(cost=cost, failure=failure):
                    error, _, elapsed = self.wait(lambda now: failed if now >= failure else building, cost=cost)
                    self.assertIn("producer failed: content-rejected", error)
                    # Just missed, then one pause and at most four reads.
                    self.assertLessEqual(elapsed - failure, 30 + 4 * 45)
                    self.assertLess(elapsed - failure, 300)

    def test_status_download_is_bounded_on_disk(self):
        with tempfile.TemporaryDirectory() as temp:
            fake = Path(temp) / "gh"
            fake.write_text(
                "#!/bin/sh\n"
                f'case "$*" in *{VECTORS["asset_name"]}) ;; *) exit 1;; esac\n'
                f'head -c 1000000 /dev/zero > "$7/planted" 2>/dev/null\n'
                f'wc -c < "$7/planted" > "{temp}/size"\n'
            )
            fake.chmod(0o755)
            with patch.dict(os.environ, {"PATH": temp + os.pathsep + os.environ["PATH"]}):
                with self.assertRaisesRegex(ValueError, "producer state: unknown"):
                    verifier.wait(VECTORS["release_tag"], "1" * 40, attempts=1)
            self.assertLessEqual(int((Path(temp) / "size").read_text()), verifier.STATUS_BYTES)


if __name__ == "__main__":
    unittest.main()
