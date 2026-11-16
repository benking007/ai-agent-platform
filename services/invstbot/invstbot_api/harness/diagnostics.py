"""Bounded, read-only operational snapshot; never loads application or keys.

Run ``python -m invstbot_api.harness.diagnostics --limit 25`` with the service's
database configuration. Windows are samples, not full-table counts. Account
conservation compares a consistent SQL statement's durable exposure lower bound
with reserved points; extra reservations may belong to legacy execution.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from app.db import _is_mysql_conn
from app.time_semantics import parse_timestamp, utc_now


class DiagnosticsUnavailable(RuntimeError):
    """Safe diagnostic error; SQL errors can contain credentials or user data."""


_TABLES = {
    "invstbot_harness_binding": "execution_id,run_id,runtime_backend,status,lease_until",
    "invstbot_engine_delivery": "message_id,status,kind,next_attempt_at,lease_until,attempts",
    "invstbot_child_delivery": "message_id,status,kind,next_attempt_at,lease_until,attempts",
    "invstbot_harness_child": "execution_id,status,lease_until,control_lease_until",
    "invstbot_microapp_run": "root_run_id,status,domain_epoch",
    "invstbot_gateway_call": "call_key,status,lease_epoch",
    "invstbot_gateway_object": "object_id,bytes_count",
    "invstbot_model_attempt": "user_id,status,held_points,http_attempt_id",
    "invstbot_model_root_hold": "run_id,user_id,status,held_points",
    "user_point_account": "user_id,balance,reserved",
    "invstbot_retention_session": "session_id,status,next_attempt_at,lease_until,attempts",
    "invstbot_retention_tombstone": "target_type,target_id,bytes_count",
}


def _absent(exc, table):
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    return bool(exc.args and exc.args[0] == 1146) or str(exc) == "no such table: " + table


def _incompatible(exc):
    return isinstance(exc, sqlite3.OperationalError) and (
        bool(exc.args and exc.args[0] == 1054) or str(exc).startswith("no such column:"))


def _window(rows, limit, *, status="status", lease=None, now=None):
    truncated = len(rows) > limit
    sample = rows[:limit]
    result = {"sampled": len(sample), "truncated": truncated,
              "counts": dict(Counter(str(row[status]) for row in sample))}
    if lease:
        expired = missing = 0
        for row in sample:
            value = row[lease]
            parsed = parse_timestamp(value) if value else None
            expired += int(bool(parsed and parsed <= now))
            missing += int(parsed is None)
        result.update(expired_leases=expired, missing_leases=missing)
    return result


def collect_snapshot(conn, *, limit=25, after_user_id=0):
    """Return metadata only. Caller owns connection; no commit/rollback or DDL.

    Every inventory uses an existing status/owner index or primary-key window.
    Payload bodies, descriptors, refs, bearer credentials and SQL exceptions are
    intentionally excluded. Missing optional tables support older deployments;
    unreadable/incompatible tables cannot be reported healthy.
    """
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    if type(after_user_id) is not int or after_user_id < 0:
        raise ValueError("invalid account cursor")
    started = time.monotonic()
    try:
        return _collect(conn, limit, after_user_id, started)
    except (ValueError, DiagnosticsUnavailable):
        raise
    except Exception:
        raise DiagnosticsUnavailable("DATABASE_UNAVAILABLE") from None


def _collect(conn, limit, after_user_id, started):
    mysql = _is_mysql_conn(conn)
    available = {}
    for table, columns in _TABLES.items():
        try:
            conn.execute("SELECT " + columns + " FROM " + table + " LIMIT 0")
            available[table] = "ready"
        except Exception as exc:
            if _absent(exc, table):
                available[table] = "not_installed"
            elif _incompatible(exc):
                available[table] = "incompatible"
            else:
                raise DiagnosticsUnavailable("DATABASE_UNAVAILABLE") from None
    now = utc_now()
    result = {"schema_version": 1, "read_only": True, "database_engine": "mysql" if mysql else "sqlite",
              "scope": {"limit_per_status": limit, "after_user_id": after_user_id,
                        "counts": "bounded_samples_not_global_totals"},
              "schema": available, "windows": {}, "warnings": []}
    core = ("invstbot_harness_binding", "invstbot_engine_delivery", "invstbot_gateway_call",
            "invstbot_gateway_object", "invstbot_model_attempt", "invstbot_model_root_hold", "user_point_account")
    result["harness_schema"] = "ready" if all(available[t] == "ready" for t in core) else (
        "not_installed" if all(available[t] == "not_installed" for t in core) else "incomplete")
    if result["harness_schema"] == "incomplete":
        result["warnings"].append("HARNESS_SCHEMA_INCOMPLETE")
    windows = result["windows"]
    if available["invstbot_harness_binding"] == "ready":
        windows["executions"] = {}
        for status in ("accepted", "running", "quiescing", "quarantined"):
            rows = conn.execute("SELECT status,lease_until FROM invstbot_harness_binding "
                "WHERE runtime_backend='agim' AND status=? ORDER BY run_id,fencing_token LIMIT ?",
                (status, limit + 1)).fetchall()
            windows["executions"][status] = _window(rows, limit, lease="lease_until", now=now)
    for table, key in (("invstbot_engine_delivery", "root_outbox"), ("invstbot_child_delivery", "child_outbox")):
        if available[table] != "ready":
            continue
        windows[key] = {}
        for status in ("pending", "sending", "dead"):
            rows = conn.execute("SELECT status,kind,next_attempt_at,lease_until,attempts FROM " + table +
                " WHERE status=? ORDER BY next_attempt_at LIMIT ?", (status, limit + 1)).fetchall()
            window = _window(rows, limit, lease="lease_until", now=now) if status == "sending" else _window(rows, limit)
            window["kinds"] = dict(Counter(row["kind"] for row in rows[:limit]))
            window["max_attempts"] = max((int(row["attempts"]) for row in rows[:limit]), default=0)
            if status == "pending":
                due = [parse_timestamp(row["next_attempt_at"]) for row in rows[:limit]]
                window["due_sampled"] = sum(int(bool(value and value <= now)) for value in due)
                window["max_due_delay_seconds"] = round(max((max(0, (now - value).total_seconds()) for value in due if value), default=0), 2)
            windows[key][status] = window
    if available["invstbot_harness_child"] == "ready":
        windows["children"] = {}
        for status in ("queued", "preparing", "accepted", "running", "unknown", "quarantined"):
            rows = conn.execute("SELECT status,lease_until FROM invstbot_harness_child WHERE status=? "
                "ORDER BY control_lease_until LIMIT ?", (status, limit + 1)).fetchall()
            windows["children"][status] = _window(rows, limit, lease="lease_until", now=now)
    if available["invstbot_microapp_run"] == "ready":
        windows["microapps"] = {}
        for status in ("queued", "running", "interrupted"):
            rows = conn.execute("SELECT status FROM invstbot_microapp_run WHERE status=? ORDER BY root_run_id LIMIT ?",
                (status, limit + 1)).fetchall()
            windows["microapps"][status] = _window(rows, limit)
    if available["invstbot_gateway_call"] == "ready":
        windows["gateway"] = {}
        for status in ("accepted", "running", "recovering", "unknown", "approval_required"):
            rows = conn.execute("SELECT status,lease_epoch FROM invstbot_gateway_call WHERE status=? "
                "ORDER BY lease_epoch LIMIT ?", (status, limit + 1)).fetchall()
            window = _window(rows, limit)
            window["expired_leases"] = sum(int(float(row["lease_epoch"] or 0) <= now.timestamp()) for row in rows[:limit])
            windows["gateway"][status] = window
    if available["invstbot_retention_session"] == "ready":
        windows["session_retirement"] = {}
        for status in ("retiring", "retired"):
            rows = conn.execute("SELECT status,lease_until FROM invstbot_retention_session WHERE status=? "
                "ORDER BY next_attempt_at LIMIT ?", (status, limit + 1)).fetchall()
            windows["session_retirement"][status] = _window(rows, limit, lease="lease_until", now=now)
    ledger_tables = ("user_point_account", "invstbot_model_attempt", "invstbot_model_root_hold")
    if all(available[t] == "ready" for t in ledger_tables):
        result["accounts"] = _accounts(conn, limit, after_user_id)
        if result["accounts"]["shortfall_accounts"]:
            result["warnings"].append("DURABLE_RESERVATION_SHORTFALL")
    else:
        result["accounts"] = {"available": False}
    result["capacity"] = _capacity(conn, available, mysql)
    if mysql:
        database = conn.execute("SELECT DATABASE()").fetchone()[0]
        lock_name = "invstbot-control:" + hashlib.sha256(str(database).encode()).hexdigest()[:40]
        owner = conn.execute("SELECT IS_USED_LOCK(?) AS control_owner", (lock_name,)).fetchone()
        result["control_ownership"] = {"source": "mysql_advisory_lock", "present": owner["control_owner"] is not None,
                                       "liveness_proven": False}
    else:
        result["control_ownership"] = {"source": "sqlite_file_lock_not_probed", "liveness_proven": False}
    if available["invstbot_gateway_object"] == "ready":
        rows = conn.execute("SELECT bytes_count FROM invstbot_gateway_object ORDER BY object_id LIMIT ?", (limit + 1,)).fetchall()
        result["capacity"]["gateway_object_sample"] = {
            "sampled": min(limit, len(rows)), "truncated": len(rows) > limit,
            "declared_bytes": sum(max(0, int(row["bytes_count"])) for row in rows[:limit]),
            "scope": "primary_key_sample_not_total"}
    if any(value == "incompatible" for value in available.values()):
        result["warnings"].append("SCHEMA_INCOMPATIBLE")
    # No affirmative deletion decision is made here: accepted child artifacts,
    # product versions and session/checkpoint grants require the GC protector.
    result["gc_safety"] = {"deletion_authorized": False,
        "requires": ["native_terminal_ack", "no_unknown_io", "no_live_product_or_session_refs"]}
    if available["invstbot_retention_tombstone"] == "ready":
        rows = conn.execute("SELECT bytes_count FROM invstbot_retention_tombstone ORDER BY target_type,target_id LIMIT ?",
                            (limit + 1,)).fetchall()
        result["gc_safety"]["retired_payload_sample"] = {
            "sampled": min(limit, len(rows)), "truncated": len(rows) > limit,
            "bytes": sum(max(0, int(row["bytes_count"])) for row in rows[:limit])}
    result["duration_ms"] = round((time.monotonic() - started) * 1000, 2)
    return result


def _accounts(conn, limit, cursor):
    ids = conn.execute("SELECT user_id FROM user_point_account WHERE user_id>? ORDER BY user_id LIMIT ?",
                       (cursor, limit + 1)).fetchall()
    report = {"available": True, "sampled": min(limit, len(ids)), "truncated": len(ids) > limit,
              "next_user_id": int(ids[min(limit, len(ids)) - 1]["user_id"]) if ids else cursor,
              "reserved_points": 0, "durable_points_lower_bound": 0, "unattributed_points_upper_bound": 0,
              "shortfall_points": 0, "shortfall_accounts": 0, "exposure_truncated_accounts": 0,
              "unknown_attempts_sampled": 0, "unknown_held_points_sampled": 0}
    for item in ids[:limit]:
        uid = item["user_id"]
        # A single statement keeps account and holds on the same MVCC snapshot.
        # Nested bounded owner/status scans never traverse settled history.
        row = conn.execute("SELECT reserved, "
            "(SELECT COALESCE(SUM(held_points),0) FROM (SELECT held_points FROM invstbot_model_attempt WHERE user_id=? AND status IN ('reserved','sending','unknown') AND held_points>0 LIMIT ?) x) attempt_points, "
            "(SELECT COUNT(*) FROM (SELECT held_points FROM invstbot_model_attempt WHERE user_id=? AND status IN ('reserved','sending','unknown') AND held_points>0 LIMIT ?) y) attempt_count, "
            "(SELECT COALESCE(SUM(held_points),0) FROM (SELECT held_points FROM invstbot_model_root_hold WHERE user_id=? AND held_points>0 LIMIT ?) z) final_points, "
            "(SELECT COUNT(*) FROM (SELECT held_points FROM invstbot_model_root_hold WHERE user_id=? AND held_points>0 LIMIT ?) w) final_count, "
            "(SELECT COUNT(*) FROM (SELECT held_points FROM invstbot_model_attempt WHERE user_id=? AND status='unknown' LIMIT ?) u) unknown_count, "
            "(SELECT COALESCE(SUM(held_points),0) FROM (SELECT held_points FROM invstbot_model_attempt WHERE user_id=? AND status='unknown' LIMIT ?) v) unknown_points "
            "FROM user_point_account WHERE user_id=?", tuple([uid, limit + 1] * 6 + [uid])).fetchone()
        if not row:
            continue  # Account removed between the bounded key sample and read.
        reserved = int(row["reserved"])
        durable = int(row["attempt_points"]) + int(row["final_points"])
        shortfall = max(0, durable - reserved)
        report["reserved_points"] += reserved
        report["durable_points_lower_bound"] += durable
        report["unattributed_points_upper_bound"] += max(0, reserved - durable)
        report["shortfall_points"] += shortfall
        report["shortfall_accounts"] += int(shortfall > 0)
        report["exposure_truncated_accounts"] += int(row["attempt_count"] > limit or row["final_count"] > limit)
        report["unknown_attempts_sampled"] += int(row["unknown_count"])
        report["unknown_held_points_sampled"] += int(row["unknown_points"])
    return report


def _capacity(conn, available, mysql):
    if mysql:
        rows = conn.execute("SELECT TABLE_NAME,TABLE_ROWS,DATA_LENGTH,INDEX_LENGTH FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (" + ",".join("?" for _ in available) + ")", tuple(available)).fetchall()
        return {"source": "information_schema_estimates", "tables": {
            row["TABLE_NAME"]: {"rows_estimate": int(row["TABLE_ROWS"] or 0),
                "data_bytes_estimate": int(row["DATA_LENGTH"] or 0), "index_bytes_estimate": int(row["INDEX_LENGTH"] or 0)}
            for row in rows}}
    pages = int(conn.execute("PRAGMA page_count").fetchone()[0])
    size = int(conn.execute("PRAGMA page_size").fetchone()[0])
    return {"source": "sqlite_page_metadata", "allocated_database_bytes": pages * size}


async def collect_async(*, connection_factory=None, **kwargs):
    """Network/API callers must keep synchronous SQL off the event loop."""
    if connection_factory is None:
        connection_factory = _connection
    def read():
        try:
            with connection_factory() as conn:
                return collect_snapshot(conn, **kwargs)
        except (DiagnosticsUnavailable, ValueError):
            raise
        except Exception:
            raise DiagnosticsUnavailable("DATABASE_UNAVAILABLE") from None
    return await asyncio.to_thread(read)


@contextmanager
def _connection():
    from app import config
    if str(config.DB_ENGINE).lower() == "sqlite":
        path = Path(config.DB_PATH)
        if not path.is_file():
            raise DiagnosticsUnavailable("DATABASE_UNAVAILABLE")
        # sqlite's usual connect() creates a missing DB. A diagnostic must not
        # create an empty database and accidentally report it as an old schema.
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()
    else:
        from app.db import get_conn
        with get_conn() as conn:
            yield conn


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=25)
    parser.add_argument("--after-user-id", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        report = asyncio.run(collect_async(limit=args.limit, after_user_id=args.after_user_id))
    except (DiagnosticsUnavailable, ValueError):
        print(json.dumps({"schema_version": 1, "read_only": True, "error": "DIAGNOSTICS_UNAVAILABLE"}))
        return 2
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 1 if report["warnings"] or report["harness_schema"] != "ready" else 0


if __name__ == "__main__":
    raise SystemExit(main())
