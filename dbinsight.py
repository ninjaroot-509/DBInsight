"""Generate an aggregate report from a local PostgreSQL server."""
import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path

import psycopg
from psycopg import sql


LONG_TRANSACTION_SECONDS = 60
ABORTED_STATE_SECONDS = 60
ABORTED_STATE_QUERY = """
    SELECT count(*) FROM pg_stat_activity
    WHERE datname = current_database() AND backend_type = 'client backend'
      AND pid <> pg_backend_pid() AND state = 'idle in transaction (aborted)'
      AND state_change IS NOT NULL
      AND clock_timestamp() - state_change >= %s * interval '1 second'
"""
SCAN_NODE_TYPES = {"Seq Scan": "seq_scan", "Index Scan": "index_scan",
                   "Index Only Scan": "index_only_scan", "Bitmap Heap Scan": "bitmap_heap_scan",
                   "Bitmap Index Scan": "bitmap_index_scan"}

REPORT_COUNTERS = ("sequential_scans", "index_scans", "user_index_scans",
                   "user_index_entries_read", "user_index_rows_fetched",
                   "database_blocks_read", "database_blocks_hit", "database_temp_files", "database_temp_bytes",
                   "database_deadlocks", "database_recovery_conflicts", "database_checksum_failures", "database_transactions_committed", "database_transactions_rolled_back")
REPORT_GAUGES = ("user_tables", "total_relation_bytes", "estimated_live_rows", "estimated_dead_rows", "client_connections",
                 "granted_database_locks", "waiting_database_locks", "blocked_client_sessions", "user_indexes",
                 "active_client_sessions", "inactive_client_sessions", "unknown_client_sessions",
                 "unclassified_database_sessions",
                 "total_index_bytes", "visible_open_transactions",
                 "oldest_visible_transaction_seconds", "slow_query_groups_mean_1s",
                 "visible_long_transactions_60s", "visible_long_active_transactions_60s",
                 "visible_long_idle_transactions_60s", "visible_aborted_state_sessions_60s")


VISIBILITY_DEPENDENT = frozenset(("client_connections", "active_client_sessions",
    "inactive_client_sessions", "unknown_client_sessions", "unclassified_database_sessions",
    "blocked_client_sessions", "visible_open_transactions", "oldest_visible_transaction_seconds",
    "visible_long_transactions_60s", "visible_long_active_transactions_60s",
    "visible_long_idle_transactions_60s", "visible_aborted_state_sessions_60s"))


def compare_reports(before: object, after: object) -> dict:
    """Compare known aggregate fields without copying other report content."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError("invalid report")
    resets = []
    for document in (before, after):
        value = document.get("stats_reset")
        if value is not None:
            if not isinstance(value, str):
                raise ValueError("invalid report")
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                raise ValueError("invalid report") from None
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("invalid report")
        resets.append(value)
    reset_changed = all(value is not None for value in resets) and resets[0] != resets[1]
    result = {}
    for key in REPORT_COUNTERS + REPORT_GAUGES:
        previous, current = before.get(key), after.get(key)
        for value in (previous, current):
            if value is not None and (type(value) not in (int, float) or value < 0
                                      or (type(value) is float and not math.isfinite(value))
                                      or (key != "oldest_visible_transaction_seconds" and type(value) is not int)):
                raise ValueError("invalid report")
        if previous is None or current is None:
            result[key] = {"status": "missing", "change": None}
        elif key in VISIBILITY_DEPENDENT:
            result[key] = {"status": "visibility_unverified", "change": None}
        elif key in REPORT_COUNTERS and (current < previous or reset_changed):
            result[key] = {"status": "reset_or_changed", "change": None}
        else:
            try:
                change = current - previous
            except OverflowError:
                raise ValueError("invalid report") from None
            status = "continuity_unverified" if key in REPORT_COUNTERS else "ok"
            result[key] = {"status": status, "change": change}
    ratios = (before.get("database_block_hit_ratio"), after.get("database_block_hit_ratio"))
    for value in ratios:
        if value is not None and (type(value) not in (int, float) or not 0 <= value <= 1
                                  or (type(value) is float and not math.isfinite(value))):
            raise ValueError("invalid report")
    result["database_block_hit_ratio"] = {
        "status": "missing" if any(value is None for value in ratios) else "cumulative_ratio_unverified",
        "change": None,
    }
    return result


def compare_main() -> None:
    parser = argparse.ArgumentParser(description="Compare two existing aggregate report JSON files offline.")
    parser.add_argument("before")
    parser.add_argument("after")
    args = parser.parse_args()
    try:
        documents = []
        for path in (args.before, args.after):
            with open(path, "rb") as source:
                data = source.read(5_000_001)
            if len(data) > 5_000_000:
                raise ValueError("invalid report")
            documents.append(json.loads(data))
        result = compare_reports(*documents)
    except (OSError, UnicodeError, ValueError, RecursionError):
        parser.exit(2, "Unable to read valid report JSON files.\n")
    print(json.dumps(result, indent=2))


def summarize_plan(document: object) -> dict:
    """Summarize an existing EXPLAIN JSON document without returning plan text."""
    if not isinstance(document, list) or len(document) != 1 or not isinstance(document[0], dict):
        raise ValueError("invalid EXPLAIN JSON")
    root = document[0].get("Plan")
    if not isinstance(root, dict):
        raise ValueError("invalid EXPLAIN JSON")
    stack = [(root, 1)]
    nodes = 0
    depth = 0
    scan_counts = {name: 0 for name in SCAN_NODE_TYPES.values()}
    scan_counts["other"] = 0
    disk_sorts = 0
    disk_sort_kb = 0
    sort_types_complete = True
    disk_sizes_complete = True
    while stack:
        node, level = stack.pop()
        if not isinstance(node, dict) or level > 100 or nodes >= 10000:
            raise ValueError("invalid EXPLAIN JSON")
        nodes += 1
        node_type = node.get("Node Type")
        if node_type == "Sort":
            space_type = node.get("Sort Space Type")
            space_used = node.get("Sort Space Used")
            if space_type is not None and not isinstance(space_type, str):
                raise ValueError("invalid EXPLAIN JSON")
            if space_used is not None and (type(space_used) is not int or space_used < 0):
                raise ValueError("invalid EXPLAIN JSON")
            if space_type == "Disk":
                disk_sorts += 1
                if space_used is None:
                    disk_sizes_complete = False
                else:
                    disk_sort_kb += space_used
            elif space_type != "Memory":
                sort_types_complete = False
        category = SCAN_NODE_TYPES.get(node_type, "other") if isinstance(node_type, str) else "other"
        scan_counts[category] += 1
        depth = max(depth, level)
        children = node.get("Plans", [])
        if not isinstance(children, list):
            raise ValueError("invalid EXPLAIN JSON")
        stack.extend((child, level + 1) for child in children)
    metrics = {}
    for key, label in (("Total Cost", "estimated_total_cost"), ("Plan Rows", "estimated_rows")):
        value = root.get(key)
        if value is not None and (type(value) not in (int, float) or value < 0
                                  or (type(value) is float and not math.isfinite(value))
                                  or (key == "Plan Rows" and type(value) is not int)):
            raise ValueError("invalid EXPLAIN JSON")
        metrics[label] = value
    return {"plan_nodes": nodes, "max_depth": depth, "scan_counts": scan_counts,
            "disk_sort_nodes": disk_sorts if sort_types_complete else None,
            "disk_sort_space_kb": disk_sort_kb if sort_types_complete and disk_sizes_complete else None,
            **metrics}


def compare_plan_summaries(before: object, after: object) -> dict:
    """Compare only fixed numeric summary fields; never copy arbitrary input."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError("invalid plan summary")

    def difference(first, second, integer):
        for value in (first, second):
            if value is not None and (type(value) not in (int, float) or value < 0
                    or (type(value) is float and not math.isfinite(value))
                    or (integer and type(value) is not int)):
                raise ValueError("invalid plan summary")
        if first is None or second is None:
            return {"status": "missing", "change": None}
        try:
            delta = second - first
        except OverflowError:
            raise ValueError("invalid plan summary") from None
        return {"status": "ok", "change": delta}

    result = {key: difference(before.get(key), after.get(key), key != "estimated_total_cost")
              for key in ("estimated_total_cost", "estimated_rows", "plan_nodes", "max_depth",
                          "disk_sort_nodes", "disk_sort_space_kb")}
    scan_documents = []
    for document in (before, after):
        scans = document.get("scan_counts")
        if scans is not None and not isinstance(scans, dict):
            raise ValueError("invalid plan summary")
        scan_documents.append(scans or {})
    result["scan_counts"] = {key: difference(scan_documents[0].get(key), scan_documents[1].get(key), True)
                             for key in (*SCAN_NODE_TYPES.values(), "other")}
    return result


def compare_plans_main() -> None:
    parser = argparse.ArgumentParser(description="Compare two offline EXPLAIN summaries.")
    parser.add_argument("before")
    parser.add_argument("after")
    args = parser.parse_args()
    try:
        documents = []
        for path in (args.before, args.after):
            with open(path, "rb") as source:
                data = source.read(5_000_001)
            if len(data) > 5_000_000:
                raise ValueError("invalid plan summary")
            documents.append(json.loads(data))
        result = compare_plan_summaries(*documents)
    except (OSError, UnicodeError, ValueError, RecursionError):
        parser.exit(2, "Unable to read valid plan summary JSON files.\n")
    print(json.dumps(result, indent=2))


def plan_main() -> None:
    parser = argparse.ArgumentParser(description="Summarize an existing local EXPLAIN JSON file; no SQL is executed.")
    parser.add_argument("plan_file")
    args = parser.parse_args()
    try:
        with open(args.plan_file, "rb") as source:
            data = source.read(5_000_001)
        if len(data) > 5_000_000:
            raise ValueError("invalid EXPLAIN JSON")
        summary = summarize_plan(json.loads(data))
    except (OSError, UnicodeError, ValueError, RecursionError):
        parser.exit(2, "Unable to read a valid EXPLAIN JSON file.\n")
    print(json.dumps(summary, indent=2))


def block_hit_ratio(read: int, hit: int) -> float | None:
    """Return the observed shared-buffer hit fraction, or None without observations."""
    return hit / (read + hit) if read + hit else None


def report(socket_dir: str, port: int, dbname: str, user: str) -> dict:
    """Read catalog statistics without exposing SQL text or table contents."""
    if not Path(socket_dir).is_absolute() or "," in socket_dir:
        raise ValueError("socket directory must be a single absolute path")
    if "=" in dbname or dbname.startswith(("postgres://", "postgresql://")):
        raise ValueError("database must be a name, not a connection string")
    if os.environ.get("PGHOSTADDR") or os.environ.get("PGSERVICE"):
        raise ValueError("PGHOSTADDR and PGSERVICE must be unset")
    with psycopg.connect(host=socket_dir, port=port, dbname=dbname, user=user,
                         connect_timeout=5) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("""
                SELECT count(*), COALESCE(sum(pg_total_relation_size(relid)), 0),
                       COALESCE(sum(seq_scan), 0), COALESCE(sum(idx_scan), 0),
                       COALESCE(sum(n_live_tup), 0), COALESCE(sum(n_dead_tup), 0)
                FROM pg_stat_user_tables
            """)
            tables, size_bytes, sequential_scans, index_scans, live_rows, dead_rows = cursor.fetchone()
            cursor.execute("""
                SELECT count(*) FROM pg_stat_activity
                WHERE datid = (SELECT oid FROM pg_database WHERE datname = current_database())
                  AND backend_type = 'client backend'
            """)
            connections = cursor.fetchone()[0]
            cursor.execute("""
                SELECT count(*) FILTER (WHERE backend_type = 'client backend' AND state = 'active'),
                       count(*) FILTER (WHERE backend_type = 'client backend' AND state IS NOT NULL AND state <> 'active'),
                       count(*) FILTER (WHERE backend_type = 'client backend' AND state IS NULL),
                       count(*) FILTER (WHERE backend_type IS NULL)
                FROM pg_stat_activity
                WHERE datname = current_database() AND pid <> pg_backend_pid()
            """)
            active_clients, inactive_clients, unknown_clients, unclassified_sessions = cursor.fetchone()
            cursor.execute("""
                SELECT count(*) FROM pg_stat_activity
                WHERE datname = current_database() AND backend_type = 'client backend'
                  AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()
            """)
            blocked_sessions = cursor.fetchone()[0]
            cursor.execute(ABORTED_STATE_QUERY, (ABORTED_STATE_SECONDS,))
            aborted_state_sessions = cursor.fetchone()[0]
            cursor.execute("""
                SELECT count(*) FILTER (WHERE granted),
                       count(*) FILTER (WHERE NOT granted)
                FROM pg_locks
                WHERE database = (SELECT oid FROM pg_database WHERE datname = current_database())
            """)
            granted_locks, waiting_locks = cursor.fetchone()
            cursor.execute("""
                SELECT count(*), COALESCE(sum(pg_relation_size(indexrelid)), 0),
                       COALESCE(sum(idx_scan), 0), COALESCE(sum(idx_tup_read), 0),
                       COALESCE(sum(idx_tup_fetch), 0)
                FROM pg_stat_user_indexes
            """)
            indexes, index_bytes, index_scans_total, index_entries, index_rows = cursor.fetchone()
            cursor.execute("SELECT stats_reset, blks_read, blks_hit, temp_files, temp_bytes, deadlocks, conflicts, checksum_failures, xact_commit, xact_rollback FROM pg_stat_database WHERE datname = current_database()")
            reset_at, blocks_read, blocks_hit, temp_files, temp_bytes, deadlocks, conflicts, checksum_failures, commits, rollbacks = cursor.fetchone()
            cursor.execute("""
                SELECT count(*), max(extract(epoch FROM (clock_timestamp() - xact_start))),
                       count(*) FILTER (WHERE age >= %s * interval '1 second'),
                       count(*) FILTER (WHERE age >= %s * interval '1 second' AND state = 'active'),
                       count(*) FILTER (WHERE age >= %s * interval '1 second' AND state = 'idle in transaction')
                FROM (SELECT datname, backend_type, pid, xact_start, state,
                             clock_timestamp() - xact_start AS age
                      FROM pg_stat_activity) activity
                WHERE datname = current_database() AND backend_type = 'client backend'
                  AND pid <> pg_backend_pid() AND xact_start IS NOT NULL
            """, (LONG_TRANSACTION_SECONDS,) * 3)
            transactions, oldest_transaction_seconds, long_transactions, long_active, long_idle = cursor.fetchone()
            cursor.execute("""
                SELECT n.nspname FROM pg_extension e
                JOIN pg_namespace n ON n.oid = e.extnamespace
                WHERE e.extname = 'pg_stat_statements'
            """)
            extension = cursor.fetchone()
            slow_query_groups = None
            if extension:
                try:
                    with connection.transaction():
                        cursor.execute(sql.SQL("""
                            SELECT count(*) FROM {}.pg_stat_statements(false)
                            WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
                              AND calls > 0 AND mean_exec_time >= 1000
                        """).format(sql.Identifier(extension[0])))
                        slow_query_groups = cursor.fetchone()[0]
                except psycopg.errors.ObjectNotInPrerequisiteState:
                    pass
    return {"user_tables": tables, "total_relation_bytes": int(size_bytes),
            "estimated_live_rows": int(live_rows), "estimated_dead_rows": int(dead_rows),
            "sequential_scans": int(sequential_scans), "index_scans": int(index_scans),
            "client_connections": connections, "active_client_sessions": active_clients,
            "inactive_client_sessions": inactive_clients, "unknown_client_sessions": unknown_clients,
            "unclassified_database_sessions": unclassified_sessions,
            "granted_database_locks": granted_locks,
            "waiting_database_locks": waiting_locks, "blocked_client_sessions": blocked_sessions,
            "visible_aborted_state_sessions_60s": aborted_state_sessions,
            "user_indexes": indexes,
            "total_index_bytes": int(index_bytes), "user_index_scans": int(index_scans_total),
            "user_index_entries_read": int(index_entries), "user_index_rows_fetched": int(index_rows),
            "visible_open_transactions": transactions,
            "oldest_visible_transaction_seconds": (float(oldest_transaction_seconds)
                if oldest_transaction_seconds is not None else None),
            "visible_long_transactions_60s": long_transactions,
            "visible_long_active_transactions_60s": long_active,
            "visible_long_idle_transactions_60s": long_idle,
            "slow_query_groups_mean_1s": slow_query_groups,
            "database_blocks_read": blocks_read, "database_blocks_hit": blocks_hit,
            "database_temp_files": temp_files, "database_temp_bytes": temp_bytes,
            "database_deadlocks": deadlocks, "database_recovery_conflicts": conflicts, "database_checksum_failures": checksum_failures,
            "database_transactions_committed": commits, "database_transactions_rolled_back": rollbacks,
            "database_block_hit_ratio": block_hit_ratio(blocks_read, blocks_hit),
            "stats_reset": reset_at.isoformat() if reset_at is not None else None}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket-dir", required=True, help="absolute local Unix socket directory")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--database", required=True)
    parser.add_argument("--user", required=True)
    args = parser.parse_args()
    print(json.dumps(report(args.socket_dir, args.port, args.database, args.user), indent=2))


if __name__ == "__main__":
    main()
