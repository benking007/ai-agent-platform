"""Resumable collection against a frozen, validated current A-share inventory.

Finishing this queue means three documented individual-stock reads succeeded
for the frozen identities. It does not certify complete research features or
historical universe membership and must never make stock analysis ready.
"""
from __future__ import annotations

import hashlib
import json
import re
import time

from core.db_connection import execute_schema

from .registry import validate_date
from .service import calendar_date, enabled
from .store import dumps
from .universe import load_a_share_universe

DATASETS = ("stock_profile", "stock_plates", "auction")
SCHEMA = """
CREATE TABLE IF NOT EXISTS kaipanla_full_market_runs (
    run_id VARCHAR(64) PRIMARY KEY,
    requested_date VARCHAR(10) NOT NULL UNIQUE,
    source_fingerprint VARCHAR(64) NOT NULL,
    stocks_json TEXT NOT NULL,
    stock_count INTEGER NOT NULL,
    status VARCHAR(30) NOT NULL,
    next_position INTEGER NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    completed_at REAL,
    reason_code VARCHAR(80)
);
CREATE TABLE IF NOT EXISTS kaipanla_full_market_tasks (
    run_id VARCHAR(64) NOT NULL,
    symbol VARCHAR(6) NOT NULL,
    dataset VARCHAR(40) NOT NULL,
    stock_position INTEGER NOT NULL,
    requested_date VARCHAR(10),
    status VARCHAR(30) NOT NULL,
    attempts INTEGER NOT NULL,
    last_attempt_at REAL,
    last_success_at REAL,
    reason_code VARCHAR(80),
    evidence_ids_json TEXT NOT NULL,
    row_count INTEGER,
    retryable INTEGER NOT NULL,
    PRIMARY KEY (run_id, symbol, dataset)
);
CREATE TABLE IF NOT EXISTS kaipanla_full_market_circuits (
    run_id VARCHAR(64) NOT NULL,
    dataset VARCHAR(40) NOT NULL,
    reason_code VARCHAR(80) NOT NULL,
    trigger_code VARCHAR(80) NOT NULL,
    opened_at REAL NOT NULL,
    PRIMARY KEY (run_id, dataset)
);
"""
SCOPE_NOTE = ("按本次冻结的当前沪深京上市及暂停上市股票逐股采集盘口、概念和竞价。"
              "三项采集完成不等于研究特征完整，不认证历史证券范围，不提供完整分析放行依据。")


def _run(conn, day):
    row = conn.execute("SELECT * FROM kaipanla_full_market_runs WHERE requested_date=?", (day,)).fetchone()
    return dict(row) if row else None


def _empty(day, reason="queue_not_started"):
    return {"schema_version": 1, "data_date": day, "status": "not_started", "reason_code": reason,
            "run_id": None, "source_fingerprint": None, "stock_count": 0, "total_tasks": 0,
            "succeeded_tasks": 0, "failed_tasks": 0, "pending_tasks": 0, "running_tasks": 0,
            "remaining_tasks": 0, "completed_stocks": 0, "cursor": 0, "per_dataset": {},
            "retryable_failed_tasks": 0, "nonretryable_failed_tasks": 0,
            "blocked_tasks": 0, "circuit_breakers": [],
            "failure_samples": [], "missing_samples": [], "collection_complete": False,
            "analysis_ready": False, "ready": False, "universe_complete": False,
            "exit_code": 0, "scope_note": SCOPE_NOTE}


def _status(conn, run):
    counts = {state: 0 for state in ("pending", "running", "failed", "succeeded")}
    per_dataset = {dataset: dict(counts) for dataset in DATASETS}
    for row in conn.execute("SELECT dataset,status,COUNT(*) AS n FROM kaipanla_full_market_tasks WHERE run_id=? GROUP BY dataset,status", (run["run_id"],)).fetchall():
        counts[row["status"]] = counts.get(row["status"], 0) + row["n"]
        per_dataset.setdefault(row["dataset"], dict.fromkeys(counts, 0))[row["status"]] = row["n"]
    completed = conn.execute("""SELECT COUNT(*) AS n FROM (
        SELECT symbol FROM kaipanla_full_market_tasks WHERE run_id=? GROUP BY symbol
        HAVING COUNT(*)=? AND SUM(CASE WHEN status='succeeded' THEN 1 ELSE 0 END)=?
        ) AS completed_stocks""", (run["run_id"], len(DATASETS), len(DATASETS))).fetchone()["n"]
    sample_columns = "symbol,dataset,status,attempts,reason_code,last_attempt_at"
    failures = [dict(row) for row in conn.execute(f"SELECT {sample_columns} FROM kaipanla_full_market_tasks WHERE run_id=? AND status='failed' ORDER BY stock_position,dataset LIMIT 20", (run["run_id"],)).fetchall()]
    missing = [dict(row) for row in conn.execute(f"SELECT {sample_columns} FROM kaipanla_full_market_tasks WHERE run_id=? AND status<>'succeeded' ORDER BY stock_position,dataset LIMIT 20", (run["run_id"],)).fetchall()]
    retryable_failed = conn.execute("SELECT COUNT(*) AS n FROM kaipanla_full_market_tasks WHERE run_id=? AND status='failed' AND retryable=1", (run["run_id"],)).fetchone()["n"]
    circuits = [dict(row) for row in conn.execute("SELECT dataset,reason_code,trigger_code,opened_at FROM kaipanla_full_market_circuits WHERE run_id=? ORDER BY dataset", (run["run_id"],)).fetchall()]
    blocked = conn.execute("""SELECT COUNT(*) AS n FROM kaipanla_full_market_tasks AS t
        LEFT JOIN kaipanla_full_market_circuits AS c ON t.run_id=c.run_id AND t.dataset=c.dataset
        WHERE t.run_id=? AND t.status<>'succeeded' AND (t.retryable=0 OR c.dataset IS NOT NULL)""", (run["run_id"],)).fetchone()["n"]
    expected = run["stock_count"] * len(DATASETS)
    complete = counts["succeeded"] == expected and sum(counts.values()) == expected
    return {**_empty(run["requested_date"]), "run_id": run["run_id"],
            "source_fingerprint": run["source_fingerprint"], "status": run["status"],
            "reason_code": run["reason_code"], "stock_count": run["stock_count"], "total_tasks": expected,
            "succeeded_tasks": counts["succeeded"], "failed_tasks": counts["failed"],
            "pending_tasks": counts["pending"], "running_tasks": counts["running"],
            "remaining_tasks": expected - counts["succeeded"], "completed_stocks": completed,
            "cursor": run["next_position"], "created_at": run["created_at"], "updated_at": run["updated_at"],
            "completed_at": run["completed_at"], "per_dataset": per_dataset,
            "retryable_failed_tasks": retryable_failed,
            "nonretryable_failed_tasks": counts["failed"] - retryable_failed,
            "blocked_tasks": blocked, "circuit_breakers": circuits,
            "failure_samples": failures, "missing_samples": missing, "collection_complete": complete,
            "exit_code": int(bool(counts["failed"]) or bool(circuits))}


def queue_status(store, day):
    """Global queue counts; cache-only and no queue DDL from a monitor read."""
    validate_date(day)
    if day is None:
        raise ValueError("date_required")
    conn = store.connect()
    try:
        try:
            run = _run(conn, day)
        except Exception as exc:
            if "no such table" in str(exc).lower() or "doesn't exist" in str(exc).lower() or (getattr(exc, "args", ()) and exc.args[0] == 1146):
                return _empty(day)
            raise
        report = _status(conn, run) if run else _empty(day)
    finally:
        conn.close()
    if run:
        master = load_a_share_universe(store, day)
        report["frozen_run_complete"] = report["collection_complete"]
        report["current_source_fingerprint"] = master.get("fingerprint")
        if master.get("ready_for_collection") is not True:
            report.update(status="blocked", reason_code="stock_master_not_ready", collection_complete=False,
                          master_reason_codes=master.get("reason_codes", []), exit_code=1)
        elif master.get("fingerprint") != run["source_fingerprint"]:
            report.update(status="scope_changed", reason_code="stock_master_scope_changed", collection_complete=False,
                          current_stock_count=len(master["stocks"]), exit_code=1)
    return report


def _frozen_identities(run):
    try:
        stocks = json.loads(run["stocks_json"])
    except (TypeError, ValueError):
        return None
    if (not isinstance(stocks, list) or not stocks or any(
            not isinstance(item, dict) or not isinstance(item.get("symbol"), str) or not item["symbol"] for item in stocks)):
        return None
    return stocks


def _count_matches(value, expected):
    """Stored denominator must be the frozen identity length, not a timestamp.

    ``time.time()`` is a fractional unix timestamp. SQLite keeps that fraction
    in an INTEGER column; MySQL INT would truncate it to a billion-scale
    integer. Neither value is the identity list.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)) or expected <= 0:
        return False
    if isinstance(value, float) and not value.is_integer():
        return False
    return int(value) == expected


def _discard_run(conn, run_id):
    conn.execute("DELETE FROM kaipanla_full_market_tasks WHERE run_id=?", (run_id,))
    conn.execute("DELETE FROM kaipanla_full_market_circuits WHERE run_id=?", (run_id,))
    conn.execute("DELETE FROM kaipanla_full_market_runs WHERE run_id=?", (run_id,))


def _prepare_run(conn, day, master):
    """Reuse today's queue, repair a bogus count, or replace a different scope.

    A timestamp stored as ``stock_count`` must not be read as a scope change:
    the same fingerprint still has a usable task list. A real fingerprint
    change drops that list so old successes are not credited to the new universe.
    """
    run = _run(conn, day)
    if run is None:
        return _initialize(conn, day, master), None
    identities = _frozen_identities(run)
    same_scope = (run["source_fingerprint"] == master["fingerprint"] and identities is not None
                  and len(identities) == len(master["stocks"]))
    if same_scope and _count_matches(run["stock_count"], len(identities)):
        return run, None
    if same_scope:
        queued = conn.execute("SELECT COUNT(*) AS n FROM kaipanla_full_market_tasks WHERE run_id=?", (run["run_id"],)).fetchone()["n"]
        if queued == len(identities) * len(DATASETS):
            conn.execute("UPDATE kaipanla_full_market_runs SET stock_count=? WHERE run_id=?", (len(identities), run["run_id"]))
            conn.commit()
            return _run(conn, day), "repaired_frozen_stock_count"
    restart_reason = "replaced_frozen_scope" if run["source_fingerprint"] != master["fingerprint"] else "replaced_unusable_frozen_run"
    _discard_run(conn, run["run_id"])
    return _initialize(conn, day, master), restart_reason


def _initialize(conn, day, master):
    run = _run(conn, day)
    if run:
        return run
    now = time.time()
    fingerprint = master["fingerprint"]
    run_id = hashlib.sha256(dumps([day, fingerprint, DATASETS]).encode()).hexdigest()
    stocks = master["stocks"]
    conn.execute("""INSERT INTO kaipanla_full_market_runs
        (run_id, requested_date, source_fingerprint, stocks_json, stock_count, status,
         next_position, created_at, updated_at, completed_at, reason_code)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                 (run_id, day, fingerprint, dumps(stocks), len(stocks), "pending", 0, now, now, None, None))
    tasks = [(run_id, stock["symbol"], dataset, position, None if dataset == "stock_plates" else day,
              "pending", 0, None, None, None, "[]", None, 1)
             for position, stock in enumerate(stocks) for dataset in DATASETS]
    conn.executemany("INSERT INTO kaipanla_full_market_tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", tasks)
    conn.commit()
    return _run(conn, day)


def _save_progress(conn, run_id, *, reason=None):
    row = conn.execute("""SELECT COUNT(*) AS total,
        SUM(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS succeeded,
        SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
        MIN(CASE WHEN status<>'succeeded' THEN stock_position ELSE NULL END) AS next_position
        FROM kaipanla_full_market_tasks WHERE run_id=?""", (run_id,)).fetchone()
    run = conn.execute("SELECT stock_count,completed_at FROM kaipanla_full_market_runs WHERE run_id=?", (run_id,)).fetchone()
    complete = row["succeeded"] == run["stock_count"] * len(DATASETS) == row["total"]
    circuits = conn.execute("SELECT COUNT(*) AS n FROM kaipanla_full_market_circuits WHERE run_id=?", (run_id,)).fetchone()["n"]
    status = "completed" if complete else "restricted" if circuits else "partial" if row["failed"] else "pending"
    if circuits and not complete and reason is None:
        reason = "source_auth_restricted"
    now = time.time()
    conn.execute("UPDATE kaipanla_full_market_runs SET status=?,next_position=?,updated_at=?,completed_at=?,reason_code=? WHERE run_id=?",
                 (status, run["stock_count"] if complete else row["next_position"] or 0, now, (run["completed_at"] or now) if complete else None,
                  None if complete else reason, run_id))
    conn.commit()


def _budget_left(client):
    limit = getattr(client, "max_requests", None)
    used = getattr(client, "requests", 0)
    return limit is None or used < limit


def _can_retry(result):
    code = result.get("reason_code")
    return code in {"network_error", "rate_limited", "request_budget_exceeded"} or (
        code == "upstream_http_error" and re.fullmatch(r"上游 HTTP 5\d\d", result.get("message") or "") is not None)


def collect_full_market(service, requested_date=None, max_stocks=100, *, max_requests=None):
    """Collect a bounded batch, then resume only unfinished work on later runs.

    ``max_requests`` is an optional additional batch cap on the existing
    credential-isolated Client; its request counter and pacing stay unchanged.
    A changed master replaces today's frozen run and collects that scope from
    the start, so old successes are not credited to the new universe and the
    replacement itself is not a batch failure. A frozen ``stock_count`` that
    is not the stored identity length is corrected in place when the
    fingerprint still matches.
    """
    validate_date(requested_date)
    requested_date = requested_date or calendar_date(service.store, deadline_hour=16)
    if requested_date is None:
        return {**_empty(None, "calendar_unavailable"), "status": "blocked", "exit_code": 1}
    if type(max_stocks) is not int or not 1 <= max_stocks <= 100:
        raise ValueError("invalid_stock_budget")
    if max_requests is not None and (type(max_requests) is not int or not 1 <= max_requests <= 1000):
        raise ValueError("invalid_request_budget")
    if not enabled():
        return {**_empty(requested_date, "source_disabled"), "status": "disabled"}
    owner = service.store.acquire()
    if owner is None:
        return {**_empty(requested_date, "collector_lease_busy"), "status": "busy", "exit_code": 1}
    conn = None
    original_budget = getattr(service.client, "max_requests", None)
    budget_changed = False
    try:
        master = load_a_share_universe(service.store, requested_date)
        if master.get("ready_for_collection") is not True or not master.get("stocks") or not master.get("fingerprint"):
            report = queue_status(service.store, requested_date)
            return {**report, "status": "blocked", "reason_code": "stock_master_not_ready",
                    "master_reason_codes": master.get("reason_codes", []), "collection_complete": False, "exit_code": 1}
        conn = service.store.connect()
        execute_schema(conn, SCHEMA)
        conn.commit()
        run, restart_reason = _prepare_run(conn, requested_date, master)
        # A previous process can die between the request and task completion.
        # Its expired collector lease is gone; only those interrupted tasks retry.
        conn.execute("UPDATE kaipanla_full_market_tasks SET status='pending',reason_code='interrupted_batch' WHERE run_id=? AND status='running'", (run["run_id"],))
        conn.commit()
        if max_requests is not None:
            cap = getattr(service.client, "requests", 0) + max_requests
            service.client.max_requests = min(original_budget, cap) if original_budget is not None else cap
            budget_changed = True
        selected = conn.execute("""SELECT t.symbol,t.stock_position FROM kaipanla_full_market_tasks AS t
            LEFT JOIN kaipanla_full_market_circuits AS c ON t.run_id=c.run_id AND t.dataset=c.dataset
            WHERE t.run_id=? AND t.status<>'succeeded' AND t.retryable=1 AND c.dataset IS NULL GROUP BY t.symbol,t.stock_position
            ORDER BY MIN(CASE WHEN t.status='pending' THEN 0 ELSE 1 END),t.stock_position LIMIT ?""",
                                (run["run_id"], max_stocks)).fetchall()
        attempted_stocks, attempted_tasks, stop_reason = 0, 0, None
        for stock in selected:
            attempted_stocks += 1
            tasks = conn.execute("""SELECT t.dataset,t.requested_date,t.status FROM kaipanla_full_market_tasks AS t
                LEFT JOIN kaipanla_full_market_circuits AS c ON t.run_id=c.run_id AND t.dataset=c.dataset
                WHERE t.run_id=? AND t.symbol=? AND t.status<>'succeeded' AND t.retryable=1 AND c.dataset IS NULL""", (run["run_id"], stock["symbol"])).fetchall()
            ordered = sorted(tasks, key=lambda task: DATASETS.index(task["dataset"]))
            for task in ordered:
                if not service.store.renew(owner):
                    stop_reason = "collector_lease_lost"
                    break
                if not _budget_left(service.client):
                    stop_reason = "request_budget_exceeded"
                    break
                args = (run["run_id"], stock["symbol"], task["dataset"])
                now = time.time()
                conn.execute("UPDATE kaipanla_full_market_tasks SET status='running',attempts=attempts+1,last_attempt_at=?,reason_code=NULL WHERE run_id=? AND symbol=? AND dataset=?", (now, *args))
                conn.commit()
                attempted_tasks += 1
                try:
                    result = service.refresh(task["dataset"], stock["symbol"], task["requested_date"])
                except Exception:
                    # Persist a safe diagnostic without leaking upstream bodies.
                    result = {"available": False, "reason_code": "collector_exception"}
                budget_hit = result.get("reason_code") == "request_budget_exceeded"
                success = result.get("available") is True and result.get("status") == "healthy"
                state = "succeeded" if success else "pending" if budget_hit else "failed"
                conn.execute("""UPDATE kaipanla_full_market_tasks SET status=?,last_success_at=?,reason_code=?,evidence_ids_json=?,row_count=?,retryable=?
                    WHERE run_id=? AND symbol=? AND dataset=?""",
                             (state, time.time() if success else None,
                              None if success else result.get("reason_code") or "collection_not_healthy",
                              dumps(result.get("evidence_ids", [])), result.get("row_count"), int(success or _can_retry(result)), *args))
                if result.get("reason_code") in {"auth_required", "placeholder_wall"}:
                    conn.execute("INSERT OR IGNORE INTO kaipanla_full_market_circuits VALUES (?,?,?,?,?)",
                                 (run["run_id"], task["dataset"], "source_auth_restricted", result["reason_code"], time.time()))
                conn.commit()
                if budget_hit:
                    stop_reason = "request_budget_exceeded"
                    break
            if stop_reason:
                break
        _save_progress(conn, run["run_id"], reason=stop_reason)
        report = _status(conn, _run(conn, requested_date))
        if restart_reason:
            report["restart_reason"] = restart_reason
        return {**report, "batch_attempted_stocks": attempted_stocks,
                "batch_attempted_tasks": attempted_tasks, "batch_stop_reason": stop_reason,
                "exit_code": int(bool(report["failed_tasks"]) or stop_reason == "collector_lease_lost")}
    finally:
        if budget_changed:
            service.client.max_requests = original_budget
        if conn is not None:
            conn.close()
        service.store.release(owner)
