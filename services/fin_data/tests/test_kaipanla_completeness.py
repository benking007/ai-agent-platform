"""Monitor must fail closed when a successful pool has no complete coverage proof."""
from __future__ import annotations

from datetime import datetime

import pytest

from core.db_connection import get_connection
from kaipanla import health
from kaipanla.analysis import SECTIONS
from kaipanla.service import TZ
from kaipanla.store import Store

DAY = "2026-11-02"
NOW = datetime(2026, 11, 3, 12, tzinfo=TZ).timestamp()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("KAIPANLA_ENABLED", "1")
    return Store(lambda: get_connection(str(tmp_path / "completeness.sqlite")))


def scopes():
    tags = sorted(set().union(*(features for _, features in SECTIONS.values())) - {"3", "20"})
    return [("tags", "801159"), ("members", "801159"), ("institution_ranking", "801159"),
            *[("tag_stocks", f"801159:{tag}") for tag in tags],
            ("dragon_tiger", "market"), ("auction", "600570")]


def seed(store, dataset, scope, *, mutate=None, details=None, now=NOW, state="healthy"):
    # Synthetic certification tests only. Real collectors must earn each claim;
    # these values are never used as source evidence or committed as fixtures.
    payload = {"data_date": None if dataset == "tags" else DAY,
               "row_count": 1, "upstream_total": 1, "is_complete": True,
               "universe_complete": True, "semantic_status": "verified", "semantic_warnings": [],
               "evidence_ids": ["synthetic-test-evidence"], "items": [{"symbol": "600570", "name": "测试"}]}
    if mutate:
        mutate(payload)
    store.record(dataset, scope, None if dataset == "tags" else DAY, payload=payload,
                 details=payload if details is None else details, state=state, now=now)


def report(store):
    return health.monitor(store, now=NOW, expected_date=DAY)


def seed_all(store, monkeypatch):
    monkeypatch.setattr(health, "configured_scopes", scopes)
    for dataset, scope in scopes():
        seed(store, dataset, scope)


def test_sample_pool_success_never_implies_analysis_ready(store, monkeypatch):
    monkeypatch.setattr(health, "configured_scopes", lambda: [("institution_ranking", "801159")])
    seed(store, "institution_ranking", "801159", mutate=lambda payload: payload.pop("universe_complete"))
    data = report(store)
    assert data["collection_ready"] is True and data["health"]["collection"]["ready"] is True
    assert data["ready"] is False and data["ready_for"] == "stock_deep_analysis"
    assert data["health"]["analysis"]["status"] == "not_ready"
    assert data["coverage"]["scope_level"] == "scoped_pools" and data["coverage"]["full_market"] is False
    assert data["coverage"]["certified_scopes"] == 0
    assert "universe_coverage_unverified" in data["datasets"][0]["completeness_reasons"]
    assert any(alert["code"] == "analysis_coverage_incomplete" for alert in data["alerts"])


def test_all_research_dimensions_can_be_ready_with_complete_proof(store, monkeypatch):
    seed_all(store, monkeypatch)
    data = report(store)
    assert data["ready"] is True and data["health"]["analysis"]["ready"] is True
    assert data["coverage"]["full_market"] is True
    assert data["coverage"]["certified_scopes"] == len(scopes()) - 1
    assert data["health"]["analysis"]["completeness"]["missing_reasons"] == []


@pytest.mark.parametrize("key,value,reason", [
    ("universe_complete", None, "universe_coverage_unverified"),
    ("is_complete", None, "pagination_completeness_unverified"),
    ("semantic_status", None, "field_contract_unverified"),
    ("semantic_warnings", ["unverified_units"], "field_contract_unverified"),
    ("data_date", "2026-10-30", "snapshot_date_mismatch"),
    ("evidence_ids", [], "coverage_evidence_missing"),
    ("upstream_total", 2, "pagination_count_unverified"),
])
def test_missing_proof_in_one_required_feature_blocks_readiness(store, monkeypatch, key, value, reason):
    seed_all(store, monkeypatch)
    seed(store, "tag_stocks", "801159:8", mutate=lambda payload: payload.update({key: value}))
    data = report(store)
    assert data["collection_ready"] is True and data["ready"] is False
    item = next(item for item in data["datasets"] if item["scope"] == "801159:8")
    assert reason in item["completeness_reasons"]
    assert data["health"]["analysis"]["completeness"]["missing_sections"] == ["income"]


def test_disabling_tags_does_not_reduce_required_analysis_contract(store, monkeypatch):
    seed_all(store, monkeypatch)
    reduced = [pair for pair in scopes() if pair[0] != "tag_stocks"]
    monkeypatch.setattr(health, "configured_scopes", lambda: reduced)
    data = report(store)
    assert data["collection_ready"] is True and data["ready"] is False
    missing = data["health"]["analysis"]["completeness"]["missing_reasons"]
    assert {item["feature"] for item in missing} >= {"7", "8", "9", "17", "69"}
    assert all(item["reason_codes"] == ["not_configured"] for item in missing)


def test_failed_latest_attempt_and_expired_snapshot_block_readiness(store, monkeypatch):
    seed_all(store, monkeypatch)
    good = report(store)
    seed(store, "tag_stocks", "801159:8", now=NOW - 86401)
    expired = report(store)
    assert expired["ready"] is False and expired["state_token"] != good["state_token"]
    seed(store, "tag_stocks", "801159:8")
    assert report(store)["state_token"] == good["state_token"]
    store.record("tag_stocks", "801159:8", DAY, state="failed", reason_code="network_error", now=NOW)
    failed = report(store)
    assert failed["ready"] is False
    item = next(item for item in failed["datasets"] if item["scope"] == "801159:8")
    assert "latest_collection_not_healthy" in item["completeness_reasons"]


def test_ingestion_details_cannot_certify_incomplete_cached_payload(store, monkeypatch):
    seed_all(store, monkeypatch)
    seed(store, "tag_stocks", "801159:8", mutate=lambda payload: payload.pop("universe_complete"),
         details={"universe_complete": True, "data_date": DAY, "is_complete": True})
    assert report(store)["ready"] is False


def test_empty_configuration_and_missing_calendar_never_report_ready(store, monkeypatch):
    monkeypatch.setattr(health, "configured_scopes", lambda: [])
    empty = report(store)
    assert empty["status"] == "not_checked" and empty["ready"] is False and empty["collection_ready"] is False
    seed_all(store, monkeypatch)
    monkeypatch.setattr(health, "calendar_date", lambda *_args, **_kwargs: None)
    missing_calendar = health.monitor(store, now=NOW)
    assert missing_calendar["ready"] is False and missing_calendar["calendar_status"] == "unavailable"
