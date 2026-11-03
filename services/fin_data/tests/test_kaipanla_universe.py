"""Synthetic inventory/coverage contracts; no market data or upstream calls."""
from __future__ import annotations

from datetime import datetime
import pytest

from core.db_connection import get_connection
from kaipanla import universe
from kaipanla.registry import DATASETS
from kaipanla.service import TZ
from kaipanla.store import Store

DAY = "2026-11-02"
NOW = datetime(2026, 11, 3, 12, tzinfo=TZ).timestamp()
STAMP = "2026-11-02 18:00:00"


@pytest.fixture
def store(tmp_path):
    return Store(lambda: get_connection(str(tmp_path / "universe.sqlite")))


def master(store, rows=None):
    # Deliberately synthetic master table, not production master evidence.
    conn = store.connect()
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS a_stock_basic (ts_code TEXT,name TEXT,list_status TEXT,cached_at TEXT)")
        conn.executemany("INSERT INTO a_stock_basic VALUES (?,?,?,?)", rows or [
            ("600570.SH", "Synthetic SH", "L", STAMP),
            ("000001.SZ", "Synthetic SZ", "L", STAMP),
            ("920001.BJ", "Synthetic BJ", "P", STAMP),
        ])
        conn.commit()
    finally:
        conn.close()


def snapshot(store, dataset="tag_stocks", scope="801159:8", symbols=("600570",), *, day=DAY,
             payload_day=DAY, mutate=None, now=NOW, state="healthy"):
    payload = {"data_date": payload_day, "row_count": len(symbols), "upstream_total": len(symbols),
               "is_complete": True, "universe_complete": True, "semantic_status": "verified", "semantic_warnings": [],
               "evidence_ids": ["synthetic-not-source-evidence"], "source": "kaipanla",
               "items": [{"symbol": symbol, "name": "Synthetic"} for symbol in symbols]}
    if mutate:
        mutate(payload)
    store.record(dataset, scope, day, payload=payload, details=payload, state=state, now=now)


def report(store, **kwargs):
    return universe.coverage_report(store, DAY, now=NOW, **kwargs)


def test_missing_and_empty_master_cannot_invent_denominator(store):
    missing = report(store)
    assert missing["status"] == "unavailable" and missing["coverage"]["denominator"] is None
    assert missing["universe"]["reason_codes"] == ["stock_master_unavailable"]
    conn = store.connect()
    conn.execute("CREATE TABLE a_stock_basic (ts_code TEXT,name TEXT,list_status TEXT,cached_at TEXT)")
    conn.close()
    empty = report(store)
    assert empty["coverage"]["denominator"] is None
    assert "stock_master_empty" in empty["reason_codes"]


def test_master_identity_filters_funds_bonds_delisted_and_foreign_rows(store):
    master(store, [
        ("600570.SH", "Synthetic stock", "L", STAMP), ("000001.SZ", "Synthetic paused", "P", STAMP),
        ("920001.BJ", "Synthetic BJ", "L", STAMP), ("600001.SH", "Delisted", "D", STAMP),
        ("510300.SH", "ETF", "L", STAMP), ("110001.SH", "Bond", "L", STAMP),
        ("200001.SZ", "B share", "L", STAMP), ("00700.HK", "HK", "L", STAMP),
        ("AAPL.US", "US", "L", STAMP), ("600002", "Suffix missing", "L", STAMP),
        ("garbage600003.SH", "Malformed", "L", STAMP), ("600004.SH", None, "L", STAMP),
    ])
    data = report(store)
    assert data["coverage"]["denominator"] == 3
    assert {item["ts_code"] for item in data["items"]} == {"600570.SH", "000001.SZ", "920001.BJ"}
    assert "stock_master_identity_invalid" in data["universe"]["reason_codes"]
    assert data["universe"]["ready_for_collection"] is False and data["ready"] is False
    assert data["coverage"]["per_market"]["BJ"]["denominator"] == 1


@pytest.mark.parametrize("stamp,reason", [
    ("2026-10-01 18:00:00", "stock_master_stale"),
    ("2026-11-03 08:00:00", "stock_master_after_target_date"),
    (None, "stock_master_freshness_unknown"),
    ("not-a-date", "stock_master_freshness_unknown"),
])
def test_stale_or_wrong_asof_inventory_is_uncertified(store, stamp, reason):
    master(store, [("600570.SH", "Synthetic", "L", stamp)])
    data = universe.load_a_share_universe(store, DAY, now=NOW)
    assert data["available"] is True and data["ready_for_collection"] is False and data["certified"] is False
    assert reason in data["reason_codes"]


def test_fresh_sane_master_can_plan_collection_but_is_not_full_market_proof(store):
    rows = [(f"{600000 + i:06d}.SH", f"Synthetic SH {i}", "L", STAMP) for i in range(2000)]
    rows += [("302132.SZ" if i == 0 else f"{i:06d}.SZ", f"Synthetic SZ {i}", "L", STAMP) for i in range(2000)]
    rows += [("920001.BJ", "Synthetic BJ", "P", STAMP)]
    master(store, rows)
    data = universe.load_a_share_universe(store, DAY, now=NOW)
    assert data["ready_for_collection"] is True and data["reason_codes"] == []
    assert data["candidate_count"] == 4001 and data["certified"] is False
    assert any(stock["ts_code"] == "302132.SZ" for stock in data["stocks"])
    assert data["certification_reasons"] == ["stock_master_full_run_manifest_missing"]
    first_fingerprint = data["fingerprint"]
    conn = store.connect()
    conn.execute("UPDATE a_stock_basic SET cached_at=?", ("2026-11-02 19:00:00",))
    conn.commit()
    conn.close()
    assert universe.load_a_share_universe(store, DAY, now=NOW)["fingerprint"] == first_fingerprint


def test_pool_rows_are_observations_not_feature_or_global_completeness(store):
    master(store)
    snapshot(store, symbols=("600570", "000001", "510300", "00700.HK"))
    snapshot(store, dataset="auction", scope="600570", symbols=("600570", "600570"))
    data = report(store)
    assert data["coverage"]["denominator"] == 3 and data["coverage"]["observed_stocks"] == 2
    assert data["coverage"]["missing_stocks"] == 1 and data["coverage"]["certified_stocks"] == 0
    assert data["coverage"]["outside_universe_count"] == 2
    assert data["ready"] is False and data["full_market"] is False and data["universe_complete"] is False
    stock = next(item for item in data["items"] if item["symbol"] == "600570")
    assert stock["observed_sections"] == ["income", "auction"]
    assert stock["observed_scope_count"] == 2 and stock["status"] == "observed_uncertified"
    assert stock["certified"] is False and "growth" in stock["missing_sections"]
    missing = next(item for item in data["items"] if item["symbol"] == "920001")
    assert missing["status"] == "not_observed" and len(missing["missing_sections"]) == 10
    assert data["support_status"]["HK"] == data["support_status"]["US"] == "not_verified"


def test_wrong_date_and_other_source_snapshots_do_not_count(store):
    master(store)
    snapshot(store, day="2026-10-30", payload_day=DAY)
    snapshot(store, payload_day="2026-10-30")
    snapshot(store, dataset="auction", scope="600570", mutate=lambda payload: payload.update(source="other_vendor"))
    data = report(store)
    assert data["coverage"]["observed_stocks"] == 0
    assert data["scan"]["snapshot_count"] == 2
    assert "invalid_snapshot_excluded" in data["reason_codes"]


def test_partial_and_unverified_snapshots_retain_observation_with_quality_limits(store):
    master(store)
    snapshot(store, mutate=lambda payload: payload.update(is_complete=False, semantic_status="partial",
             semantic_warnings=["unverified_units"], universe_complete=None), now=NOW - 86401)
    data = report(store)
    assert data["coverage"]["observed_stocks"] == 1 and data["coverage"]["certified_stocks"] == 0
    reasons = data["scope_diagnostics"][0]["reason_codes"]
    assert {"pagination_completeness_unverified", "field_contract_unverified", "universe_coverage_unverified",
            "cache_expired", "feature_full_run_manifest_missing"} <= set(reasons)


def test_pagination_keeps_denominator_and_global_counts_stable(store):
    master(store)
    snapshot(store)
    first, second = report(store, limit=2), report(store, limit=2, offset=2)
    assert first["coverage"] == second["coverage"] and first["next_offset"] == 2
    assert first["returned_count"] == 2 and second["returned_count"] == 1 and second["next_offset"] is None
    assert len({item["symbol"] for item in first["items"] + second["items"]}) == 3


def test_read_budget_is_explicit_and_does_not_silently_claim_full_scan(store, monkeypatch):
    master(store)
    snapshot(store)
    snapshot(store, dataset="auction", scope="600570")
    monkeypatch.setattr(universe, "MAX_SNAPSHOTS", 1)
    data = report(store)
    assert data["scan"]["truncated"] is True and "snapshot_read_budget_exceeded" in data["reason_codes"]
    assert data["coverage"]["observation_basis"] == "scan_lower_bound" and data["ready"] is False
    monkeypatch.setattr(universe, "MAX_SNAPSHOTS", 10)
    monkeypatch.setattr(universe, "MAX_SCAN_BYTES", 1)
    data = report(store)
    assert data["scan"]["truncated"] is True and "snapshot_byte_budget_exceeded" in data["reason_codes"]


def test_query_count_is_constant_in_stock_count_and_get_does_not_write(store):
    master(store)
    snapshot(store)
    statements = []
    original = store.connection
    def tracked_connection():
        conn = original()
        conn._conn.set_trace_callback(statements.append)
        return conn
    store.connection = tracked_connection
    report(store)
    selects = [statement for statement in statements if statement.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 2
    assert sum("FROM kaipanla_snapshots" in statement for statement in selects) == 1
    assert not any(statement.lstrip().upper().startswith(("INSERT", "UPDATE", "CREATE", "DELETE")) for statement in statements)


@pytest.mark.parametrize("limit,offset", [(0, 0), (101, 0), (True, 0), (1, -1)])
def test_invalid_pagination_rejected(store, limit, offset):
    with pytest.raises(ValueError, match="invalid_pagination"):
        report(store, limit=limit, offset=offset)


def test_dateless_stock_plates_only_observed_on_fetched_bjt_date(store, monkeypatch):
    master(store)
    # The direct source module is installed by the parallel source adapter task.
    # Register a synthetic dataset stub here to test just read-only coverage.
    monkeypatch.setattr(universe, "validate_scope", lambda *_: None)
    original = DATASETS["auction"]
    monkeypatch.setitem(DATASETS, "stock_plates", original)
    midday = datetime(2026, 11, 2, 12, tzinfo=TZ).timestamp()
    snapshot(store, dataset="stock_plates", scope="600570", day=None, payload_day=None, now=midday)
    data = report(store)
    assert data["coverage"]["observed_stocks"] == 1
    stock = next(item for item in data["items"] if item["symbol"] == "600570")
    assert stock["observed_sections"] == ["themes"]
    assert "snapshot_date_mismatch" in data["scope_diagnostics"][0]["reason_codes"]
    assert data["coverage"]["certified_stocks"] == 0
    tomorrow = universe.coverage_report(store, "2026-11-03", now=NOW)
    assert tomorrow["coverage"]["observed_stocks"] == 0
