"""Generate an aggregate report from a local PostgreSQL server."""
import argparse
import json
import os
from pathlib import Path

import psycopg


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
                       COALESCE(sum(seq_scan), 0), COALESCE(sum(idx_scan), 0)
                FROM pg_stat_user_tables
            """)
            tables, size_bytes, sequential_scans, index_scans = cursor.fetchone()
            cursor.execute("""
                SELECT count(*) FROM pg_stat_activity
                WHERE datid = (SELECT oid FROM pg_database WHERE datname = current_database())
                  AND backend_type = 'client backend'
            """)
            connections = cursor.fetchone()[0]
            cursor.execute("""
                SELECT count(*) FILTER (WHERE granted),
                       count(*) FILTER (WHERE NOT granted)
                FROM pg_locks
                WHERE database = (SELECT oid FROM pg_database WHERE datname = current_database())
            """)
            granted_locks, waiting_locks = cursor.fetchone()
            cursor.execute("""
                SELECT count(*), COALESCE(sum(pg_relation_size(indexrelid)), 0)
                FROM pg_stat_user_indexes
            """)
            indexes, index_bytes = cursor.fetchone()
            cursor.execute("""
                SELECT count(*), max(extract(epoch FROM (clock_timestamp() - xact_start)))
                FROM pg_stat_activity
                WHERE datname = current_database() AND backend_type = 'client backend'
                  AND pid <> pg_backend_pid() AND xact_start IS NOT NULL
            """)
            transactions, oldest_transaction_seconds = cursor.fetchone()
    return {"user_tables": tables, "total_relation_bytes": int(size_bytes),
            "sequential_scans": int(sequential_scans), "index_scans": int(index_scans),
            "client_connections": connections, "granted_database_locks": granted_locks,
            "waiting_database_locks": waiting_locks, "user_indexes": indexes,
            "total_index_bytes": int(index_bytes), "visible_open_transactions": transactions,
            "oldest_visible_transaction_seconds": (float(oldest_transaction_seconds)
                if oldest_transaction_seconds is not None else None)}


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
