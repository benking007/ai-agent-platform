"""job 181 跨服务 CI fixture 的 fin-data 确定性复跑。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import screen_routes
from services.screen_executor import ScreenDataStore, ScreenExecutor
from tests.fixtures.screen import (
    JOB181_DATA_AS_OF,
    JOB181_FIXTURE_NAME,
    JOB181_REQUESTED_AS_OF,
    load_screen_fixture,
)


@pytest.fixture
def job181_client(tmp_path, monkeypatch) -> TestClient:
    db_path = load_screen_fixture(tmp_path / "job181.db", JOB181_FIXTURE_NAME)
    monkeypatch.setattr(
        screen_routes,
        "_executor",
        ScreenExecutor(ScreenDataStore(db_path)),
    )
    app = FastAPI()
    app.include_router(screen_routes.router)
    return TestClient(app)


def test_job181_breakout_20d_fixture_replay(job181_client: TestClient) -> None:
    request = {
        "schema_version": 1,
        "stage": "screen",
        "kind": "screen_only",
        "universe": {"mode": "all"},
        "as_of": JOB181_REQUESTED_AS_OF,
        "logic": "AND",
        "predicates": [
            {
                "field_id": "close_vs_high",
                "op": "gte",
                "window": "20d",
                "unit": "ratio",
                "value": 1,
                "missing": "drop",
            },
            {
                "field_id": "volume_ratio",
                "op": "gt",
                "window": "5d",
                "unit": "ratio",
                "value": 1.5,
                "missing": "drop",
            },
            {
                "field_id": "amplitude_5d",
                "op": "lte",
                "window": "5d",
                "unit": "percent",
                "value": 10,
                "missing": "drop",
            },
        ],
        "sort": {"field_id": "close_vs_high", "direction": "desc"},
        "limit": 100,
        "scope": "A",
    }

    response = job181_client.post("/api/v1/screen/execute", json=request)

    assert response.status_code == 200
    payload = response.json()
    assert payload["as_of"] == JOB181_DATA_AS_OF
    assert payload["resolved_as_of"] == JOB181_DATA_AS_OF
    assert [item["symbol"] for item in payload["results"]] == ["600010.SH"]
    assert {"000011.SZ", "000012.SZ"}.isdisjoint(
        item["symbol"] for item in payload["results"]
    )
    assert payload["results"][0]["evidence"] == pytest.approx(
        {
            "close_vs_high": 106.0 / 105.0,
            "volume_ratio": 1.6,
            "amplitude_5d": 10.0,
        }
    )

    coverage = payload["coverage"]
    assert coverage == {
        "data_as_of": JOB181_DATA_AS_OF,
        "scanned": 3,
        "matched": 1,
        "returned": 1,
        "truncated": False,
        "truncated_count": 0,
        "per_predicate": [
            {
                "field_id": field_id,
                "executed": True,
                "unsupported": False,
                "counts": {"evaluated": 3, "matched": 2, "missing": 0},
                "data_as_of": JOB181_DATA_AS_OF,
            }
            for field_id in ["close_vs_high", "volume_ratio", "amplitude_5d"]
        ],
    }
