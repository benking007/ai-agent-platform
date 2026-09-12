"""with_pct 过滤交叉命中与区间收成单日的可观测性。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from core._timeutil import BJ_TZ
from factors.service import (
    FactorCacheStore,
    FactorCatalog,
    TushareFactorService,
    _filter_rows_by_ts_codes,
    _ts_code_match_keys,
    _ts_code_row_matches,
)

CATALOG_ITEMS = [
    {
        "factor_name": "pegh5",
        "factor_type": "Value",
        "factor_desc": "PEGH5",
        "enabled": True,
    }
]


def _collision_market_rows(trade_date: str = "20260904") -> list[dict]:
    return [
        {
            "factor_name": "pegh5",
            "ts_code": "000001.SZ",
            "trade_date": trade_date,
            "factor_value": 1,
        },
        {
            "factor_name": "pegh5",
            "ts_code": "000001.SH",
            "trade_date": trade_date,
            "factor_value": 2,
        },
        {
            "factor_name": "pegh5",
            "ts_code": "000002.SZ",
            "trade_date": trade_date,
            "factor_value": 3,
        },
    ]


def _make_service(tmp_path: Path, call_fn) -> TushareFactorService:
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(
        json.dumps(CATALOG_ITEMS, ensure_ascii=False), encoding="utf-8"
    )
    return TushareFactorService(
        FactorCatalog(catalog_path, call_fn=call_fn, sleep_fn=lambda _: None),
        FactorCacheStore(str(tmp_path / "factor-cache.db")),
        call_fn=call_fn,
        sleep_fn=lambda _: None,
        now_fn=lambda: datetime(2026, 9, 12, 20, 0, tzinfo=BJ_TZ),
    )


def test_match_keys_no_longer_share_bare_code_across_exchanges():
    assert _ts_code_match_keys("000001.SZ") & _ts_code_match_keys("000001.SH") == set()
    assert _ts_code_match_keys("000001.SZ") == {"000001.SZ"}
    assert _ts_code_match_keys("000001") == {"000001"}


def test_filter_suffixed_query_does_not_cross_exchange():
    rows = _collision_market_rows()
    filtered = _filter_rows_by_ts_codes(rows, ["000001.SZ"])
    assert [row["ts_code"] for row in filtered] == ["000001.SZ"]
    assert _ts_code_row_matches("000001.SH", ["000001.SZ"]) is False
    assert _ts_code_row_matches("000001.sz", ["000001.SZ"]) is True


def test_filter_same_sz_suffix_still_hits():
    rows = _collision_market_rows()
    filtered = _filter_rows_by_ts_codes(rows, ["000002.SZ"])
    assert [row["ts_code"] for row in filtered] == ["000002.SZ"]
    both = _filter_rows_by_ts_codes(rows, ["000001.SZ", "000002.SZ"])
    assert [row["ts_code"] for row in both] == ["000001.SZ", "000002.SZ"]


def test_filter_bare_code_still_matches_all_exchanges():
    rows = _collision_market_rows()
    filtered = _filter_rows_by_ts_codes(rows, ["000001"])
    assert [row["ts_code"] for row in filtered] == ["000001.SZ", "000001.SH"]
    both_bare = _filter_rows_by_ts_codes(
        [{"ts_code": "000001", "factor_name": "pegh5", "trade_date": "20260904"}],
        ["000001"],
    )
    assert [row["ts_code"] for row in both_bare] == ["000001"]


def test_with_pct_suffixed_filter_does_not_cross_exchange(tmp_path):
    def fake_call(api_name, **kwargs):
        assert api_name == "factor_value"
        assert "ts_code" not in kwargs
        return _collision_market_rows()

    service = _make_service(tmp_path, fake_call)
    body = service.query_values(
        factor_name="pegh5",
        trade_date="20260904",
        ts_code="000001.SZ",
        with_pct=True,
    )
    assert body["count"] == 1
    assert [item["ts_code"] for item in body["items"]] == ["000001.SZ"]
    assert body["filtered_by"] == "ts_code"
    assert body["pct_cross_date"] == "20260904"


def test_with_pct_same_sz_suffix_still_hits(tmp_path):
    def fake_call(api_name, **kwargs):
        assert api_name == "factor_value"
        return _collision_market_rows()

    service = _make_service(tmp_path, fake_call)
    body = service.query_values(
        factor_name="pegh5",
        trade_date="20260904",
        ts_code="000001.sz,000002.SZ",
        with_pct=True,
    )
    assert [item["ts_code"] for item in body["items"]] == ["000001.SZ", "000002.SZ"]
    assert body["count"] == 2


def test_with_pct_bare_code_does_not_regress(tmp_path):
    def fake_call(api_name, **kwargs):
        assert api_name == "factor_value"
        return _collision_market_rows()

    service = _make_service(tmp_path, fake_call)
    body = service.query_values(
        factor_name="pegh5",
        trade_date="20260904",
        ts_code="000001",
        with_pct=True,
    )
    assert {item["ts_code"] for item in body["items"]} == {"000001.SZ", "000001.SH"}
    assert body["count"] == 2


def test_with_pct_range_fills_pct_cross_date(tmp_path):
    calls: list[dict] = []

    def fake_call(api_name, **kwargs):
        assert api_name == "factor_value"
        calls.append(kwargs)
        assert kwargs.get("trade_date") == "20260904"
        assert "start_date" not in kwargs
        assert "end_date" not in kwargs
        return _collision_market_rows()

    service = _make_service(tmp_path, fake_call)
    body = service.query_values(
        factor_name="pegh5",
        start_date="20260901",
        end_date="20260904",
        with_pct=True,
    )
    assert body["pct_cross_date"] == "20260904"
    assert body["pct_scope"] == "market"
    assert body["count"] == 3
    assert "本次分位实际覆盖 20260904" in body["note"]
    assert "不按 start_date/end_date 逐日分位" in body["note"]
    assert len(calls) == 1


def test_with_pct_range_pct_cross_date_follows_fallback_session(tmp_path):
    def fake_call(api_name, **kwargs):
        if api_name == "trade_cal":
            return [
                {"cal_date": "20260903", "is_open": 1},
                {"cal_date": "20260904", "is_open": 1},
            ]
        assert api_name == "factor_value"
        if kwargs.get("trade_date") == "20260904":
            return []
        return _collision_market_rows("20260903")

    service = _make_service(tmp_path, fake_call)
    body = service.query_values(
        factor_name="pegh5",
        start_date="20260901",
        end_date="20260904",
        with_pct=True,
    )
    assert body["fallback"] is True
    assert body["pct_cross_date"] == "20260903"
    assert "本次分位实际覆盖 20260903" in body["note"]
