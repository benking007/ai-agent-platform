"""Resumable full-inventory orchestration, using in-process HTTP fixtures only."""
from copy import deepcopy
import hashlib
import json

import httpx
import pytest

from core.db_connection import get_connection
from kaipanla import full_market
from kaipanla.client import Client
from kaipanla.registry import DATASETS
from kaipanla.service import Service
from kaipanla.store import Store, dumps
from tests.test_kaipanla import fixture

DAY = "2026-11-03"


def master_for(symbols=("600570", "000785", "920001")):
    """Small synthetic identities override the planner, never production sanity."""
    stocks = [{"symbol": symbol, "code": symbol, "ts_code": f"{symbol}.{market}",
               "market": market, "name": f"测试股票{symbol}", "list_status": "L", "cached_at": f"{DAY}T08:00:00+08:00"}
              for symbol, market in zip(symbols, ("SH", "SZ", "BJ"))]
    fingerprint = hashlib.sha256(dumps(stocks).encode()).hexdigest()
    return {"available": True, "ready_for_collection": True, "stocks": stocks,
            "fingerprint": fingerprint, "data_date": DAY, "reason_codes": [], "certified": False}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("KAIPANLA_ENABLED", "1")
    return Store(lambda: get_connection(str(tmp_path / "full-market.sqlite")))


@pytest.fixture
def master(monkeypatch):
    value = master_for()
    monkeypatch.setattr(full_market, "load_a_share_universe", lambda *_args, **_kwargs: deepcopy(value))
    return value


def transport_service(store, *, fail=None, max_requests=None):
    calls = []
    actions = {DATASETS[dataset].action: dataset for dataset in full_market.DATASETS}

    def handler(request):
        params = dict(request.url.params)
        dataset, symbol = actions[params["a"]], params["StockID"]
        assert not {key.lower() for key in params} & {"token", "userid", "deviceid"}
        assert "authorization" not in request.headers and "cookie" not in request.headers
        calls.append((dataset, symbol))
        failure = fail(dataset, symbol) if fail else None
        if failure:
            if type(failure) is int:
                return httpx.Response(failure)
            return httpx.Response(200, json={"errcode": failure if isinstance(failure, str) else "1001"})
        source = "stock_profile_600570" if dataset == "stock_profile" else "stock_plates_600570" if dataset == "stock_plates" else "stock_auction"
        body = fixture(source)
        if dataset != "stock_plates":
            # Explicit synthetic scope substitutions isolate queue orchestration;
            # original upstream body/hash verification is tested separately.
            body["code"] = symbol
        if dataset == "stock_profile":
            body["name"] = f"测试股票{symbol}"
        return httpx.Response(200, json=body)

    client = Client(transport=httpx.MockTransport(handler), pace=0, max_requests=max_requests)
    return Service(store, client), calls


def test_batches_freeze_all_identities_and_resume_without_repeating_success(store, master, monkeypatch):
    monkeypatch.setenv("KAIPANLA_PLATES", "801159")
    monkeypatch.setenv("KAIPANLA_AUCTION_SYMBOLS", "000001")
    service, calls = transport_service(store)
    first = full_market.collect_full_market(service, DAY, max_stocks=1)
    assert first["stock_count"] == 3 and first["total_tasks"] == 9
    assert first["completed_stocks"] == 1 and first["succeeded_tasks"] == 3
    assert first["pending_tasks"] == 6 and first["cursor"] == 1 and first["exit_code"] == 0
    assert {symbol for _, symbol in calls} == {"600570"}
    # A fresh worker/client resumes the persisted queue, not an in-memory cursor.
    worker, next_calls = transport_service(store)
    second = full_market.collect_full_market(worker, DAY, max_stocks=100)
    assert second["collection_complete"] is True and second["status"] == "completed"
    assert second["completed_stocks"] == 3 and second["succeeded_tasks"] == 9
    assert second["remaining_tasks"] == 0 and second["cursor"] == 3
    assert {symbol for _, symbol in next_calls} == {"000785", "920001"}
    assert second["analysis_ready"] is False and second["universe_complete"] is False and second["ready"] is False
    before = len(next_calls)
    final = full_market.collect_full_market(worker, DAY)
    assert len(next_calls) == before and final["completed_at"] == second["completed_at"]
    conn = store.connect()
    try:
        frozen = json.loads(conn.execute("SELECT stocks_json FROM kaipanla_full_market_runs").fetchone()["stocks_json"])
        tasks = conn.execute("SELECT dataset,requested_date FROM kaipanla_full_market_tasks WHERE symbol='600570'").fetchall()
    finally:
        conn.close()
    assert frozen == master["stocks"]
    assert {row["dataset"]: row["requested_date"] for row in tasks} == {"stock_profile": DAY, "stock_plates": None, "auction": DAY}


def test_request_budget_stops_without_marking_unattempted_work_failed(store, master):
    service, calls = transport_service(store)
    first = full_market.collect_full_market(service, DAY, max_requests=2)
    assert len(calls) == 2 and service.client.requests == 2 and service.client.max_requests is None
    assert first["succeeded_tasks"] == 2 and first["failed_tasks"] == 0 and first["pending_tasks"] == 7
    assert first["batch_stop_reason"] == "request_budget_exceeded" and first["exit_code"] == 0
    second = full_market.collect_full_market(service, DAY, max_requests=1)
    assert len(calls) == 3 and calls[-1] == ("auction", "600570")
    assert second["completed_stocks"] == 1 and second["succeeded_tasks"] == 3
    assert second["pending_tasks"] == 6 and second["failed_tasks"] == 0


def test_existing_client_budget_is_not_extended_by_batch_cap(store, master):
    service, calls = transport_service(store, max_requests=1)
    result = full_market.collect_full_market(service, DAY, max_requests=100)
    assert len(calls) == 1 and service.client.max_requests == 1
    assert result["batch_stop_reason"] == "request_budget_exceeded" and result["pending_tasks"] == 8


def test_budget_exhausted_inside_transport_retry_keeps_task_pending(store, master, monkeypatch):
    monkeypatch.setattr("kaipanla.service.time.sleep", lambda _seconds: None)
    service, calls = transport_service(store, fail=lambda _dataset, _symbol: 503, max_requests=1)
    result = full_market.collect_full_market(service, DAY)
    assert len(calls) == 1 and service.client.requests == 1
    assert result["failed_tasks"] == 0 and result["pending_tasks"] == 9
    assert result["batch_stop_reason"] == "request_budget_exceeded" and result["exit_code"] == 0
    conn = store.connect()
    try:
        task = conn.execute("SELECT status,attempts,retryable,reason_code FROM kaipanla_full_market_tasks WHERE symbol='600570' AND dataset='stock_profile'").fetchone()
        assert dict(task) == {"status": "pending", "attempts": 1, "retryable": 1, "reason_code": "request_budget_exceeded"}
    finally:
        conn.close()


def test_failed_tasks_retry_after_unattempted_stocks_and_preserve_successes(store, master, monkeypatch):
    monkeypatch.setattr("kaipanla.service.time.sleep", lambda _seconds: None)
    service, calls = transport_service(store, fail=lambda dataset, symbol: 429 if dataset == "auction" and symbol == "600570" else None)
    first = full_market.collect_full_market(service, DAY, max_stocks=1)
    assert first["failed_tasks"] == 1 and first["succeeded_tasks"] == 2 and first["exit_code"] == 1
    assert first["retryable_failed_tasks"] == 1 and first["nonretryable_failed_tasks"] == 0
    previous = len(calls)
    second = full_market.collect_full_market(service, DAY, max_stocks=1)
    assert {symbol for _, symbol in calls[previous:]} == {"000785"}
    assert second["succeeded_tasks"] == 5 and second["failed_tasks"] == 1
    recovered, retry_calls = transport_service(store)
    done = full_market.collect_full_market(recovered, DAY)
    assert done["collection_complete"] is True
    assert retry_calls.count(("auction", "600570")) == 1
    assert ("stock_profile", "600570") not in retry_calls and ("stock_plates", "600570") not in retry_calls
    conn = store.connect()
    try:
        task = conn.execute("SELECT attempts,status FROM kaipanla_full_market_tasks WHERE symbol='600570' AND dataset='auction'").fetchone()
        assert task["attempts"] == 2 and task["status"] == "succeeded"
    finally:
        conn.close()


def test_permanent_parameter_error_is_not_retried_but_other_stocks_continue(store, master):
    service, calls = transport_service(store, fail=lambda dataset, symbol: "1020" if dataset == "auction" and symbol == "600570" else None)
    first = full_market.collect_full_market(service, DAY, max_stocks=1)
    assert first["nonretryable_failed_tasks"] == 1 and first["blocked_tasks"] == 1
    assert first["retryable_failed_tasks"] == 0 and first["circuit_breakers"] == []
    second = full_market.collect_full_market(service, DAY)
    assert second["completed_stocks"] == 2 and second["succeeded_tasks"] == 8 and second["failed_tasks"] == 1
    assert calls.count(("auction", "600570")) == 1
    assert second["analysis_ready"] is False and second["collection_complete"] is False
    again = full_market.collect_full_market(service, DAY)
    assert again["batch_attempted_tasks"] == 0 and len(calls) == 9


def test_auth_wall_opens_daily_dataset_circuit_and_does_not_repeat_other_symbols(store, master):
    service, calls = transport_service(store, fail=lambda dataset, _symbol: dataset == "auction")
    first = full_market.collect_full_market(service, DAY)
    assert first["status"] == "restricted" and first["reason_code"] == "source_auth_restricted"
    assert first["failed_tasks"] == 1 and first["succeeded_tasks"] == 6 and first["pending_tasks"] == 2
    assert first["blocked_tasks"] == 3 and len(first["circuit_breakers"]) == 1
    assert first["circuit_breakers"][0]["dataset"] == "auction"
    assert first["circuit_breakers"][0]["trigger_code"] == "auth_required"
    assert sum(dataset == "auction" for dataset, _symbol in calls) == 1
    worker, next_calls = transport_service(store)
    second = full_market.collect_full_market(worker, DAY)
    assert second["batch_attempted_tasks"] == 0 and next_calls == []
    assert full_market.queue_status(store, DAY)["circuit_breakers"] == second["circuit_breakers"]


def test_changed_master_restarts_today_scope_without_failing_or_crediting_old_successes(store, master):
    service, calls = transport_service(store)
    complete = full_market.collect_full_market(service, DAY)
    assert complete["collection_complete"] is True and complete["exit_code"] == 0
    removed = master["stocks"].pop()["symbol"]
    master["fingerprint"] = "changed-source-fingerprint"
    watched = full_market.queue_status(store, DAY)
    assert watched["status"] == "scope_changed" and watched["exit_code"] == 1
    assert watched["frozen_run_complete"] is True and watched["collection_complete"] is False
    assert watched["stock_count"] == 3 and watched["current_stock_count"] == 2
    assert watched["source_fingerprint"] == complete["source_fingerprint"]
    conn = store.connect()
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM kaipanla_full_market_runs").fetchone()["n"] == 1
    finally:
        conn.close()
    before = len(calls)
    report = full_market.collect_full_market(service, DAY)
    assert report["status"] == "completed" and report["exit_code"] == 0
    assert report["restart_reason"] == "replaced_frozen_scope"
    assert report["stock_count"] == 2 and report["succeeded_tasks"] == 6 and report["collection_complete"] is True
    assert report["run_id"] != complete["run_id"] and report["source_fingerprint"] == "changed-source-fingerprint"
    assert len(calls) == before + 6 and {symbol for _, symbol in calls[before:]} == {"600570", "000785"}
    assert removed not in {symbol for _, symbol in calls[before:]}
    conn = store.connect()
    try:
        row = conn.execute("SELECT run_id, source_fingerprint, stock_count FROM kaipanla_full_market_runs").fetchone()
        assert dict(row) == {"run_id": report["run_id"], "source_fingerprint": "changed-source-fingerprint", "stock_count": 2}
        assert conn.execute("SELECT COUNT(*) AS n FROM kaipanla_full_market_tasks WHERE symbol=?", (removed,)).fetchone()["n"] == 0
    finally:
        conn.close()
    again = full_market.collect_full_market(service, DAY)
    assert len(calls) == before + 6 and "restart_reason" not in again and again["exit_code"] == 0
    assert full_market.queue_status(store, DAY)["status"] == "completed"


@pytest.mark.parametrize("stored_count", [1794385177.4357054, 1794385177])
def test_timestamp_stock_count_resumes_same_scope_without_repeating_successes(store, master, stored_count):
    service, calls = transport_service(store)
    first = full_market.collect_full_market(service, DAY, max_stocks=1)
    assert first["succeeded_tasks"] == 3 and first["exit_code"] == 0 and first["stock_count"] == 3
    conn = store.connect()
    try:
        conn.execute("UPDATE kaipanla_full_market_runs SET stock_count=?", (stored_count,))
        conn.commit()
        assert conn.execute("SELECT stock_count FROM kaipanla_full_market_runs").fetchone()["stock_count"] == stored_count
    finally:
        conn.close()
    before = len(calls)
    second = full_market.collect_full_market(service, DAY, max_stocks=1)
    assert second["status"] != "scope_changed" and second["exit_code"] == 0
    assert second["restart_reason"] == "repaired_frozen_stock_count"
    assert second["stock_count"] == 3 and second["run_id"] == first["run_id"]
    assert second["succeeded_tasks"] == 6 and {symbol for _, symbol in calls[before:]} == {"000785"}
    assert ("stock_profile", "600570") not in calls[before:]
    conn = store.connect()
    try:
        assert conn.execute("SELECT stock_count FROM kaipanla_full_market_runs").fetchone()["stock_count"] == 3
    finally:
        conn.close()


def test_replaced_scope_still_fails_the_cron_when_the_new_batch_has_real_errors(store, master):
    service, _calls = transport_service(store)
    full_market.collect_full_market(service, DAY, max_stocks=1)
    master["stocks"].pop()
    master["fingerprint"] = "changed-source-fingerprint"
    failing, fail_calls = transport_service(store, fail=lambda dataset, _symbol: "1020" if dataset == "auction" else None)
    report = full_market.collect_full_market(failing, DAY, max_stocks=1)
    assert report["restart_reason"] == "replaced_frozen_scope"
    assert report["status"] != "scope_changed" and report["exit_code"] == 1
    assert report["stock_count"] == 2 and report["failed_tasks"] == 1 and report["nonretryable_failed_tasks"] == 1
    assert fail_calls.count(("auction", "600570")) == 1


def test_unusable_frozen_list_restarts_without_becoming_a_cron_failure(store, master):
    service, calls = transport_service(store)
    first = full_market.collect_full_market(service, DAY, max_stocks=1)
    conn = store.connect()
    try:
        conn.execute("UPDATE kaipanla_full_market_runs SET stocks_json=?, stock_count=?", ("not-json", 1794385177.4357054))
        conn.commit()
    finally:
        conn.close()
    before = len(calls)
    report = full_market.collect_full_market(service, DAY)
    assert report["restart_reason"] == "replaced_unusable_frozen_run" and report["exit_code"] == 0
    assert report["status"] == "completed" and report["stock_count"] == 3
    assert len(calls) == before + 9 and {symbol for _, symbol in calls[before:]} == {"600570", "000785", "920001"}
    conn = store.connect()
    try:
        row = conn.execute("SELECT stock_count, stocks_json FROM kaipanla_full_market_runs WHERE run_id=?", (first["run_id"],)).fetchone()
        assert row["stock_count"] == 3 and len(json.loads(row["stocks_json"])) == 3
        task = conn.execute("SELECT attempts FROM kaipanla_full_market_tasks WHERE run_id=? AND symbol='600570' AND dataset='stock_profile'", (first["run_id"],)).fetchone()
        assert task["attempts"] == 1
    finally:
        conn.close()


def test_unready_master_does_not_replace_an_existing_frozen_run(store, master):
    service, calls = transport_service(store)
    done = full_market.collect_full_market(service, DAY)
    master.update(ready_for_collection=False, reason_codes=["stock_master_stale"], fingerprint="changed-source-fingerprint")
    blocked = full_market.collect_full_market(service, DAY)
    assert blocked["status"] == "blocked" and blocked["reason_code"] == "stock_master_not_ready"
    assert blocked["exit_code"] == 1 and len(calls) == 9
    conn = store.connect()
    try:
        row = conn.execute("SELECT run_id, stock_count, source_fingerprint FROM kaipanla_full_market_runs").fetchone()
        assert row["run_id"] == done["run_id"] and row["stock_count"] == 3
        assert row["source_fingerprint"] == done["source_fingerprint"]
    finally:
        conn.close()


@pytest.mark.parametrize("reason", ["stock_master_unavailable", "stock_master_stale", "stock_master_identity_invalid", "stock_master_below_sanity_threshold"])
def test_unready_master_never_creates_queue_or_calls_upstream(store, master, reason):
    master.update(ready_for_collection=False, reason_codes=[reason])
    service, calls = transport_service(store)
    result = full_market.collect_full_market(service, DAY)
    assert result["status"] == "blocked" and result["master_reason_codes"] == [reason]
    assert result["run_id"] is None and calls == []
    assert full_market.queue_status(store, DAY)["status"] == "not_started"


def test_real_small_master_is_rejected_without_test_planner_override(store):
    conn = store.connect()
    try:
        conn.execute("CREATE TABLE a_stock_basic (ts_code TEXT,name TEXT,list_status TEXT,cached_at TEXT)")
        conn.execute("INSERT INTO a_stock_basic VALUES (?,?,?,?)", ("600570.SH", "恒生电子", "L", f"{DAY}T08:00:00+08:00"))
        conn.commit()
    finally:
        conn.close()
    service, calls = transport_service(store)
    result = full_market.collect_full_market(service, DAY)
    assert result["status"] == "blocked" and "stock_master_below_sanity_threshold" in result["master_reason_codes"]
    assert calls == []


def test_missing_calendar_blocks_default_date_before_queue_initialization(store, master, monkeypatch):
    service, calls = transport_service(store)
    monkeypatch.setattr(full_market, "calendar_date", lambda *_args, **_kwargs: None)
    result = full_market.collect_full_market(service)
    assert result["status"] == "blocked" and result["reason_code"] == "calendar_unavailable" and calls == []
    monkeypatch.setattr(full_market, "calendar_date", lambda *_args, **kwargs: DAY if kwargs["deadline_hour"] == 16 else None)
    assert full_market.collect_full_market(service, max_stocks=1)["data_date"] == DAY


def test_lease_busy_or_lost_never_runs_unprotected_requests(store, master, monkeypatch):
    owner = store.acquire()
    service, calls = transport_service(store)
    try:
        assert full_market.collect_full_market(service, DAY)["status"] == "busy" and calls == []
    finally:
        store.release(owner)
    monkeypatch.setattr(store, "renew", lambda _owner: False)
    result = full_market.collect_full_market(service, DAY)
    assert result["batch_stop_reason"] == "collector_lease_lost" and calls == []
    assert result["pending_tasks"] == 9 and result["failed_tasks"] == 0 and result["exit_code"] == 1


def test_interrupted_running_task_resumes_after_process_restart(store, master, monkeypatch):
    service, _ = transport_service(store)
    monkeypatch.setattr(service, "refresh", lambda *_args, **_kwargs: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        full_market.collect_full_market(service, DAY)
    interrupted = full_market.queue_status(store, DAY)
    assert interrupted["running_tasks"] == 1 and interrupted["succeeded_tasks"] == 0
    worker, calls = transport_service(store)
    resumed = full_market.collect_full_market(worker, DAY)
    assert resumed["collection_complete"] is True and len(calls) == 9
    assert resumed["running_tasks"] == 0 and resumed["failed_tasks"] == 0


def test_queue_status_never_collects_or_initializes_queue(store, master):
    report = full_market.queue_status(store, DAY)
    assert report["status"] == "not_started" and report["analysis_ready"] is False
    conn = store.connect()
    try:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='kaipanla_full_market_runs'").fetchone() is None
    finally:
        conn.close()


@pytest.mark.parametrize("kwargs", [{"max_stocks": 0}, {"max_stocks": 101}, {"max_stocks": True}, {"max_requests": 0}, {"max_requests": 1001}])
def test_invalid_batch_budgets_are_rejected(store, master, kwargs):
    service, calls = transport_service(store)
    with pytest.raises(ValueError):
        full_market.collect_full_market(service, DAY, **kwargs)
    assert calls == []
