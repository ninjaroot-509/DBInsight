import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from dbinsight import compare_reports


class CompareReportsTest(unittest.TestCase):
    def test_changes_resets_missing_and_privacy(self):
        before = {"sequential_scans": 50, "index_scans": 2, "user_tables": 5,
                  "secret": "private-before", "client_connections": None}
        after = {"sequential_scans": 3, "index_scans": 8, "user_tables": 4,
                 "secret": "private-after", "client_connections": 2}
        result = compare_reports(before, after)
        self.assertEqual(result["sequential_scans"], {"status": "reset_or_changed", "change": None})
        self.assertEqual(result["index_scans"], {"status": "continuity_unverified", "change": 6})
        self.assertEqual(result["user_tables"], {"status": "ok", "change": -1})
        self.assertEqual(result["client_connections"], {"status": "missing", "change": None})
        self.assertNotIn("private-", json.dumps(result))

    def test_new_gauges_distinguish_missing_and_zero(self):
        fields = ("visible_long_transactions_60s", "visible_long_active_transactions_60s",
                  "visible_long_idle_transactions_60s", "blocked_client_sessions", "visible_aborted_state_sessions_60s")
        old_report = {"user_tables": 1}
        zeros = {field: 0 for field in fields}
        increased = {field: 2 for field in fields}
        for field in fields:
            with self.subTest(field=field):
                for before, after in ((old_report, zeros), (zeros, old_report)):
                    self.assertEqual(compare_reports(before, after)[field],
                                     {"status": "missing", "change": None})
                self.assertEqual(compare_reports(zeros, increased)[field],
                                 {"status": "visibility_unverified", "change": None})
                self.assertEqual(compare_reports(zeros, zeros)[field],
                                 {"status": "visibility_unverified", "change": None})
                with self.assertRaises(ValueError):
                    compare_reports({field: 0.5}, zeros)

    def test_index_statistics_are_reset_sensitive_counters(self):
        for field in ("user_index_scans", "user_index_entries_read", "user_index_rows_fetched"):
            with self.subTest(field=field):
                self.assertEqual(compare_reports({}, {field: 0})[field]["status"], "missing")
                self.assertEqual(compare_reports({field: 5}, {field: 2})[field]["status"], "reset_or_changed")
                self.assertEqual(compare_reports({field: 2}, {field: 5})[field],
                                 {"status": "continuity_unverified", "change": 3})

    def test_session_visibility_and_legacy_reports(self):
        fields = ("client_connections", "active_client_sessions", "inactive_client_sessions",
                  "unknown_client_sessions", "unclassified_database_sessions", "blocked_client_sessions",
                  "visible_open_transactions", "oldest_visible_transaction_seconds",
                  "visible_long_transactions_60s", "visible_long_active_transactions_60s",
                  "visible_long_idle_transactions_60s")
        for field in fields:
            with self.subTest(field=field):
                self.assertEqual(compare_reports({field: 2}, {field: 0})[field],
                                 {"status": "visibility_unverified", "change": None})
                self.assertEqual(compare_reports({}, {field: 0})[field],
                                 {"status": "missing", "change": None})

    def test_row_estimates_are_gauges_and_old_reports_are_missing(self):
        for field in ("estimated_live_rows", "estimated_dead_rows"):
            with self.subTest(field=field):
                self.assertEqual(compare_reports({}, {field: 0})[field]["status"], "missing")
                self.assertEqual(compare_reports({field: 5}, {field: 2})[field], {"status": "ok", "change": -3})
                with self.assertRaises(ValueError):
                    compare_reports({field: 1.5}, {field: 2})

    def test_database_blocks_are_reset_sensitive(self):
        for field in ("database_blocks_read", "database_blocks_hit"):
            with self.subTest(field=field):
                self.assertEqual(compare_reports({}, {field: 0})[field]["status"], "missing")
                self.assertEqual(compare_reports({field: 10}, {field: 2})[field]["status"], "reset_or_changed")
                self.assertEqual(compare_reports({field: 2}, {field: 10})[field]["status"], "continuity_unverified")

    def test_database_cumulative_counters(self):
        for field in ("database_temp_files", "database_temp_bytes", "database_deadlocks", "database_recovery_conflicts", "database_checksum_failures",
                      "database_transactions_committed", "database_transactions_rolled_back"):
            with self.subTest(field=field):
                self.assertEqual(compare_reports({}, {field: 0})[field], {"status": "missing", "change": None})
                self.assertEqual(compare_reports({field: 3}, {field: 0})[field]["status"], "reset_or_changed")
                self.assertEqual(compare_reports({field: 0}, {field: 3})[field], {"status": "continuity_unverified", "change": 3})
                self.assertEqual(compare_reports({field: 0}, {field: 0})[field], {"status": "continuity_unverified", "change": 0})
                self.assertEqual(compare_reports({field: 1, "stats_reset": "2026-01-01T00:00:00+00:00"},
                                                 {field: 4, "stats_reset": "2026-01-02T00:00:00+00:00"})[field]["status"], "reset_or_changed")
                for invalid in (1.5, -1, True, "invalid"):
                    with self.assertRaises(ValueError):
                        compare_reports({field: invalid}, {field: 0})

    def test_database_block_ratio_and_reset_are_distinct(self):
        old = {"database_blocks_read": 10, "database_blocks_hit": 0,
               "database_block_hit_ratio": 0.0, "stats_reset": "2026-01-01T00:00:00+00:00"}
        reset = {"database_blocks_read": 20, "database_blocks_hit": 0,
                 "database_block_hit_ratio": 0.0, "stats_reset": "2026-01-02T00:00:00+00:00"}
        comparison = compare_reports(old, reset)
        self.assertEqual(comparison["database_blocks_read"], {"status": "reset_or_changed", "change": None})
        self.assertEqual(comparison["database_block_hit_ratio"], {"status": "cumulative_ratio_unverified", "change": None})
        for missing in ({}, {"database_block_hit_ratio": None}):
            self.assertEqual(compare_reports(missing, old)["database_block_hit_ratio"],
                             {"status": "missing", "change": None})
        for invalid in (True, -0.1, 1.1, float("nan"), "secret"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                compare_reports({"database_block_hit_ratio": invalid}, old)

    def test_invalid_values_fail(self):
        for value in (True, "secret-value", -1, float("nan")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                compare_reports({"index_scans": value}, {})
        with self.assertRaises(ValueError):
            compare_reports({"user_tables": 10**1000}, {"user_tables": 1.0})

    def test_integer_units_and_fractional_seconds(self):
        for field in ("user_tables", "total_relation_bytes", "index_scans", "slow_query_groups_mean_1s"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                compare_reports({field: 1.5}, {field: 2})
        result = compare_reports({"oldest_visible_transaction_seconds": 1.25},
                                 {"oldest_visible_transaction_seconds": 2.5})
        self.assertEqual(result["oldest_visible_transaction_seconds"], {"status": "visibility_unverified", "change": None})

    def test_reset_marker_changed_even_when_counter_grows(self):
        before = {"index_scans": 10, "stats_reset": "2026-01-01T00:00:00+00:00"}
        after = {"index_scans": 20, "stats_reset": "2026-01-02T00:00:00+00:00"}
        self.assertEqual(compare_reports(before, after)["index_scans"],
                         {"status": "reset_or_changed", "change": None})
        after["stats_reset"] = "2025-12-31T19:00:00-05:00"
        self.assertEqual(compare_reports(before, after)["index_scans"]["status"], "continuity_unverified")
        after["stats_reset"] = "private-invalid"
        with self.assertRaises(ValueError):
            compare_reports(before, after)

    def test_cli_compares_files_and_hides_input_on_error(self):
        with tempfile.TemporaryDirectory() as directory:
            before, after = Path(directory) / "before.json", Path(directory) / "after.json"
            before.write_text(json.dumps({"index_scans": 1, "query": "secret-query"}))
            after.write_text(json.dumps({"index_scans": 3, "query": "secret-query"}))
            result = subprocess.run(["dbinsight-compare", str(before), str(after)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["index_scans"]["change"], 2)
            self.assertNotIn("secret-query", result.stdout + result.stderr)
            after.write_text('{"secret-invalid":')
            result = subprocess.run(["dbinsight-compare", str(before), str(after)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("secret-invalid", result.stdout + result.stderr)
