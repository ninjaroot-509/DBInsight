import getpass
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import psycopg

from dbinsight import report, compare_reports, block_hit_ratio, ABORTED_STATE_QUERY


class LocalPostgresReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bindir = subprocess.check_output(["pg_config", "--bindir"], text=True).strip()
        cls.pg_ctl = str(Path(bindir) / "pg_ctl")
        cls.directory = tempfile.TemporaryDirectory(prefix=".dbinsight-test-", dir=".")
        cls.root = Path(cls.directory.name).resolve()
        cls.data = cls.root / "data"
        cls.socket_directory = tempfile.TemporaryDirectory(prefix="dbi-", dir="/tmp")
        cls.addClassCleanup(cls.socket_directory.cleanup)
        cls.addClassCleanup(cls.directory.cleanup)
        cls.socket_dir = Path(cls.socket_directory.name)
        cls.user = getpass.getuser()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        subprocess.run([str(Path(bindir) / "initdb"), "-D", str(cls.data), "-A", "trust", "-U", cls.user],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run([cls.pg_ctl, "-D", str(cls.data), "-l", str(cls.root / "postgres.log"),
                        "-o", f"-F -k {cls.socket_dir} -p {cls.port} -c listen_addresses='' -c shared_preload_libraries=pg_stat_statements", "-w", "start"],
                       check=True, stdout=subprocess.DEVNULL)
        cls.addClassCleanup(subprocess.run, [cls.pg_ctl, "-D", str(cls.data), "-m", "immediate", "-w", "stop"],
                            check=True, stdout=subprocess.DEVNULL)

    def test_report_matches_catalog_without_sensitive_values(self):
        connection_args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**connection_args) as conn:
            conn.execute("CREATE TABLE synthetic (secret text)")
            conn.execute("INSERT INTO synthetic VALUES (%s)", ("private-example-value",))
            expected = conn.execute("SELECT count(*), sum(pg_total_relation_size(relid)) FROM pg_stat_user_tables").fetchone()
        result = report(str(self.socket_dir), self.port, "postgres", self.user)
        self.assertEqual(result["user_tables"], expected[0])
        self.assertEqual(result["total_relation_bytes"], expected[1])
        self.assertNotIn("private-example-value", json.dumps(result))
        self.assertNotIn("INSERT", json.dumps(result))

    def test_rejects_non_absolute_socket(self):
        with self.assertRaises(ValueError):
            report("localhost", self.port, "postgres", self.user)

    def test_database_block_statistics_match_catalog(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args, autocommit=True) as conn:
            conn.execute("SELECT count(*) FROM pg_class").fetchone()
            conn.execute("SELECT pg_stat_force_next_flush()")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with psycopg.connect(**args, autocommit=True) as observer:
                expected = observer.execute("SELECT blks_read, blks_hit FROM pg_stat_database WHERE datname = current_database()").fetchone()
            if sum(expected) > 0:
                break
            time.sleep(0.05)
        self.assertGreater(sum(expected), 0)
        result = report(str(self.socket_dir), self.port, "postgres", self.user)
        self.assertGreaterEqual(result["database_blocks_read"], expected[0])
        self.assertGreaterEqual(result["database_blocks_hit"], expected[1])
        self.assertEqual(result["database_block_hit_ratio"], block_hit_ratio(result["database_blocks_read"], result["database_blocks_hit"]))
        self.assertIsNone(block_hit_ratio(0, 0))
        self.assertEqual(block_hit_ratio(1, 0), 0.0)
        self.assertEqual(block_hit_ratio(0, 1), 1.0)

    def test_database_temporary_file_statistics_match_catalog(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args, autocommit=True) as conn:
            expected = conn.execute("SELECT temp_files, temp_bytes FROM pg_stat_database WHERE datname = current_database()").fetchone()
        result = report(str(self.socket_dir), self.port, "postgres", self.user)
        self.assertEqual((result["database_temp_files"], result["database_temp_bytes"]), expected)

    def test_database_checksum_failures_match_catalog(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args, autocommit=True) as conn:
            expected = conn.execute("SELECT checksum_failures FROM pg_stat_database WHERE datname = current_database()").fetchone()[0]
        self.assertEqual(report(str(self.socket_dir), self.port, "postgres", self.user)["database_checksum_failures"], expected)

    def test_database_recovery_conflicts_match_catalog(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args, autocommit=True) as conn:
            expected = conn.execute("SELECT conflicts FROM pg_stat_database WHERE datname = current_database()").fetchone()[0]
        self.assertEqual(report(str(self.socket_dir), self.port, "postgres", self.user)["database_recovery_conflicts"], expected)

    def test_database_deadlocks_match_catalog(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args, autocommit=True) as conn:
            expected = conn.execute("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()").fetchone()[0]
        self.assertEqual(report(str(self.socket_dir), self.port, "postgres", self.user)["database_deadlocks"], expected)

    def test_database_transaction_counts_match_catalog(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args) as transaction:
            transaction.execute("SELECT 1")
            transaction.rollback()
        with psycopg.connect(**args, autocommit=True) as conn:
            conn.execute("SELECT pg_stat_force_next_flush()")
            before = conn.execute("SELECT xact_commit, xact_rollback FROM pg_stat_database WHERE datname = current_database()").fetchone()
        result = report(str(self.socket_dir), self.port, "postgres", self.user)
        self.assertGreaterEqual(result["database_transactions_committed"], before[0])
        self.assertGreaterEqual(result["database_transactions_rolled_back"], before[1])

    def test_reports_database_statistics_reset_time(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args, autocommit=True) as conn:
            conn.execute("SELECT pg_stat_reset()")
            expected = conn.execute("SELECT stats_reset FROM pg_stat_database WHERE datname = current_database()").fetchone()[0]
        self.assertIsNotNone(expected)
        result = report(str(self.socket_dir), self.port, "postgres", self.user)
        self.assertEqual(result["stats_reset"], expected.isoformat())

    def test_slow_query_aggregate_and_unavailable_extension(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        self.assertIsNone(report(str(self.socket_dir), self.port, "postgres", self.user)["slow_query_groups_mean_1s"])
        with psycopg.connect(**args, autocommit=True) as conn:
            conn.execute("CREATE EXTENSION pg_stat_statements")
            try:
                conn.execute("SELECT pg_sleep(1.1), 'private-slow-query-example'")
                result = report(str(self.socket_dir), self.port, "postgres", self.user)
                self.assertGreaterEqual(result["slow_query_groups_mean_1s"], 1)
                self.assertNotIn("private-slow-query-example", json.dumps(result))
                self.assertNotIn("pg_sleep", json.dumps(result))
            finally:
                conn.execute("DROP EXTENSION pg_stat_statements")

    def test_z_extension_installed_but_not_preloaded(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args, autocommit=True) as conn:
            conn.execute("CREATE EXTENSION pg_stat_statements")
        subprocess.run([self.pg_ctl, "-D", str(self.data), "-l", str(self.root / "postgres.log"),
                        "-o", f"-F -k {self.socket_dir} -p {self.port} -c listen_addresses=''", "-w", "restart"],
                       check=True, stdout=subprocess.DEVNULL)
        result = report(str(self.socket_dir), self.port, "postgres", self.user)
        self.assertIsNone(result["slow_query_groups_mean_1s"])

    def test_reports_visible_transaction_age_without_query_text(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        empty = report(str(self.socket_dir), self.port, "postgres", self.user)
        self.assertEqual(empty["visible_open_transactions"], 0)
        self.assertIsNone(empty["oldest_visible_transaction_seconds"])
        self.assertEqual(empty["visible_long_transactions_60s"], 0)
        from unittest.mock import patch
        with patch("dbinsight.LONG_TRANSACTION_SECONDS", 0):
            self.assertEqual(report(str(self.socket_dir), self.port, "postgres", self.user)["visible_long_transactions_60s"], 0)
        with psycopg.connect(**args) as conn:
            conn.execute("SELECT 'sensitive-transaction-example'")
            result = report(str(self.socket_dir), self.port, "postgres", self.user)
            self.assertEqual(result["visible_open_transactions"], 1)
            self.assertEqual(result["visible_long_transactions_60s"], 0)
            conn.execute("SELECT pg_sleep(0.1)")
            with patch("dbinsight.LONG_TRANSACTION_SECONDS", 0):
                self.assertEqual(report(str(self.socket_dir), self.port, "postgres", self.user)["visible_long_transactions_60s"], 1)
            self.assertGreaterEqual(result["oldest_visible_transaction_seconds"], 0)
            self.assertNotIn("sensitive-transaction-example", json.dumps(result))

    def test_long_transaction_states(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args) as idle, psycopg.connect(**args) as active:
            idle.execute("SELECT 'private-idle'")
            worker = threading.Thread(target=lambda: active.execute("SELECT pg_sleep(3)"))
            worker.start()
            try:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    with patch("dbinsight.LONG_TRANSACTION_SECONDS", 0):
                        result = report(str(self.socket_dir), self.port, "postgres", self.user)
                    if result["visible_long_active_transactions_60s"] == 1:
                        break
                    time.sleep(0.05)
                self.assertEqual(result["visible_long_active_transactions_60s"], 1)
                self.assertEqual(result["visible_long_idle_transactions_60s"], 1)
                self.assertEqual(result["visible_long_transactions_60s"], 2)
                self.assertNotIn("private-idle", json.dumps(result))
            finally:
                worker.join()

    def test_aborted_state_duration(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args) as conn:
            with self.assertRaises(psycopg.errors.DivisionByZero):
                conn.execute("SELECT 1 / 0 /* private-aborted */")
            self.assertEqual(report(str(self.socket_dir), self.port, "postgres", self.user)["visible_aborted_state_sessions_60s"], 0)
            with patch("dbinsight.ABORTED_STATE_SECONDS", 0):
                result = report(str(self.socket_dir), self.port, "postgres", self.user)
            self.assertEqual(result["visible_aborted_state_sessions_60s"], 1)
            self.assertNotIn("private-aborted", json.dumps(result))
            conn.rollback()

        with psycopg.connect(**args) as observer:
            fixture = """WITH pg_stat_activity(datname, backend_type, pid, state, state_change) AS (
                VALUES (current_database(), 'client backend', pg_backend_pid(), 'idle in transaction (aborted)', now() - interval '120 seconds'),
                       (current_database(), 'client backend', pg_backend_pid() + 1, 'idle in transaction (aborted)', NULL::timestamptz),
                       (current_database(), 'client backend', pg_backend_pid() + 2, 'idle in transaction (aborted)', now() - interval '59 seconds'),
                       (current_database(), 'client backend', pg_backend_pid() + 3, 'idle in transaction (aborted)', now() - interval '61 seconds')
            ) """
            self.assertEqual(observer.execute(fixture + ABORTED_STATE_QUERY, (60,)).fetchone()[0], 1)

    def test_estimated_live_and_dead_rows_match_catalog(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args, autocommit=True) as setup:
            setup.execute("CREATE TABLE row_estimate_proof (value integer) WITH (autovacuum_enabled = false)")
            try:
                with psycopg.connect(**args, autocommit=True) as writer:
                    writer.execute("INSERT INTO row_estimate_proof SELECT generate_series(1, 100)")
                    writer.execute("DELETE FROM row_estimate_proof WHERE value <= 20")
                    writer.execute("SELECT pg_stat_force_next_flush()")
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    setup.execute("SELECT pg_stat_clear_snapshot()")
                    stats = setup.execute("SELECT n_live_tup, n_dead_tup FROM pg_stat_user_tables WHERE relname = 'row_estimate_proof'").fetchone()
                    if stats and stats[0] >= 80 and stats[1] >= 20:
                        break
                    time.sleep(0.05)
                self.assertGreaterEqual(stats[0], 80)
                self.assertGreaterEqual(stats[1], 20)
                expected = setup.execute("SELECT COALESCE(sum(n_live_tup), 0), COALESCE(sum(n_dead_tup), 0) FROM pg_stat_user_tables").fetchone()
                result = report(str(self.socket_dir), self.port, "postgres", self.user)
                self.assertEqual((result["estimated_live_rows"], result["estimated_dead_rows"]), expected)
            finally:
                setup.execute("DROP TABLE row_estimate_proof")

    def test_index_sizes_match_catalog(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args) as conn:
            conn.execute("CREATE TABLE index_fixture (value integer)")
            conn.execute("CREATE INDEX index_fixture_value ON index_fixture (value)")
            conn.commit()
            expected = conn.execute("SELECT count(*), COALESCE(sum(pg_relation_size(indexrelid)), 0) FROM pg_stat_user_indexes").fetchone()
            result = report(str(self.socket_dir), self.port, "postgres", self.user)
            self.assertEqual((result["user_indexes"], result["total_index_bytes"]), expected)
            expected_stats = conn.execute("SELECT COALESCE(sum(idx_scan), 0), COALESCE(sum(idx_tup_read), 0), COALESCE(sum(idx_tup_fetch), 0) FROM pg_stat_user_indexes").fetchone()
            self.assertEqual((result["user_index_scans"], result["user_index_entries_read"],
                              result["user_index_rows_fetched"]), expected_stats)

    def test_nonzero_index_statistics_after_targeted_scan(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args, autocommit=True) as setup:
            setup.execute("CREATE TABLE scan_proof (value integer, payload text)")
            setup.execute("INSERT INTO scan_proof SELECT n, 'synthetic' FROM generate_series(1, 100) n")
            setup.execute("CREATE INDEX scan_proof_idx ON scan_proof (value)")
            try:
                baseline = report(str(self.socket_dir), self.port, "postgres", self.user)
                with psycopg.connect(**args, autocommit=True) as reader:
                    reader.execute("SET enable_seqscan = off")
                    self.assertEqual(reader.execute("SELECT payload FROM scan_proof WHERE value = 42").fetchone(), ("synthetic",))
                    reader.execute("SELECT pg_stat_force_next_flush()")
                deadline = time.monotonic() + 5
                observed = None
                while time.monotonic() < deadline:
                    setup.execute("SELECT pg_stat_clear_snapshot()")
                    observed = setup.execute("SELECT idx_scan, idx_tup_read, idx_tup_fetch FROM pg_stat_user_indexes WHERE indexrelname = 'scan_proof_idx'").fetchone()
                    if observed and all(value > 0 for value in observed):
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(observed)
                self.assertTrue(all(value > 0 for value in observed), observed)
                result = report(str(self.socket_dir), self.port, "postgres", self.user)
                for field, count in zip(("user_index_scans", "user_index_entries_read", "user_index_rows_fetched"), observed):
                    self.assertGreaterEqual(result[field], baseline[field] + count)
            finally:
                setup.execute("DROP TABLE scan_proof")

    def test_reports_granted_and_waiting_database_locks(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        baseline = report(str(self.socket_dir), self.port, "postgres", self.user)
        self.assertEqual(baseline["blocked_client_sessions"], 0)
        with psycopg.connect(**args) as conn:
            conn.execute("SELECT pg_advisory_lock(1234567)")
            locked = report(str(self.socket_dir), self.port, "postgres", self.user)
            self.assertGreaterEqual(locked["granted_database_locks"], baseline["granted_database_locks"] + 1)
            self.assertEqual(locked["waiting_database_locks"], 0)
            def wait_for_lock():
                with psycopg.connect(**args) as waiter:
                    waiter.execute("SET statement_timeout = '5s'")
                    waiter.execute("SELECT pg_advisory_lock(1234567)")

            thread = threading.Thread(target=wait_for_lock, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    observed = report(str(self.socket_dir), self.port, "postgres", self.user)
                    if observed["waiting_database_locks"]:
                        break
                    time.sleep(0.05)
                self.assertEqual(observed["waiting_database_locks"], 1)
                self.assertEqual(observed["blocked_client_sessions"], 1)
                self.assertNotIn("1234567", json.dumps(observed))
            finally:
                conn.execute("SELECT pg_advisory_unlock(1234567)")
                thread.join(timeout=6)
            self.assertFalse(thread.is_alive())
            self.assertEqual(report(str(self.socket_dir), self.port, "postgres", self.user)["blocked_client_sessions"], 0)

    def test_counts_client_connections_in_current_database(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args) as conn:
            expected = conn.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND backend_type = 'client backend'").fetchone()[0]
            result = report(str(self.socket_dir), self.port, "postgres", self.user)
            # The report opens one additional connection while collecting its snapshot.
            self.assertEqual(result["client_connections"], expected + 1)

    def test_client_session_states_exclude_report(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        empty = report(str(self.socket_dir), self.port, "postgres", self.user)
        self.assertEqual((empty["active_client_sessions"], empty["inactive_client_sessions"],
                          empty["unknown_client_sessions"]), (0, 0, 0))
        self.assertEqual(empty["unclassified_database_sessions"], 0)
        with psycopg.connect(**args) as idle, psycopg.connect(**args) as active:
            idle.execute("SELECT 'private-session'")
            worker = threading.Thread(target=lambda: active.execute("SELECT pg_sleep(3)"))
            worker.start()
            try:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    result = report(str(self.socket_dir), self.port, "postgres", self.user)
                    if result["active_client_sessions"] == 1:
                        break
                    time.sleep(0.05)
                self.assertEqual(result["active_client_sessions"], 1)
                self.assertEqual(result["inactive_client_sessions"], 1)
                self.assertEqual(result["unknown_client_sessions"], 0)
                self.assertEqual(result["client_connections"], 3)
                self.assertNotIn("private-session", json.dumps(result))
            finally:
                worker.join()

    def test_unknown_client_state_with_restricted_role(self):
        args = dict(host=str(self.socket_dir), port=self.port, dbname="postgres", user=self.user)
        with psycopg.connect(**args, autocommit=True) as admin:
            admin.execute("CREATE ROLE dbinsight_limited LOGIN")
            try:
                normal = report(str(self.socket_dir), self.port, "postgres", self.user)
                result = report(str(self.socket_dir), self.port, "postgres", "dbinsight_limited")
                comparison = compare_reports(normal, result)
                self.assertEqual(comparison["client_connections"], {"status": "visibility_unverified", "change": None})
                self.assertEqual(comparison["inactive_client_sessions"], {"status": "visibility_unverified", "change": None})
                self.assertGreaterEqual(result["unclassified_database_sessions"], 1)
                self.assertEqual(result["unknown_client_sessions"], 0)
                self.assertEqual(result["active_client_sessions"], 0)
                self.assertEqual(result["inactive_client_sessions"], 0)
            finally:
                admin.execute("DROP ROLE dbinsight_limited")

    def test_rejects_connection_overrides(self):
        with self.assertRaises(ValueError):
            report(str(self.socket_dir), self.port, "host=example.com dbname=x", self.user)
        with self.assertRaises(ValueError):
            report(str(self.socket_dir) + ",example.com", self.port, "postgres", self.user)
        with patch.dict(os.environ, {"PGHOSTADDR": "127.0.0.1"}):
            with self.assertRaises(ValueError):
                report(str(self.socket_dir), self.port, "postgres", self.user)


class ChecksumConfigurationTest(unittest.TestCase):
    def test_checksum_disabled_and_enabled(self):
        bindir = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
        user = getpass.getuser()
        with tempfile.TemporaryDirectory(prefix=".dbinsight-checksum-", dir=".") as directory, \
             tempfile.TemporaryDirectory(prefix="dbi-checksum-", dir="/tmp") as socket_dir:
            data = Path(directory).resolve() / "data"
            log = Path(directory).resolve() / "postgres.log"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            subprocess.run([str(bindir / "initdb"), "--data-checksums", "-D", str(data), "-A", "trust", "-U", user],
                           check=True, stdout=subprocess.DEVNULL)
            for enabled in (False, True):
                subprocess.run([str(bindir / "pg_checksums"), "--enable" if enabled else "--disable",
                                "-D", str(data)], check=True, stdout=subprocess.DEVNULL)
                subprocess.run([str(bindir / "pg_ctl"), "-D", str(data), "-l", str(log), "-o",
                                f"-F -k {socket_dir} -p {port} -c listen_addresses=''", "-w", "start"],
                               check=True, stdout=subprocess.DEVNULL)
                try:
                    result = report(socket_dir, port, "postgres", user)
                    self.assertEqual(result["database_checksum_failures"], 0 if enabled else None)
                finally:
                    subprocess.run([str(bindir / "pg_ctl"), "-D", str(data), "-m", "fast", "-w", "stop"],
                                   check=True, stdout=subprocess.DEVNULL)
