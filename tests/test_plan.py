import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dbinsight import summarize_plan


class PlanSummaryTest(unittest.TestCase):
    def test_only_numeric_summary_is_returned(self):
        plan = [{"Plan": {"Node Type": "private-table", "Filter": "secret-literal", "Total Cost": 12.5,
                           "Plan Rows": 3, "Plans": [{"Node Type": "Index Scan", "Index Cond": "secret-index"}]},
                 "Query Text": "secret-sql"}]
        summary = summarize_plan(plan)
        self.assertEqual(summary, {"plan_nodes": 2, "max_depth": 2, "estimated_total_cost": 12.5, "estimated_rows": 3})
        for value in ("private-table", "secret-literal", "secret-index", "secret-sql"):
            self.assertNotIn(value, json.dumps(summary))

    def test_rejects_malformed_and_nonfinite_values(self):
        for value in ([], [{"Plan": {"Total Cost": "secret"}}], [{"Plan": {"Plan Rows": float("nan")}}],
                      [{"Plan": {"Plans": ["secret"]}}]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                summarize_plan(value)

    def test_row_estimates_are_integers_but_costs_may_be_fractional(self):
        summary = summarize_plan([{"Plan": {"Plan Rows": 3, "Total Cost": 1.5}}])
        self.assertEqual(summary["estimated_rows"], 3)
        self.assertEqual(summary["estimated_total_cost"], 1.5)
        for value in (1.5, 1.0, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                summarize_plan([{"Plan": {"Plan Rows": value}}])

    def test_cli_errors_do_not_echo_sensitive_input(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.json"
            path.write_text('{"secret-example":', encoding="utf-8")
            result = subprocess.run([sys.executable, "-c", "from dbinsight import plan_main; plan_main()", str(path)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("secret-example", result.stdout + result.stderr)

    def test_cli_summarizes_local_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.json"
            path.write_text(json.dumps([{"Plan": {"Total Cost": 2.5, "Plan Rows": 4,
                                                       "Filter": "secret-expression"}}]), encoding="utf-8")
            result = subprocess.run(["dbinsight-plan", str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["estimated_rows"], 4)
            self.assertNotIn("secret-expression", result.stdout + result.stderr)
