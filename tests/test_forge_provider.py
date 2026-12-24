"""Generic blocker probes reach a forge only through the configured provider."""
import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import blocked_by as bb  # noqa: E402
import forge_provider as fp  # noqa: E402

PR, BRANCH = "example/tool#7", "example/tool@release/1.x"


class ForgeProvider(unittest.TestCase):
    def probe(self, function, ref, output, forge=None):
        """(answer, argvs run, stderr) with the forge CLI replaced."""
        calls, err = [], io.StringIO()

        def run(argv):
            calls.append(argv)
            return output
        env = {} if forge is None else {fp.ENV: forge}
        with patch.dict(os.environ, env), patch.object(fp, "run", run), \
                contextlib.redirect_stderr(err):
            if forge is None:
                os.environ.pop(fp.ENV, None)
            answer = function(ref)
        return answer, calls, err.getvalue()

    def test_supported_forge_answers_merge_state(self):
        for forge in (None, "github", "GitHub"):
            for output, want in (("true\n", True), ("false\n", False), (None, None)):
                with self.subTest(forge=forge, output=output):
                    answer, calls, err = self.probe(bb.probe_pr_merged, PR, output, forge)
                    self.assertIs(answer, want)
                    self.assertEqual(calls, [["gh", "api", "repos/example/tool/pulls/7",
                                              "--jq", ".merged"]])
                    self.assertEqual(err, "")

    def test_supported_forge_answers_branch_ci(self):
        for output, want in (("success\n", True), ("failure\n", False), ("\n", None), (None, None)):
            with self.subTest(output=output):
                answer, calls, _ = self.probe(bb.probe_ci_green, BRANCH, output)
                self.assertIs(answer, want)
                self.assertEqual(calls, [[
                    "gh", "run", "list", "-R", "example/tool", "-b", "release/1.x", "--status",
                    "completed", "-L", "1", "--json", "conclusion", "--jq", ".[0].conclusion"]])

    def test_latest_release_or_none(self):
        good = '{"tagName": "v1.2.3", "publishedAt": "2026-12-01T00:00:00Z", "url": "https://example.org/r"}'
        want = {"tag": "v1.2.3", "published_at": "2026-12-01T00:00:00Z", "url": "https://example.org/r"}
        for output, expected in ((good, want), (None, None), ("", None), ("{}", None), ("[]", None)):
            with self.subTest(output=output), patch.object(fp, "run", return_value=output):
                self.assertEqual(fp.GitHub().latest_release("example/tool"), expected)

    def test_refused_forge_is_unknown_and_queries_nothing(self):
        for forge in ("forgejo", "gitlab", "unheard-of", ""):
            for function, ref in ((bb.probe_pr_merged, PR), (bb.probe_ci_green, BRANCH)):
                with self.subTest(forge=forge, probe=function.__name__):
                    answer, calls, err = self.probe(function, ref, "true\n", forge)
                    self.assertIsNone(answer)
                    self.assertEqual(calls, [])
                    self.assertIn("not supported (supported: github)", err)

    def test_provider_raises_for_a_refused_forge(self):
        self.assertIsInstance(fp.provider("github"), fp.GitHub)
        for forge in ("forgejo", "gitlab", "unheard-of"):
            with self.subTest(forge=forge), self.assertRaisesRegex(fp.UnsupportedForge, forge):
                fp.provider(forge)


if __name__ == "__main__":
    unittest.main()
