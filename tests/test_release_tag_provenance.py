"""arming: ci/library -- offline tag provenance audit; no forge or tag writes."""
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from scripts import release_tag_provenance as audit


A, B, C, D = (c * 40 for c in "abcd")


def record(tag, sha, phase="verified", **changes):
    body = dict(tag=tag, source=sha, phase=phase, repo="example/camayoc",
                request=dict(ref="refs/tags/" + tag, sha=sha))
    body.update(changes)
    return dict(body, integrity=audit.integrity(body))


class TagProvenance(unittest.TestCase):
    def setUp(self):
        self.journal = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write(self, tag, value):
        text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
        (self.journal / (tag + ".json")).write_text(text)

    def status(self, tag, target, annotated=False):
        return audit.classify(tag, target, annotated, audit.read_journal(self.journal, tag))

    def test_ls_remote_peels_annotated_tags_and_skips_unstable(self):
        listing = "\n".join([
            f"{A}\trefs/tags/v0.1.3", f"{B}\trefs/tags/v0.1.4", f"{C}\trefs/tags/v0.1.4^{{}}",
            f"{D}\trefs/tags/v0.2.0-rc1", f"{D}\trefs/tags/latest", "",
        ])
        self.assertEqual(audit.parse_ls_remote(listing),
                         {"v0.1.3": (A, False), "v0.1.4": (C, True)})
        for bad in ["nonsense", f"{A}\trefs/heads/main", f"{A}\trefs/tags/v1.0.0\n{B}\trefs/tags/v1.0.0",
                    f"{A}\trefs/tags/v1.0.0^{{}}"]:
            with self.subTest(bad=bad), self.assertRaises(audit.Unreadable):
                audit.parse_ls_remote(bad)

    def test_only_a_verified_matching_record_is_journaled(self):
        self.write("v0.1.3", record("v0.1.3", A))
        self.assertEqual(self.status("v0.1.3", A), "journaled")
        self.assertEqual(self.status("v0.1.3", B), "target-mismatch")
        self.assertEqual(self.status("v0.1.4", A), "unjournaled")
        self.write("v0.1.5", record("v0.1.5", A, phase="pending"))
        self.assertEqual(self.status("v0.1.5", A), "journal-pending")

    def test_annotated_tag_is_never_producer_made(self):
        # A matching record does not excuse an annotated tag: the producer
        # only creates lightweight refs, so someone re-cut it by hand.
        self.write("v0.1.3", record("v0.1.3", A))
        self.assertEqual(self.status("v0.1.3", A, annotated=True), "annotated")

    def test_tampered_or_foreign_records_are_invalid(self):
        tampered = record("v0.1.3", A)
        tampered["source"] = B
        tampered["request"]["sha"] = B
        for value in [tampered, record("v0.1.4", A), "{", "[]",
                      record("v0.1.3", A, request=dict(ref="refs/tags/v0.1.4", sha=A))]:
            with self.subTest(value=value):
                self.write("v0.1.3", value)
                self.assertEqual(self.status("v0.1.3", B if value is tampered else A),
                                 "journal-invalid")

    def test_enforce_from_reports_history_without_failing_it(self):
        self.write("v0.1.13", record("v0.1.13", B))
        rows = audit.audit({"v0.1.4": (A, True), "v0.1.13": (B, False), "v0.1.9": (C, False)},
                           self.journal, "v0.1.10")
        self.assertEqual([(r["tag"], r["status"], r["enforced"]) for r in rows], [
            ("v0.1.4", "annotated", False), ("v0.1.9", "unjournaled", False),
            ("v0.1.13", "journaled", True)])

    def run_main(self, listing, *args):
        result = subprocess.CompletedProcess([], 0, stdout=listing)
        out = io.StringIO()
        with patch.object(audit.subprocess, "run", return_value=result), redirect_stdout(out):
            code = audit.main(["--journal", str(self.journal), *args])
        return code, json.loads(out.getvalue())

    def test_exit_status_distinguishes_ok_alert_and_unknown(self):
        self.write("v0.1.3", record("v0.1.3", A))
        self.assertEqual(self.run_main(f"{A}\trefs/tags/v0.1.3\n")[0], 0)
        code, report = self.run_main(f"{A}\trefs/tags/v0.1.3\n{B}\trefs/tags/v0.1.4\n")
        self.assertEqual((code, report["state"]), (1, "ALERT"))
        self.assertEqual(self.run_main(f"{B}\trefs/tags/v0.1.4\n", "--enforce-from", "v0.1.5")[0], 0)
        self.assertEqual(self.run_main("garbage")[0], 2)
        with patch.object(audit.subprocess, "run",
                          side_effect=subprocess.CalledProcessError(128, "git")), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(audit.main(["--journal", str(self.journal)]), 2)
        missing = str(self.journal / "absent")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(audit.main(["--journal", missing]), 2)
        self.assertEqual(json.loads(out.getvalue())["state"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
