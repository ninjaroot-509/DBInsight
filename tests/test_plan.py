import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dbinsight import summarize_plan, compare_plan_summaries


class PlanSummaryTest(unittest.TestCase):
    def test_only_numeric_summary_is_returned(self):
        plan = [{"Plan": {"Node Type": "private-table", "Filter": "secret-literal", "Total Cost": 12.5,
                           "Plan Rows": 3, "Plans": [{"Node Type": "Index Scan", "Index Cond": "secret-index"}]},
                 "Query Text": "secret-sql"}]
        summary = summarize_plan(plan)
        self.assertEqual(summary["plan_nodes"], 2)
        self.assertEqual(summary["max_depth"], 2)
        self.assertEqual(summary["estimated_total_cost"], 12.5)
        self.assertEqual(summary["estimated_rows"], 3)
        self.assertEqual(summary["scan_counts"]["index_scan"], 1)
        self.assertEqual(summary["scan_counts"]["other"], 1)
        for value in ("private-table", "secret-literal", "secret-index", "secret-sql"):
            self.assertNotIn(value, json.dumps(summary))

    def test_nested_scans_and_unknown_nodes_are_aggregated(self):
        plan = [{"Plan": {"Node Type": "Seq Scan", "Plans": [
            {"Node Type": "Index Scan", "Plans": [{"Node Type": "Index Only Scan"}]},
            {"Node Type": "Bitmap Heap Scan", "Plans": [{"Node Type": "Bitmap Index Scan"}]},
            {"Node Type": "sensitive-unknown"}, {"Node Type": ["secret"]}, {}]}}]
        counts = summarize_plan(plan)["scan_counts"]
        self.assertEqual(counts, {"seq_scan": 1, "index_scan": 1, "index_only_scan": 1,
                                  "bitmap_heap_scan": 1, "bitmap_index_scan": 1, "other": 3})
        self.assertNotIn("sensitive-unknown", json.dumps(counts))
        self.assertNotIn("secret", json.dumps(counts))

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

    def test_disk_sorts_nested_missing_and_workers(self):
        plan = [{"Plan": {"Node Type": "Sort", "Sort Space Type": "Disk", "Sort Space Used": 32,
                          "Workers": [{"Sort Space Type": "Disk", "Sort Space Used": 999}],
                          "Plans": [{"Node Type": "Sort", "Sort Space Type": "Memory", "Sort Space Used": 8},
                                    {"Node Type": "Sort", "Sort Space Type": "Disk", "Sort Space Used": 12}],
                          "Filter": "secret-sql"}}]
        summary = summarize_plan(plan)
        self.assertEqual(summary["disk_sort_nodes"], 2)
        self.assertEqual(summary["disk_sort_space_kb"], 44)
        self.assertNotIn("secret-sql", json.dumps(summary))
        self.assertEqual(summarize_plan([{"Plan": {"Node Type": "Seq Scan"}}])["disk_sort_space_kb"], 0)
        unknown = summarize_plan([{"Plan": {"Node Type": "Sort"}}])
        self.assertIsNone(unknown["disk_sort_nodes"])
        self.assertIsNone(unknown["disk_sort_space_kb"])
        missing_size = summarize_plan([{"Plan": {"Node Type": "Sort", "Sort Space Type": "Disk"}}])
        self.assertEqual(missing_size["disk_sort_nodes"], 1)
        self.assertIsNone(missing_size["disk_sort_space_kb"])
        for invalid in (-1, 1.5, True, "secret"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                summarize_plan([{"Plan": {"Node Type": "Sort", "Sort Space Type": "Disk", "Sort Space Used": invalid}}])

    def test_compare_summaries_and_legacy_fields(self):
        before = {"estimated_total_cost": 4.5, "estimated_rows": 10,
                  "scan_counts": {"seq_scan": 1, "other": 0, "secret-name": 3}, "sql": "private-query"}
        after = {"estimated_total_cost": 3, "estimated_rows": 14,
                 "scan_counts": {"seq_scan": 0, "other": 2, "secret-name": 4}}
        result = compare_plan_summaries(before, after)
        self.assertEqual(result["estimated_total_cost"], {"status": "ok", "change": -1.5})
        self.assertEqual(result["estimated_rows"]["change"], 4)
        self.assertEqual(result["scan_counts"]["seq_scan"]["change"], -1)
        self.assertEqual(result["scan_counts"]["other"]["change"], 2)
        self.assertEqual(compare_plan_summaries({}, after)["scan_counts"]["seq_scan"]["status"], "missing")
        self.assertNotIn("secret-name", json.dumps(result))
        self.assertNotIn("private-query", json.dumps(result))
        for invalid in (True, -1, 1.5, float("nan")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                compare_plan_summaries({"estimated_rows": invalid}, after)

    def test_compare_disk_sorts_and_unknown_values(self):
        before = {"disk_sort_nodes": 2, "disk_sort_space_kb": 40, "sql": "private-query"}
        after = {"disk_sort_nodes": 3, "disk_sort_space_kb": 10}
        result = compare_plan_summaries(before, after)
        self.assertEqual(result["disk_sort_nodes"], {"status": "ok", "change": 1})
        self.assertEqual(result["disk_sort_space_kb"], {"status": "ok", "change": -30})
        self.assertNotIn("private-query", json.dumps(result))
        for key in ("disk_sort_nodes", "disk_sort_space_kb"):
            for old, new in (({}, after), (before, {}), ({key: None}, after), (before, {key: None})):
                self.assertEqual(compare_plan_summaries(old, new)[key], {"status": "missing", "change": None})
            self.assertEqual(compare_plan_summaries({key: 0}, {key: 0})[key], {"status": "ok", "change": 0})
            for value in (-1, 1.5, True, "secret"):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    compare_plan_summaries({key: value}, after)

    def test_compare_plans_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            before, after = Path(directory) / "before.json", Path(directory) / "after.json"
            before.write_text(json.dumps({"estimated_rows": 2, "sql": "private-query"}))
            after.write_text(json.dumps({"estimated_rows": 5}))
            result = subprocess.run(["dbinsight-compare-plans", str(before), str(after)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["estimated_rows"]["change"], 3)
            self.assertNotIn("private-query", result.stdout)

    def test_compare_structure_changes_missing_and_invalid(self):
        before = {"plan_nodes": 5, "max_depth": 3, "sql": "secret-query"}
        after = {"plan_nodes": 2, "max_depth": 3}
        result = compare_plan_summaries(before, after)
        self.assertEqual(result["plan_nodes"], {"status": "ok", "change": -3})
        self.assertEqual(result["max_depth"], {"status": "ok", "change": 0})
        self.assertNotIn("secret-query", json.dumps(result))
        for key in ("plan_nodes", "max_depth"):
            self.assertEqual(compare_plan_summaries({}, after)[key], {"status": "missing", "change": None})
            for value in (-1, 1.5, True, "secret", float("nan")):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    compare_plan_summaries({key: value}, after)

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
