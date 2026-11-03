"""Bounded seven-day storage retention, independent of the 24-hour read TTL.

Only the Kaipanla namespace is touched. Reads never initialize schema or take
a lease. Deletion shares the collector lease; evidence is removed last, only
after all surviving references have been checked. No upstream calls occur.
"""
from __future__ import annotations

from datetime import datetime
import json
import math
import sqlite3
import time

from core.db_connection import execute_schema
from .service import TZ

RETENTION_DAYS = 7
MAX_REFERENCE_ROWS = 500_000
MAX_EVIDENCE_SCAN_ROWS = 500_000
MAX_REFERENCE_IDS = 1_000_000
TABLES = (
    "kaipanla_snapshots", "kaipanla_ingestion", "kaipanla_full_market_tasks",
    "kaipanla_full_market_circuits", "kaipanla_full_market_runs", "kaipanla_evidence",
)
_INDEXES = {
    "kaipanla_snapshots": "CREATE INDEX IF NOT EXISTS kpl_snapshot_expiry ON kaipanla_snapshots (fetched_at,cache_key);",
    "kaipanla_ingestion": "CREATE INDEX IF NOT EXISTS kpl_ingestion_expiry ON kaipanla_ingestion (last_attempt_at,cache_key);",
    "kaipanla_evidence": "CREATE INDEX IF NOT EXISTS kpl_evidence_expiry ON kaipanla_evidence (fetched_at,evidence_id);",
    "kaipanla_full_market_runs": "CREATE INDEX IF NOT EXISTS kpl_run_expiry ON kaipanla_full_market_runs (updated_at,run_id);",
}


class RetentionBlocked(Exception):
    pass


def _stamp(now):
    if now is None:
        return time.time()
    if isinstance(now, datetime):
        now = (now if now.tzinfo else now.replace(tzinfo=TZ)).timestamp()
    if type(now) not in {int, float} or not math.isfinite(now) or now <= 0:
        raise ValueError("invalid_retention_time")
    return float(now)


def _existing_tables(conn):
    raw = getattr(conn, "_conn", conn)
    if isinstance(raw, sqlite3.Connection):
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'kaipanla_%'").fetchall()
    else:
        rows = conn.execute("SELECT TABLE_NAME AS name FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME LIKE 'kaipanla_%'").fetchall()
    return {row["name"] for row in rows}


def _count(conn, table, where, params):
    return int(conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", params).fetchone()["n"])


def _rules(existing, *, preview=False):
    snapshots = "kaipanla_snapshots" in existing
    runs = "kaipanla_full_market_runs" in existing
    rules = [
        ("kaipanla_snapshots", ("cache_key",), "fetched_at < ?"),
        ("kaipanla_ingestion", ("cache_key",), "last_attempt_at < ?" + (
            " AND NOT EXISTS (SELECT 1 FROM kaipanla_snapshots s WHERE s.cache_key=kaipanla_ingestion.cache_key" +
            (" AND s.fetched_at >= ?" if preview else "") + ")" if snapshots else "")),
    ]
    for table, keys in (("kaipanla_full_market_tasks", ("run_id", "symbol", "dataset")),
                        ("kaipanla_full_market_circuits", ("run_id", "dataset"))):
        if runs:
            rules.append((table, keys, "run_id IN (SELECT run_id FROM kaipanla_full_market_runs WHERE updated_at < ?)"))
    guard = ""
    for child in ("kaipanla_full_market_tasks", "kaipanla_full_market_circuits"):
        if child in existing and not preview:
            guard += f" AND NOT EXISTS (SELECT 1 FROM {child} c WHERE c.run_id=kaipanla_full_market_runs.run_id)"
    rules.append(("kaipanla_full_market_runs", ("run_id",), "updated_at < ?" + guard))
    return [rule for rule in rules if rule[0] in existing]


def _where_keys(keys, rows):
    if len(keys) == 1:
        return f"{keys[0]} IN ({','.join('?' for _ in rows)})", [row[keys[0]] for row in rows]
    # Row-value IN avoids SQLite's expression-depth limit for a large batch
    # of composite task/circuit keys, and is supported by MySQL as well.
    placeholders = ",".join("(" + ",".join("?" for _ in keys) + ")" for _ in rows)
    return f"({','.join(keys)}) IN ({placeholders})", [row[key] for row in rows for key in keys]


def _surviving_refs(conn, existing, *, preview, cutoff, renew):
    """Extract only ID arrays in SQL, never transfer large raw snapshot bodies.

    MySQL and SQLite support JSON_VALID/JSON_EXTRACT. Missing JSON support,
    malformed JSON, malformed arrays or a scan limit block evidence deletion.
    Preview ignores rows which a full application would expire; application
    scans all actually surviving rows, including unprocessed expiry backlog.
    """
    refs, scanned = set(), 0
    sqlite = isinstance(getattr(conn, "_conn", conn), sqlite3.Connection)
    sources = [
        ("kaipanla_snapshots", ("cache_key",), "payload_json", "$.evidence_ids", "fetched_at >= ?"),
        ("kaipanla_ingestion", ("cache_key",), "details_json", "$.evidence_ids",
         "last_attempt_at >= ?" + (
             " OR EXISTS (SELECT 1 FROM kaipanla_snapshots s WHERE s.cache_key=kaipanla_ingestion.cache_key AND s.fetched_at >= ?)"
             if "kaipanla_snapshots" in existing else "")),
        ("kaipanla_full_market_tasks", ("run_id", "symbol", "dataset"), "evidence_ids_json", "$",
         "NOT EXISTS (SELECT 1 FROM kaipanla_full_market_runs r WHERE r.run_id=kaipanla_full_market_tasks.run_id AND r.updated_at < ?)"
         if "kaipanla_full_market_runs" in existing else "1=1"),
    ]
    for table, keys, column, path, preview_where in sources:
        if table not in existing:
            continue
        last = None
        while True:
            renew()
            predicates, params = [], []
            if preview:
                predicates.append(f"({preview_where})")
                params.extend([cutoff] * preview_where.count("?"))
            if last is not None:
                if len(keys) == 1:
                    predicates.append(f"{keys[0]} > ?")
                else:
                    predicates.append(f"({','.join(keys)}) > ({','.join('?' for _ in keys)})")
                params.extend(last)
            where = " AND ".join(predicates) or "1=1"
            root_type = "array" if table == "kaipanla_full_market_tasks" else "object"
            ref_type = f"JSON_TYPE({column},'{path}')" if sqlite else f"JSON_TYPE(JSON_EXTRACT({column},'{path}'))"
            rows = conn.execute(
                f"SELECT {','.join(keys)}, CASE WHEN NOT JSON_VALID({column}) THEN 'INVALID_REFERENCE_JSON' "
                f"WHEN LOWER(JSON_TYPE({column}))='{root_type}' THEN CASE WHEN {ref_type} IS NULL THEN NULL "
                f"WHEN LOWER({ref_type})='array' THEN JSON_EXTRACT({column},'{path}') ELSE 'INVALID_REFERENCE_JSON' END "
                f"ELSE 'INVALID_REFERENCE_JSON' END AS evidence_refs FROM {table} WHERE {where} "
                f"ORDER BY {','.join(keys)} LIMIT ?", (*params, min(1000, MAX_REFERENCE_ROWS - scanned + 1)),
            ).fetchall()
            scanned += len(rows)
            if scanned > MAX_REFERENCE_ROWS:
                raise RetentionBlocked("reference_scan_limit")
            for row in rows:
                raw = row["evidence_refs"]
                try:
                    values = [] if raw is None else json.loads(raw)
                except (ValueError, TypeError, UnicodeError):
                    raise RetentionBlocked("invalid_evidence_reference_json") from None
                if not isinstance(values, list) or any(not isinstance(value, str) or not 1 <= len(value) <= 40 for value in values):
                    raise RetentionBlocked("invalid_evidence_reference_list")
                refs.update(values)
                if len(refs) > MAX_REFERENCE_IDS:
                    raise RetentionBlocked("reference_id_limit")
            if not rows:
                break
            last = [rows[-1][key] for key in keys]
    return refs


def _unreferenced_evidence(conn, refs, cutoff, capacity, renew):
    """Count bounded old evidence IDs and retain only this run's delete budget."""
    eligible, candidates, scanned, last = 0, [], 0, None
    while True:
        renew()
        after, params = (" AND (fetched_at,evidence_id) > (?,?)", last) if last else ("", [])
        rows = conn.execute(
            "SELECT evidence_id,fetched_at FROM kaipanla_evidence WHERE fetched_at < ?" + after +
            " ORDER BY fetched_at,evidence_id LIMIT ?", (cutoff, *params, min(1000, MAX_EVIDENCE_SCAN_ROWS - scanned + 1)),
        ).fetchall()
        scanned += len(rows)
        if scanned > MAX_EVIDENCE_SCAN_ROWS:
            raise RetentionBlocked("evidence_scan_limit")
        for row in rows:
            if row["evidence_id"] not in refs:
                eligible += 1
                if len(candidates) < capacity:
                    candidates.append(row)
        if not rows:
            break
        last = [rows[-1]["fetched_at"], rows[-1]["evidence_id"]]
    return eligible, candidates


def cleanup(store, *, apply=False, now=None, retention_days=RETENTION_DAYS, batch_size=500, max_batches=200):
    if type(apply) is not bool:
        raise ValueError("invalid_apply")
    for name, value, maximum in (("retention_days", retention_days, 365), ("batch_size", batch_size, 2000), ("max_batches", max_batches, 1000)):
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f"invalid_{name}")
    stamp, started = _stamp(now), time.monotonic()
    cutoff = stamp - retention_days * 86400
    report = {"status": "healthy", "apply": apply, "retention_days": retention_days,
              "cutoff_at": datetime.fromtimestamp(cutoff, TZ).isoformat(), "age_basis": "storage_timestamp",
              "tables": [], "deleted_rows": 0, "delete_batches": 0, "has_more": False, "errors": [],
              "space": {"os_reclaimed": False, "method": "database_free_pages", "status": "no_deletions"}}
    owner = None
    # Use the connection factory: Store.connect() would initialize absent schema
    # during a dry-run or on an installation which has never collected data.
    conn = store.connection()
    try:
        existing = _existing_tables(conn)
        if not any(table in existing for table in TABLES):
            return report
        if apply:
            if "kaipanla_collection_lease" not in existing:
                raise RetentionBlocked("collector_lease_table_missing")
            # End discovery's read transaction before acquiring a separate lease.
            conn.commit()
            owner = store.acquire(now=stamp)
            if owner is None:
                report.update(status="busy", reason_code="collector_lease_busy")
                return report

        def renew():
            if time.monotonic() - started > 600:
                raise RetentionBlocked("cleanup_time_budget_exceeded")
            if apply and not store.renew(owner, now=stamp + time.monotonic() - started):
                raise RetentionBlocked("collector_lease_lost")

        if apply:
            renew()
            for table, schema in _INDEXES.items():
                if table in existing:
                    execute_schema(conn, schema)
            conn.commit()

        for table, keys, where in _rules(existing, preview=not apply):
            renew()
            expiry_params = (cutoff,) * where.count("?")
            eligible = _count(conn, table, where, expiry_params)
            item = {"table": table, "eligible_rows": eligible, "deleted_rows": 0}
            report["tables"].append(item)
            if not apply:
                continue
            while report["delete_batches"] < max_batches:
                renew()
                selected = conn.execute(f"SELECT {','.join(keys)} FROM {table} WHERE {where} ORDER BY {','.join(keys)} LIMIT ?",
                                        (*expiry_params, batch_size)).fetchall()
                if not selected:
                    break
                key_where, values = _where_keys(keys, selected)
                # Recheck the expiry predicate to protect a concurrently refreshed
                # row even if a non-cooperating writer bypasses the collector lease.
                cur = conn.execute(f"DELETE FROM {table} WHERE ({where}) AND {key_where}", (*expiry_params, *values))
                deleted = max(0, cur.rowcount)
                conn.commit()
                item["deleted_rows"] += deleted
                report["deleted_rows"] += deleted
                report["delete_batches"] += 1
                if not deleted:
                    break
            if _count(conn, table, where, expiry_params):
                report["has_more"] = True

        if "kaipanla_evidence" in existing:
            item = {"table": "kaipanla_evidence", "eligible_rows": 0, "deleted_rows": 0}
            report["tables"].append(item)
            # A completed budget still returns a conservative backlog indication,
            # rather than scanning large live JSON arrays without any delete budget.
            if apply and report["delete_batches"] >= max_batches:
                item["eligible_rows"] = _count(conn, "kaipanla_evidence", "fetched_at < ?", (cutoff,))
                item["eligibility_basis"] = "age_only_references_not_yet_checked"
                report["has_more"] |= bool(item["eligible_rows"])
            elif not _count(conn, "kaipanla_evidence", "fetched_at < ?", (cutoff,)):
                # No candidate can be removed: avoid scanning every live payload
                # and task reference during the first week or after catch-up.
                pass
            else:
                try:
                    refs = _surviving_refs(conn, existing, preview=not apply, cutoff=cutoff, renew=renew)
                    capacity = (max_batches - report["delete_batches"]) * batch_size if apply else 0
                    eligible, candidates = _unreferenced_evidence(conn, refs, cutoff, capacity, renew)
                    item["eligible_rows"] = eligible
                    for start in range(0, len(candidates), batch_size):
                        renew()
                        selected = candidates[start:start + batch_size]
                        where, values = _where_keys(("evidence_id",), selected)
                        cur = conn.execute(f"DELETE FROM kaipanla_evidence WHERE fetched_at < ? AND {where}", (cutoff, *values))
                        deleted = max(0, cur.rowcount)
                        conn.commit()
                        item["deleted_rows"] += deleted
                        report["deleted_rows"] += deleted
                        report["delete_batches"] += 1
                    if apply and eligible > item["deleted_rows"]:
                        report["has_more"] = True
                except RetentionBlocked as exc:
                    item["reason_code"] = str(exc)
                    report["errors"].append(str(exc))
                    report["has_more"] = True

        weekly_maintenance = datetime.fromtimestamp(stamp, TZ).weekday() == 6
        if apply and (report["deleted_rows"] or weekly_maintenance):
            conn.commit()
            renew()
            from .compaction import reclaim_space
            report["space"] = reclaim_space(store, apply=True, now=stamp,
                deleted_tables=[row["table"] for row in report["tables"] if row["deleted_rows"]],
                maintenance_tables=[table for table in TABLES if table in existing] if weekly_maintenance else (),
                renew_lease=lambda: store.renew(owner, now=stamp + time.monotonic() - started))
        report["status"] = "partial" if report["has_more"] or report["errors"] else "healthy"
        return report
    except RetentionBlocked as exc:
        conn.rollback()
        report.update(status="partial", has_more=True)
        report["errors"].append(str(exc))
        return report
    except Exception as exc:
        conn.rollback()
        # Never expose SQL text, connection secrets or response bodies in cron logs.
        report.update(status="partial" if report["deleted_rows"] else "failed", has_more=True)
        report["errors"].append(f"retention_store_error:{type(exc).__name__}")
        return report
    finally:
        conn.close()
        if owner is not None:
            store.release(owner)
