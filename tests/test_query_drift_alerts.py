"""The stored-query drift alerts read exactly the series the drift check writes."""
import re
import shutil
import subprocess
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from camayoc_cli import query_drift  # noqa: E402

RULES = Path(__file__).resolve().parents[1] / 'config/prometheus'
METRIC = re.compile(r'\bcamayoc_stored_quer\w+')


class DriftAlertRulesTest(unittest.TestCase):
    def test_every_series_the_rules_read_is_one_the_gauge_writes(self):
        written = set(METRIC.findall(query_drift.gauge_text(query_drift.Report(checked=1))))
        read = set(METRIC.findall((RULES / 'stored-query-drift.rules.yml').read_text()))
        self.assertTrue(read)
        self.assertLessEqual(read, written)

    def test_the_drift_alert_waits_out_one_delivery(self):
        text = (RULES / 'stored-query-drift.rules.yml').read_text()
        block = text.split('- alert: CamayocStoredQueryDrift\n', 1)[1].split('- alert:', 1)[0]
        self.assertIn('state=~"missing|differ"', block)
        self.assertIn('for: 1h', block)

    def test_the_drift_guidance_names_the_same_source_and_plane(self):
        text = (RULES / 'stored-query-drift.rules.yml').read_text()
        block = text.split('- alert: CamayocStoredQueryDrift\n', 1)[1].split('- alert:', 1)[0]
        for command in ('cy queries check', 'cy queries sync'):
            tail = ' '.join(block.split(command, 1)[1].split())
            self.assertTrue(tail.startswith('--source DIR --plane-ns NS'), (command, tail[:60]))

    @unittest.skipUnless(shutil.which('promtool'), 'promtool not installed')
    def test_promtool_rule_tests_pass(self):
        for args in (['check', 'rules', 'stored-query-drift.rules.yml'],
                     ['test', 'rules', 'stored-query-drift_test.yml']):
            result = subprocess.run(['promtool', *args], cwd=RULES, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
