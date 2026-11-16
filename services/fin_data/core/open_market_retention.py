"""Bounded removal of snapshots already superseded by verified local facts.

There is no age-only business-data expiry here. Dated datasets require a fully
containing window and a newer, complete JSON batch covering every old date. Current-state
lists may use a containing window; realtime still keeps each session/window.
Watermarks, archives, unknown schemas and invalid replacements fail closed.

The caller persists ``next_cursor`` between bounded invocations. Each deleted
snapshot is atomic (including its small record DELETEs); records are never
partially committed. Readers doing header + record SELECTs must use a coherent
read transaction. No DDL, table-wide COUNT, orphan sweep or OPTIMIZE is run.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import time


_HEADER = "snapshot_id,dataset,subject,start_date,end_date,captured_at,row_count,provider"
_STATE_MODES = {False, "classification", "members"}
_REALTIME_MODES = {"realtime", "industry_realtime"}
_MAX_TEXT_CHARS = 200_000


class _Unsafe(ValueError):
    pass


class _Stop(Exception):
    def __init__(self, reason):
        self.reason = reason


def _row(value):
    return dict(value) if value is not None else None


def _actual_mysql(conn):
    raw = getattr(conn, "_conn", getattr(conn, "raw", conn))
    if type(raw).__module__.startswith("pymysql"):
        return True
    from core.db_connection import _schema_uses_mysql
    return _schema_uses_mysql(conn)


def _indexes(conn, table, mysql):
    cur = conn.cursor()
    if mysql:
        cur.execute("SHOW INDEX FROM " + table)
        found = {}
        for raw in cur.fetchall():
            row = dict(raw)
            if (row.get("Sub_part") is not None or row.get("Visible", "YES") == "NO"
                    or row.get("Ignored", "NO") == "YES" or row.get("Index_type", "BTREE") != "BTREE"):
                continue
            found.setdefault(row["Key_name"], []).append((int(row["Seq_in_index"]), row["Column_name"]))
        return [tuple(column for _, column in sorted(columns)) for columns in found.values()]
    cur.execute("PRAGMA index_list(" + table + ")")
    found = []
    for raw in cur.fetchall():
        row = dict(raw)
        if row.get("partial"):
            continue
        name = str(row["name"]).replace('"', '""')
        other = conn.cursor()
        other.execute('PRAGMA index_info("' + name + '")')
        found.append(tuple(dict(item)["name"] for item in other.fetchall()))
    return found


def _required_indexes(conn, mysql):
    required = {
        "open_market_snapshot": (("snapshot_id",), ("dataset", "subject", "captured_at")),
        "open_market_record": (("snapshot_id", "record_key"),),
        "open_market_snapshot_meta": (("snapshot_id",),),
    }
    for table, prefixes in required.items():
        indexes = _indexes(conn, table, mysql)
        if any(not any(index[:len(prefix)] == prefix for index in indexes) for prefix in prefixes):
            return False
    return True


def _active_transaction(conn):
    raw = getattr(conn, "_conn", getattr(conn, "raw", conn))
    if hasattr(raw, "in_transaction"):
        return bool(raw.in_transaction)
    return bool(getattr(raw, "server_status", 0) & 1)


def _bound_lock_wait(conn, mysql, seconds):
    """A locked candidate must not inherit a multi-minute session wait."""
    cur = conn.cursor()
    if mysql:
        cur.execute("SELECT @@SESSION.innodb_lock_wait_timeout AS value")
        previous = int(dict(cur.fetchone())["value"])
        value = max(1, min(previous, math.ceil(seconds)))
        conn.execute("SET SESSION innodb_lock_wait_timeout=" + str(value))
        return lambda: conn.execute("SET SESSION innodb_lock_wait_timeout=" + str(previous))
    cur.execute("PRAGMA busy_timeout")
    previous = int(cur.fetchone()[0])
    conn.execute("PRAGMA busy_timeout=" + str(min(previous, math.ceil(seconds * 1000))))
    return lambda: conn.execute("PRAGMA busy_timeout=" + str(previous))


def _stamp(value):
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _day(value):
    value = str(value)
    if len(value) == 8 and value.isascii() and value.isdigit():
        value = value[:4] + "-" + value[4:6] + "-" + value[6:]
    return date.fromisoformat(value[:10]).isoformat()


class _Budget:
    def __init__(self, records, size, seconds):
        self.records, self.size = records, size
        self.examined = self.deleted = self.bytes = 0
        self.deadline = time.monotonic() + seconds

    def check(self):
        if time.monotonic() >= self.deadline:
            raise _Stop("time_budget")

    def consume(self, payload_bytes):
        self.check()
        if self.examined + self.deleted >= self.records:
            raise _Stop("record_budget")
        if self.bytes + payload_bytes > self.size:
            raise _Stop("byte_budget")
        self.examined += 1
        self.bytes += payload_bytes


def _valid_header(header, store, now):
    dataset = header["dataset"]
    if dataset not in store.DATASETS or header["provider"] != store.expected_provider(dataset):
        raise _Unsafe("unrecognized_provider")
    count = header["row_count"]
    if type(count) is not int or count < 0 or count > 200_000:
        raise _Unsafe("invalid_manifest")
    if _day(header["start_date"]) > _day(header["end_date"]):
        raise _Unsafe("invalid_window")
    if _stamp(header["captured_at"]) > now + timedelta(seconds=5):
        raise _Unsafe("future_observation")


def _meta(conn, header, mysql):
    cur = conn.cursor()
    sql = "SELECT provider_api,coverage_spec,schema_version FROM open_market_snapshot_meta WHERE snapshot_id=%s"
    cur.execute(sql + (" FOR UPDATE" if mysql else ""), (header["snapshot_id"],))
    row = _row(cur.fetchone())
    if not row or row["schema_version"] != "market-snapshot-v1":
        raise _Unsafe("watermark_or_unknown_schema")
    try:
        coverage = json.loads(row["coverage_spec"])
    except (ValueError, TypeError):
        raise _Unsafe("invalid_coverage") from None
    if not isinstance(coverage, dict) or coverage.get("history_archive"):
        raise _Unsafe("watermark_or_archive")
    mode = coverage.get("storage_mode")
    if mode and not (mode == "session_latest" and (header["dataset"].startswith("rt_") or header["dataset"] == "cls_plate")):
        raise _Unsafe("watermark_or_archive")
    if not any(coverage.get(key) is True for key in (
        "complete_provider_window", "complete_provider_observation", "complete_local_governed_announcement_catalog_window"
    )):
        raise _Unsafe("incomplete_coverage")
    if coverage.get("scope", header["subject"]) != header["subject"]:
        raise _Unsafe("coverage_scope")
    for key, column in (("start", "start_date"), ("end", "end_date")):
        if key in coverage and _day(coverage[key]) != _day(header[column]):
            raise _Unsafe("coverage_window")
    return row


def _dates(conn, header, field, budget, mysql):
    """Read only this PK prefix, in bounded pages; verify every retained fact."""
    count, seen, last, days, size = header["row_count"], 0, "", set(), 0
    byte_length = "LENGTH(payload)" if mysql else "LENGTH(CAST(payload AS BLOB))"
    while True:
        budget.check()
        # CASE bounds transfer even for a damaged, excessively large LONGTEXT.
        sql = ("SELECT record_key,payload_hash," + byte_length + " AS payload_bytes,"
               "CASE WHEN " + byte_length + "<=800000 THEN SUBSTR(payload,1,200001) ELSE NULL END AS payload "
               "FROM open_market_record WHERE snapshot_id=%s AND record_key>%s ORDER BY record_key LIMIT 32")
        if mysql:
            sql += " FOR UPDATE"
        cur = conn.cursor()
        cur.execute(sql, (header["snapshot_id"], last))
        rows = cur.fetchall()
        if not rows:
            break
        for raw in rows:
            row = dict(raw)
            length = row["payload_bytes"]
            if type(length) is not int or length < 0 or length > 800_000:
                raise _Unsafe("invalid_payload_size")
            budget.consume(length)
            seen += 1
            size += length
            if seen > count or size > 16_000_000:
                raise _Unsafe("manifest_mismatch")
            payload = row["payload"]
            if not isinstance(payload, str) or len(payload) > _MAX_TEXT_CHARS or len(payload.encode()) != length:
                raise _Unsafe("invalid_payload")
            digest = hashlib.sha256((header["snapshot_id"] + "\n" + row["record_key"] + "\n" + payload).encode()).hexdigest()
            if row["payload_hash"] != digest:
                raise _Unsafe("invalid_hash")
            try:
                value = json.loads(payload, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
                if not isinstance(value, dict):
                    raise ValueError("not object")
                if field:
                    day = _day(value[field])
                    if not _day(header["start_date"]) <= day <= _day(header["end_date"]):
                        raise ValueError("outside window")
                    days.add(day)
            except (ValueError, TypeError, KeyError):
                raise _Unsafe("invalid_fact_date_or_json") from None
            last = row["record_key"]
    if seen != count:
        raise _Unsafe("manifest_mismatch")
    return days


def _compatible_window(old, new, store):
    same = (old["start_date"], old["end_date"]) == (new["start_date"], new["end_date"])
    contains = new["start_date"] <= old["start_date"] and new["end_date"] >= old["end_date"]
    spec = store.DATASETS[old["dataset"]]
    if spec[1]:
        return contains
    # Even non-dated realtime must not erase the only snapshot of another day.
    if spec[2] in _REALTIME_MODES or old["dataset"].startswith("rt_") or old["dataset"] == "cls_plate":
        return same
    return same or (spec[2] in _STATE_MODES and contains)


def _delete(conn, header, chunk, budget):
    count = header["row_count"]
    if budget.examined + budget.deleted + count > budget.records:
        raise _Stop("record_budget")
    removed = 0
    while True:
        budget.check()
        cur = conn.cursor()
        cur.execute("SELECT record_key FROM open_market_record WHERE snapshot_id=%s ORDER BY record_key LIMIT " + str(chunk), (header["snapshot_id"],))
        keys = [dict(row)["record_key"] for row in cur.fetchall()]
        if not keys:
            break
        if removed + len(keys) > count:
            raise _Unsafe("concurrent_record_change")
        marks = ",".join("%s" for _ in keys)
        cur.execute("DELETE FROM open_market_record WHERE snapshot_id=%s AND record_key IN (" + marks + ")", (header["snapshot_id"], *keys))
        if cur.rowcount != len(keys):
            raise _Unsafe("concurrent_record_change")
        removed += len(keys)
    if removed != count:
        raise _Unsafe("concurrent_record_change")
    conn.execute("DELETE FROM open_market_snapshot_meta WHERE snapshot_id=%s", (header["snapshot_id"],))
    conn.execute("DELETE FROM open_market_snapshot WHERE snapshot_id=%s", (header["snapshot_id"],))
    return removed


def prune_snapshots(*, max_age_hours=48, keep_latest=1, drop_canonical_records=True,
                    conn=None, commit=True, cursor=None, batch_snapshots=500,
                    max_records=50_000, max_bytes=32_000_000, max_seconds=10,
                    delete_chunk=200, dry_run=False, now=None):
    """Prune one PK-cursor page; no full-table scan and no implicit DDL.

    ``max_records`` caps examined + deleted records, ``max_bytes`` caps verified
    payload bytes, and ``max_seconds`` is checked between bounded SQL chunks.
    Oversized/invalid candidates are reported and skipped, not partially erased.
    ``commit=False`` requires an existing caller transaction; reported deletions
    then remain provisional and all locks live until the caller commits.
    ``drop_canonical_records`` is accepted for old callers, never authorizes
    discarding JSON solely because a canonical watermark exists.
    """
    if isinstance(max_age_hours, bool) or not isinstance(max_age_hours, (int, float)) or not math.isfinite(max_age_hours) or max_age_hours < 0:
        raise ValueError("max_age_hours must be finite and nonnegative")
    for name, value, maximum in (("keep_latest", keep_latest, 10), ("batch_snapshots", batch_snapshots, 5000),
                                ("max_records", max_records, 1_000_000), ("max_bytes", max_bytes, 64_000_000),
                                ("delete_chunk", delete_chunk, 500)):
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError("invalid " + name)
    if isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float)) or not math.isfinite(max_seconds) or not 0 < max_seconds <= 120:
        raise ValueError("invalid max_seconds")
    if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 64 or any(ord(c) < 32 for c in cursor)):
        raise ValueError("invalid snapshot cursor")
    from core import open_market_products as store
    owned = conn is None
    conn = conn or store.get_connection()
    result = dict(deleted_snapshots=0, deleted_records=0, converted_canonical_watermarks=0,
                  created_history_archives=0, scanned_snapshots=0, verified_records=0, verified_bytes=0,
                  would_delete_snapshots=0, would_delete_records=0, skipped={}, oversized_snapshot_ids=[],
                  next_cursor=cursor, has_more=False, budget_exhausted=None, dry_run=bool(dry_run), committed=bool(commit))
    budget = _Budget(max_records, max_bytes, max_seconds)
    restore_wait = None
    def skip(reason):
        result["skipped"][reason] = result["skipped"].get(reason, 0) + 1
    try:
        if commit and _active_transaction(conn):
            raise ValueError("commit=True requires an idle connection")
        if not commit and not _active_transaction(conn):
            raise ValueError("commit=False requires an existing transaction")
        mysql = _actual_mysql(conn)
        if not _required_indexes(conn, mysql):
            result["blocked_reason"] = "missing_required_snapshot_indexes"
            return result
        restore_wait = _bound_lock_wait(conn, mysql, max_seconds)
        cur = conn.cursor()
        cur.execute("SELECT " + _HEADER + " FROM open_market_snapshot WHERE snapshot_id>%s ORDER BY snapshot_id LIMIT " + str(batch_snapshots + 1), (cursor or "",))
        headers = [_row(row) for row in cur.fetchall()]
        if commit:
            conn.commit()  # Close discovery's read view before per-candidate locks.
        result["has_more"] = len(headers) > batch_snapshots
        current_time = now or datetime.now(timezone.utc)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=timezone.utc)
        cutoff = current_time - timedelta(hours=float(max_age_hours))
        for old in headers[:batch_snapshots]:
            result["scanned_snapshots"] += 1
            identifier = old["snapshot_id"]
            result["next_cursor"] = identifier
            started = False
            try:
                budget.check()
                _valid_header(old, store, current_time)
                if _stamp(old["captured_at"]) > cutoff:
                    skip("too_recent")
                    continue
                # Strictly newer capture times avoid unbounded timestamp-tie scans.
                if commit:
                    conn.execute("BEGIN" if mysql else "BEGIN IMMEDIATE")
                else:
                    conn.execute("SAVEPOINT open_market_prune_candidate")
                started = True
                cur = conn.cursor()
                cur.execute("SELECT " + _HEADER + " FROM open_market_snapshot WHERE dataset=%s AND subject=%s AND captured_at>%s ORDER BY captured_at LIMIT 32", (old["dataset"], old["subject"], old["captured_at"]))
                newer = [_row(row) for row in cur.fetchall()]
                # Include stable current slots, without losing old-session
                # successors behind a newest-only LIMIT. Both are index ranges.
                cur.execute("SELECT " + _HEADER + " FROM open_market_snapshot WHERE dataset=%s AND subject=%s AND captured_at>%s ORDER BY captured_at DESC LIMIT 32", (old["dataset"], old["subject"], old["captured_at"]))
                by_id = {row["snapshot_id"]: row for row in newer}
                for row in map(_row, cur.fetchall()):
                    by_id[row["snapshot_id"]] = row
                newer = sorted(by_id.values(), key=lambda row: (row["captured_at"], row["snapshot_id"]), reverse=True)
                newer = [row for row in newer if _compatible_window(old, row, store)]
                if len(newer) < keep_latest:
                    raise _Unsafe("no_verified_replacement")
                keys = sorted({identifier, *(row["snapshot_id"] for row in newer)})
                marks = ",".join("%s" for _ in keys)
                lock = "SELECT " + _HEADER + " FROM open_market_snapshot WHERE snapshot_id IN (" + marks + ") ORDER BY snapshot_id"
                if mysql:
                    lock += " FOR UPDATE"
                cur.execute(lock, tuple(keys))
                locked = {row["snapshot_id"]: row for row in map(_row, cur.fetchall())}
                if locked.get(identifier) != old:
                    raise _Unsafe("snapshot_changed")
                if _meta(conn, old, mysql)["provider_api"] != store.DATASETS[old["dataset"]][0]:
                    raise _Unsafe("provider_api_mismatch")
                if old["row_count"] * 2 > max_records:
                    raise _Unsafe("oversized_candidate")
                field = store.DATASETS[old["dataset"]][1]
                old_days = _dates(conn, old, field, budget, mysql)
                valid = 0
                for new in newer:
                    budget.check()
                    if locked.get(new["snapshot_id"]) != new:
                        continue
                    try:
                        _valid_header(new, store, current_time)
                        if _stamp(new["captured_at"]) <= _stamp(old["captured_at"]):
                            raise _Unsafe("replacement_not_newer")
                        meta = _meta(conn, new, mysql)
                        if meta["provider_api"] != store.DATASETS[old["dataset"]][0]:
                            raise _Unsafe("provider_api_mismatch")
                        if old["row_count"] > 0 and new["row_count"] == 0:
                            raise _Unsafe("empty_replacement")
                        if new["row_count"] + old["row_count"] * 2 > max_records:
                            raise _Unsafe("oversized_candidate")
                        days = _dates(conn, new, field, budget, mysql)
                        if old_days - days:
                            raise _Unsafe("missing_old_dates")
                    except _Unsafe as exc:
                        if str(exc) == "oversized_candidate":
                            skip("oversized_replacement")
                            if len(result["oversized_snapshot_ids"]) < 16:
                                result["oversized_snapshot_ids"].append(identifier)
                        continue
                    valid += 1
                    if valid >= keep_latest:
                        break
                if valid < keep_latest:
                    raise _Unsafe("no_verified_replacement")
                if dry_run:
                    result["would_delete_snapshots"] += 1
                    result["would_delete_records"] += old["row_count"]
                else:
                    removed = _delete(conn, old, delete_chunk, budget)
                    if commit:
                        conn.commit()
                    else:
                        conn.execute("RELEASE SAVEPOINT open_market_prune_candidate")
                    started = False
                    budget.deleted += removed
                    result["deleted_records"] += removed
                    result["deleted_snapshots"] += 1
            except _Unsafe as exc:
                skip(str(exc))
                if str(exc) == "oversized_candidate" and len(result["oversized_snapshot_ids"]) < 16:
                    result["oversized_snapshot_ids"].append(identifier)
            except _Stop as exc:
                result["budget_exhausted"] = exc.reason
                result["has_more"] = True
                skip(exc.reason)
                break
            except Exception as exc:
                # Another writer/pruner may change a header while a locking
                # current read waits. Never continue inside a possibly aborted
                # caller transaction; owned candidate transactions roll back.
                if mysql and commit and getattr(exc, "args", ()) and exc.args[0] in {1020, 1205, 1213}:
                    skip("concurrent_change_or_lock")
                else:
                    raise
            finally:
                if started:
                    if commit:
                        conn.rollback()
                    else:
                        conn.execute("ROLLBACK TO SAVEPOINT open_market_prune_candidate")
                        conn.execute("RELEASE SAVEPOINT open_market_prune_candidate")
        else:
            if not result["has_more"]:
                result["next_cursor"] = None
        result["verified_records"] = budget.examined
        result["verified_bytes"] = budget.bytes
        return result
    finally:
        try:
            if restore_wait is not None:
                restore_wait()
        finally:
            if owned:
                conn.close()
