"""Optional physical maintenance after deletion; never deletes business rows.

The caller holds the collector lease. Deletion success is independent of this
best-effort maintenance. A DELETE normally makes internal pages reusable; it
does not establish that database files have shrunk on the operating system.
SQLite VACUUM rebuilds the entire shared database, including unrelated tables;
it is not table-local and is considered only in the Sunday maintenance window.
"""
from __future__ import annotations

from datetime import datetime
import os
import sqlite3
import time

from core.db_connection import get_connection

from .service import TZ

ALLOWED_TABLES = frozenset({
    "kaipanla_snapshots", "kaipanla_evidence", "kaipanla_ingestion",
    "kaipanla_full_market_tasks", "kaipanla_full_market_runs", "kaipanla_full_market_circuits",
})
MIN_FREE_RATIO = 0.20
SQLITE_BUSY_TIMEOUT_MS = 250
MYSQL_MAINTENANCE_TIMEOUT = 600


def _cell(row, key, index=0):
    if row is None:
        return None
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return row[index]


def _sqlite_stats(conn):
    pages = int(_cell(conn.execute("PRAGMA page_count").fetchone(), "page_count"))
    free = int(_cell(conn.execute("PRAGMA freelist_count").fetchone(), "freelist_count"))
    size = int(_cell(conn.execute("PRAGMA page_size").fetchone(), "page_size"))
    return {"page_count": pages, "freelist_count": free, "page_size": size,
            "free_ratio": free / pages if pages else 0}


def _file_sizes(path):
    # Actual file lengths, not estimated bytes derived from free-page counts.
    result = {}
    for key, filename in (("main", path), ("wal", path + "-wal")):
        try:
            result[key] = os.stat(filename).st_size
        except FileNotFoundError:
            result[key] = 0
        except OSError:
            return None
    return result


def _close_safely(conn, result):
    try:
        conn.close()
    except Exception as exc:
        result.update(status="error", reason_code="maintenance_connection_close_failed", error_type=type(exc).__name__)


def _sqlite_reclaim(conn, result, eligible, renew_lease):
    raw = getattr(conn, "_conn", conn)
    stats = _sqlite_stats(conn)
    result.update(backend="sqlite", maintenance_scope="entire_shared_database",
                  sqlite_before=stats, internal_space_reusable=stats["freelist_count"] > 0)
    result["per_table"] = [{"table": table, "metric_scope": "entire_shared_database", "status": "not_run"}
                           for table in result["eligible_tables"]]
    if not eligible:
        return result
    if stats["free_ratio"] < MIN_FREE_RATIO:
        result.update(status="skipped", reason_code="fragmentation_below_threshold")
        return result
    if raw.in_transaction:
        result.update(status="maintenance_required", reason_code="sqlite_active_transaction")
        return result
    row = next((row for row in conn.execute("PRAGMA database_list").fetchall() if _cell(row, "name", 1) == "main"), None)
    path = str(_cell(row, "file", 2) or "") if row is not None else ""
    if not path:
        result.update(status="skipped", reason_code="sqlite_memory_database")
        return result
    if renew_lease is not None and not renew_lease():
        result.update(status="skipped", reason_code="collector_lease_lost")
        return result
    before = _file_sizes(path)
    conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
    try:
        checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        busy = int(_cell(checkpoint, "busy", 0))
        result["checkpoint_before_busy"] = bool(busy)
        if busy:
            result.update(status="skipped", reason_code="sqlite_busy")
            return result
        if renew_lease is not None and not renew_lease():
            result.update(status="skipped", reason_code="collector_lease_lost")
            return result
        # VACUUM cannot run in a transaction, and rebuilds the whole shared DB.
        conn.execute("VACUUM")
        result["maintenance_completed"] = True
        checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        post_busy = bool(int(_cell(checkpoint, "busy", 0)))
        result["checkpoint_after_busy"] = post_busy
        result["sqlite_after"] = _sqlite_stats(conn)
        result["internal_space_reusable"] = result["sqlite_after"]["freelist_count"] > 0
        after = _file_sizes(path)
        result["measured_file_bytes"] = {"before": before, "after": after}
        reclaimed = before is not None and after is not None and sum(after.values()) < sum(before.values())
        result.update(status="maintenance_required" if post_busy else "reclaimed" if reclaimed else "completed",
                      reason_code="sqlite_post_checkpoint_busy" if post_busy else None,
                      os_reclaimed=reclaimed,
                      os_reclaim_verification="database_and_wal_file_lengths" if reclaimed else "not_verified")
        for item in result["per_table"]:
            item["status"] = "shared_database_rebuilt"
        return result
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
            result.update(status="skipped", reason_code="sqlite_busy")
            return result
        raise


def _mysql_stats(conn, tables):
    database = _cell(conn.execute("SELECT DATABASE() AS db_name").fetchone(), "db_name")
    if not isinstance(database, str) or not database:
        return None, []
    reports = []
    for table in tables:
        row = conn.execute("""SELECT DATA_FREE AS data_free, DATA_LENGTH AS data_length,
            INDEX_LENGTH AS index_length FROM information_schema.TABLES
            WHERE TABLE_SCHEMA=? AND TABLE_NAME=?""", (database, table)).fetchone()
        if row is None:
            reports.append({"table": table, "status": "missing", "free_ratio": None})
            continue
        free = max(0, int(_cell(row, "data_free") or 0))
        size = max(0, int(_cell(row, "data_length", 1) or 0)) + max(0, int(_cell(row, "index_length", 2) or 0))
        reports.append({"table": table, "status": "not_run", "data_free": free,
                        "data_length_and_index": size, "free_ratio": free / size if size else None})
    return database, reports


def _mysql_reclaim(store, result, eligible, database, renew_lease):
    # Only the standard factory guarantees an independent lease with the named
    # timeouts. Never reconstruct or log credentials from an existing connection.
    if not eligible:
        return result
    candidates = [item for item in result["per_table"] if item.get("free_ratio") is not None
                  and item["free_ratio"] >= MIN_FREE_RATIO]
    if not candidates:
        result.update(status="skipped", reason_code="fragmentation_below_threshold")
        return result
    if store.connection is not get_connection:
        result.update(status="maintenance_required", reason_code="independent_mysql_connection_unverified")
        return result
    if not database:
        result.update(status="maintenance_required", reason_code="mysql_database_unverified")
        return result
    qualified_database = "`" + database.replace("`", "``") + "`"
    optimized = 0
    for item in candidates:
        conn = None
        try:
            conn = get_connection(read_timeout=MYSQL_MAINTENANCE_TIMEOUT, write_timeout=MYSQL_MAINTENANCE_TIMEOUT)
            current = _cell(conn.execute("SELECT DATABASE() AS db_name").fetchone(), "db_name")
            if current != database:
                item.update(status="maintenance_required", reason_code="mysql_database_mismatch")
                result.update(status="maintenance_required", reason_code="mysql_database_mismatch")
                return result
            if renew_lease is not None and not renew_lease():
                item.update(status="skipped", reason_code="collector_lease_lost")
                result.update(status="skipped", reason_code="collector_lease_lost")
                return result
            rows = conn.execute(f"OPTIMIZE TABLE {qualified_database}.`{item['table']}`").fetchall()
            success = any(str(_cell(row, "Msg_type", 2)).lower() == "status"
                          and str(_cell(row, "Msg_text", 3)).upper() == "OK" for row in rows)
            if not success:
                item.update(status="error", reason_code="mysql_optimize_not_confirmed")
                result.update(status="error", reason_code="mysql_optimize_not_confirmed")
                return result
            item["status"] = "optimize_succeeded"
            optimized += 1
            result["maintenance_completed"] = True
        except Exception as exc:
            item.update(status="error", reason_code="mysql_maintenance_failed", error_type=type(exc).__name__)
            result.update(status="error", reason_code="mysql_maintenance_failed")
            return result
        finally:
            if conn is not None:
                _close_safely(conn, result)
        if result["status"] == "error":
            return result
    result.update(status="completed", reason_code="server_file_reclaim_not_verified", maintenance_completed=bool(optimized))
    # A successful OPTIMIZE is not independent proof of OS-visible file shrink,
    # especially with shared InnoDB tablespaces. Do not invent reclaimed bytes.
    return result


def reclaim_space(store, *, apply=False, now=None, deleted_tables=(), maintenance_tables=(), renew_lease=None):
    """Best-effort weekly physical maintenance after deletion or explicit retry.

    Caller-owned collector lease remains untouched. Every error is diagnostic:
    this helper never rolls back the preceding deletion or changes business rows.
    SQLite maintenance rebuilds the entire shared database; a whitelist entry
    authorizes considering that operation, not vacuuming just the named table.
    MySQL OPTIMIZE success is reported separately from unverified OS file shrink.
    maintenance_tables permits retrying an existing table's fragmentation in a
    later Sunday window, without claiming that business rows were deleted today.
    """
    now = time.time() if now is None else now
    local = now.astimezone(TZ) if isinstance(now, datetime) and now.tzinfo is not None else (
        now.replace(tzinfo=TZ) if isinstance(now, datetime) else datetime.fromtimestamp(now, TZ))
    raw_tables = (deleted_tables,) if isinstance(deleted_tables, str) else tuple(deleted_tables or ())
    raw_maintenance = (maintenance_tables,) if isinstance(maintenance_tables, str) else tuple(maintenance_tables or ())
    deleted = {table for table in raw_tables if isinstance(table, str) and table in ALLOWED_TABLES}
    maintenance = {table for table in raw_maintenance if isinstance(table, str) and table in ALLOWED_TABLES}
    selected = sorted(deleted | maintenance)
    eligible = bool(apply) and local.weekday() == 6 and bool(selected)
    reason = "dry_run" if not apply else "outside_weekly_window" if local.weekday() != 6 else (
        "no_eligible_maintenance_tables" if raw_maintenance else "no_eligible_deleted_tables") if not selected else None
    result = {"status": "dry_run" if not apply else "skipped", "reason_code": reason, "apply": bool(apply),
              "weekly_window": local.weekday() == 6, "eligible_tables": selected,
              "deleted_tables": sorted(deleted), "maintenance_tables": sorted(maintenance),
              "ignored_tables": len(set(str(table) for table in (*raw_tables, *raw_maintenance))) - len(selected),
              "internal_space_reusable": None, "os_reclaimed": False, "maintenance_completed": False,
              "per_table": [], "note": "删除释放的内部空间可复用；只有经验证的物理收缩才标记归还OS。"}
    conn = None
    database = None
    try:
        # Maintenance inspection must not initialize Kaipanla schemas in an
        # empty database; schema ownership stays with collection/retention.
        conn = store.connection()
        raw = getattr(conn, "_conn", conn)
        if isinstance(raw, sqlite3.Connection):
            return _sqlite_reclaim(conn, result, eligible, renew_lease)
        result["backend"] = "mysql"
        database, reports = _mysql_stats(conn, selected)
        result.update(per_table=reports, internal_space_reusable=any(item.get("data_free", 0) > 0 for item in reports))
        if not database:
            result.update(status="maintenance_required", reason_code="mysql_database_unverified")
            return result
    except Exception as exc:
        result.update(status="error", reason_code="physical_maintenance_failed", error_type=type(exc).__name__)
        return result
    finally:
        if conn is not None:
            _close_safely(conn, result)
    if result["status"] == "error":
        return result
    return _mysql_reclaim(store, result, eligible, database, renew_lease)
