"""Run the release notification step offline, with curl replaced by a shell function."""

import re
import subprocess
import unittest
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/release.yml"
TEXT = WORKFLOW.read_text()
JOB = TEXT.split("\n  notify-apt:\n", 1)[1]
JOB = re.split(r"^  [^ ]", JOB, maxsplit=1, flags=re.MULTILINE)[0]
STEP = yaml.safe_load(TEXT)["jobs"]["notify-apt"]["steps"][0]["run"]


class AptDispatch(unittest.TestCase):
    def test_only_after_publication(self):
        job = yaml.safe_load(TEXT)["jobs"]["notify-apt"]
        self.assertEqual(job["needs"], "publish")
        self.assertEqual(job["if"], "needs.publish.result == 'success'")
        self.assertEqual(job["permissions"], {})
        self.assertIn("secrets.APT_DISPATCH_TOKEN", JOB)
        self.assertNotIn("continue-on-error", JOB)
        self.assertNotIn("|| true", JOB)

    def dispatch(self, status="204", token="test-only", rc=0):
        mock = """
        curl() {
          echo called >&2
          read -r header
          [[ "$header" == "Authorization: Bearer test-only" ]] || return 1
          [[ "$*" != *test-only* ]] || return 1
          [[ "$*" == *'--data {"event_type":"release-published"}'* ]] || return 1
          [[ "$*" == *' https://api.github.com/repos/scbrown/apt/dispatches' ]] || return 1
          printf '%s' "$STATUS"
          return "$RC"
        }
        """
        result = subprocess.run(
            ["/bin/bash", "-c", mock + STEP],
            env={"APT_TOKEN": token, "STATUS": status, "RC": str(rc), "PATH": "/nonexistent"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.stderr.count("called"), int(bool(token)))
        self.assertNotIn("test-only", result.stdout + result.stderr)
        return result

    def test_unset_token_warns_and_passes(self):
        result = self.dispatch(token="")
        self.assertEqual(result.returncode, 0)
        self.assertIn("::warning::APT_DISPATCH_TOKEN is unset.", result.stdout)
        self.assertNotIn("::error::", result.stdout)
        self.assertNotIn("Notified", result.stdout)

    def test_set_token_requires_acknowledgement(self):
        result = self.dispatch()
        self.assertEqual(result.returncode, 0)
        self.assertIn("Notified scbrown/apt", result.stdout)
        self.assertNotEqual(self.dispatch(rc=28).returncode, 0)
        for status in ("200", "302", "403", "500"):
            with self.subTest(status=status):
                result = self.dispatch(status)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"::error::scbrown/apt dispatch returned HTTP {status}", result.stdout)


if __name__ == "__main__":
    unittest.main()
