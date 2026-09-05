"""Unit tests for the dashboard-owned quality aggregation contract."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

from api import alerts, quality


def _board_payload() -> dict:
    return {
        "generated_at": "2026-09-02 10:00:00+08:00",
        "benchmark_date": "20260901",
        "domains": [
            {
                "key": "a_stock",
                "label": "A股行情",
                "icon": "🇨🇳",
                "sources": [
                    {
                        "table": "daily_kline",
                        "time_col": "trade_date",
                        "rows": 100,
                        "date_max": "20260901",
                        "status": "ok",
                        "lag_days": 0,
                        "label": "正常",
                    },
                    {
                        "table": "stale_table",
                        "time_col": "trade_date",
                        "rows": 20,
                        "date_max": "20260820",
                        "status": "missing",
                        "lag_days": 12,
                        "label": "滞后12天",
                    },
                ],
            }
        ],
        "tasks": [
            {
                "id": 7,
                "source_id": "stale_table",
                "schedule_state": "enabled",
                "last_run_status": "failed",
                "last_run": "2026-09-02",
            }
        ],
        "failed_tasks": [
            {
                "id": "ops-job-9",
                "task_source": "ops_job",
                "task_label": "backfill · daily_kline",
                "last_run_status": "failed",
                "last_run": "2026-09-02 09:00:00",
                "failed_at": "2026-09-02 09:01:00",
                "active_failure": True,
            }
        ],
        "health": {
            "probed_at": "2026-09-02T10:00:00+08:00",
            "duration_sec": 0.2,
            "total": 10,
            "ok_200": 9,
            "http_4xx": 1,
            "http_5xx": 0,
            "timeout": 0,
            "ok_ratio": 0.9,
        },
    }


def _quality_report_payload() -> dict:
    return {
        "run_at": "2026-09-02 09:30:00",
        "dimensions": {
            "coverage": {
                "result": "warn",
                "score": 94,
                "run_at": "2026-09-02 09:30:00",
                "details": {"gap_holes": 2, "gap_tails": 1},
            },
            "freshness": {
                "result": "pass",
                "score": 100,
                "run_at": "2026-09-02 09:30:00",
                "details": {"lag_days": 0},
            },
            "completeness": {
                "result": "pass",
                "score": 100,
                "run_at": "2026-09-02 09:30:00",
                "details": {"missing_pct": 0},
            },
            "consistency": {
                "result": "pass",
                "score": 100,
                "run_at": "2026-09-02 09:30:00",
                "details": {"invalid_symbol": 0},
            },
            "interruption": {
                "result": "pass",
                "score": 100,
                "run_at": "2026-09-02 09:30:00",
                "details": {"stale_count": 0},
            },
        },
        "alerts_pending": 2,
    }


@pytest.fixture
def quality_client(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(quality.router)
    monkeypatch.setattr(quality, "FIN_DATA_URL", "http://fin-data.test")
    monkeypatch.setattr(quality, "IFUND_URL", "http://ifund.test")
    monkeypatch.setattr(alerts, "QUALITY_ALERTS_PATH", tmp_path / "quality-alerts.json")
    alerts.reset_quality_alerts_for_test()
    quality.clear_quality_cache()
    yield TestClient(app)
    quality.clear_quality_cache()
    alerts.reset_quality_alerts_for_test()


def test_quality_overview_normalizes_sources_and_keeps_evidence(
    quality_client, monkeypatch
):
    calls = []

    async def fake_fetch(_client, url, headers=None):
        calls.append((url, headers or {}))
        if url.endswith("/api/stats"):
            data = {"funds": 12, "fund_nav_latest": "2026-09-02"}
        elif url.endswith("data-board/overview"):
            data = _board_payload()
        elif url.endswith("quality/report"):
            data = _quality_report_payload()
        else:
            data = {"items": [{"id": 31, "check_type": "coverage", "result": "warn"}]}
        return {
            "ok": True,
            "status_code": 200,
            "data": data,
            "elapsed_ms": 20,
            "fetched_at": "2026-09-02T10:00:00+08:00",
        }

    monkeypatch.setattr(quality, "_fetch_json", fake_fetch)
    response = quality_client.get("/api/quality/overview")
    assert response.status_code == 200
    body = response.json()

    assert body["protocol_version"] == "quality-overview.v1"
    assert body["dimensions"] == list(quality.QUALITY_DIMENSIONS)
    assert body["summary"]["status"] == "critical"
    assert body["failure_queue"]["total"] >= 3
    assert len(calls) == 4
    assert all(
        "X-Fin-Data-Token" not in headers or headers["X-Fin-Data-Token"]
        for _, headers in calls
    )

    stale = next(item for item in body["datasets"] if item["dataset"] == "stale_table")
    assert stale["status"] == "critical"
    assert stale["metrics"]["freshness"]["value"] == 12
    assert stale["evidence"]
    assert stale["report_age_seconds"] is not None

    quality_item = next(
        item for item in body["datasets"] if item["dataset"] == "daily_kline_quality"
    )
    assert quality_item["status"] == "warn"
    assert quality_item["metrics"]["coverage"]["status"] == "warn"
    assert quality_item["metrics"]["format"]["status"] == "unknown"
    assert body["source_status"][1]["endpoint"].endswith("data-board/overview")
    assert body["failed_tasks"][0]["id"] == "ops-job-9"
    assert body["alerts"]


def test_failure_cache_is_short_and_marked_degraded(quality_client, monkeypatch):
    calls = []

    async def failed_fetch(_client, url, headers=None):
        calls.append(url)
        return {
            "ok": False,
            "status_code": 503,
            "error": "upstream unavailable",
            "elapsed_ms": 8,
            "fetched_at": "2026-09-02T10:00:00+08:00",
        }

    monkeypatch.setattr(quality, "_fetch_json", failed_fetch)
    first = quality_client.get("/api/quality/overview").json()
    second = quality_client.get("/api/quality/overview").json()
    assert first["cache"]["state"] == "degraded"
    assert first["cache"]["stale"] is True
    assert first["cache"]["ttl_seconds"] == quality.CACHE_TTL_FAIL_SECONDS
    assert second["cache"]["age_seconds"] >= 0
    assert len(calls) == 4

    quality._cache["stored_at"] -= quality.CACHE_TTL_FAIL_SECONDS + 1
    quality_client.get("/api/quality/overview")
    assert len(calls) == 8


def test_quality_alerts_deduplicate_escalate_and_recover(tmp_path, monkeypatch):
    path = tmp_path / "alerts.json"
    monkeypatch.setattr(alerts, "QUALITY_ALERTS_PATH", path)
    alerts.reset_quality_alerts_for_test()
    observation = {
        "key": "fin-data/table/daily_kline",
        "source": "fin-data",
        "dataset": "daily_kline",
        "title": "日线",
        "detail": "滞后",
    }

    first = alerts.record_quality_observations(
        [{**observation, "level": "warn"}], observed_keys={observation["key"]}
    )
    same = alerts.record_quality_observations(
        [{**observation, "level": "warn"}], observed_keys={observation["key"]}
    )
    escalated = alerts.record_quality_observations(
        [{**observation, "level": "critical"}], observed_keys={observation["key"]}
    )
    recovered = alerts.record_quality_observations(
        [], observed_keys={observation["key"]}
    )

    assert [item["event"] for item in first] == ["alert"]
    assert same == []
    assert [item["event"] for item in escalated] == ["alert"]
    assert [item["event"] for item in recovered] == ["recovered"]
    assert path.exists()
    history = alerts.list_quality_alerts(limit=10)
    assert {item["event"] for item in history} == {"alert", "recovered"}
    assert not alerts.list_quality_alerts(limit=10, active_only=True)
