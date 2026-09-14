"""派生技术因子：口径、边界、with_pct 分位与白名单。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core._timeutil import BJ_TZ
from factors.derived_factors import (
    CROSS_SECTION_PCT_LOCAL_FACTORS,
    DERIVED_FACTOR_KEYS,
    compute_bb_width,
    compute_derived_values,
    compute_ma_align,
    compute_ma_tightness,
    extract_pro_bars,
)
from factors.pro_tech_factors import reset_dataset_cache_for_test
from factors.service import (
    FactorCacheStore,
    FactorCatalog,
    FactorError,
    TushareFactorService,
    _percent_rank,
)
from routes import tushare_factor_routes

NOW = datetime(2026, 9, 9, 15, 0, tzinfo=BJ_TZ)
PRODUCTION_TUSHARE_CATALOG = (
    Path(__file__).resolve().parents[1] / "factors" / "tushare_factor_catalog.json"
)


def _pro(ts_code: str, trade_date: str, **fields):
    return {"ts_code": ts_code, "trade_date": trade_date, **fields}


def _bars_from_ma_rows(rows):
    return extract_pro_bars(rows)


def test_ma_bull_align_uses_supplied_pro_ma_fields():
    rows = [
        _pro(
            "600519.SH",
            "20260101",
            ma_qfq_5=10,
            ma_qfq_10=9,
            ma_qfq_20=8,
            ma_qfq_60=7,
        ),
        _pro(
            "600519.SH",
            "20260102",
            ma_qfq_5=11,
            ma_qfq_10=10,
            ma_qfq_20=9,
            ma_qfq_60=8,
        ),
    ]
    assert compute_ma_align(_bars_from_ma_rows(rows), bullish=True) == [
        ("20260102", 1.0)
    ]


def test_ma_bear_align_on_falling_stack():
    rows = [
        _pro(
            "000001.SZ",
            "20260101",
            ma_qfq_5=8,
            ma_qfq_10=9,
            ma_qfq_20=10,
            ma_qfq_60=11,
        ),
        _pro(
            "000001.SZ",
            "20260102",
            ma_qfq_5=7,
            ma_qfq_10=8,
            ma_qfq_20=9,
            ma_qfq_60=10,
        ),
    ]
    bars = _bars_from_ma_rows(rows)
    assert compute_ma_align(bars, bullish=False) == [("20260102", 1.0)]
    assert compute_ma_align(bars, bullish=True) == [("20260102", 0.0)]


def test_ma_align_insufficient_history_is_missing_not_zero():
    rows = [
        _pro(
            "600519.SH",
            "20260101",
            ma_qfq_5=11,
            ma_qfq_10=10,
            ma_qfq_20=9,
            ma_qfq_60=8,
        )
    ]
    assert compute_ma_align(_bars_from_ma_rows(rows), bullish=True) == []


def test_ma_align_all_equal_is_computed_zero():
    rows = [
        _pro(
            "600519.SH",
            "20260101",
            ma_qfq_5=10,
            ma_qfq_10=10,
            ma_qfq_20=10,
            ma_qfq_60=10,
        ),
        _pro(
            "600519.SH",
            "20260102",
            ma_qfq_5=10,
            ma_qfq_10=10,
            ma_qfq_20=10,
            ma_qfq_60=10,
        ),
    ]
    assert compute_ma_align(_bars_from_ma_rows(rows), bullish=True) == [
        ("20260102", 0.0)
    ]
    assert compute_ma_align(_bars_from_ma_rows(rows), bullish=False) == [
        ("20260102", 0.0)
    ]


def test_ma_align_missing_field_is_omitted():
    rows = [
        _pro(
            "600519.SH",
            "20260101",
            ma_qfq_5=10,
            ma_qfq_10=9,
            ma_qfq_20=8,
            ma_qfq_60=7,
        ),
        _pro(
            "600519.SH",
            "20260102",
            ma_qfq_5=11,
            ma_qfq_10=10,
            ma_qfq_20=9,
        ),
    ]
    assert compute_ma_align(_bars_from_ma_rows(rows), bullish=True) == []


def test_ma_tightness_range_over_mean():
    rows = [
        _pro(
            "600519.SH",
            "20260101",
            ma_qfq_5=12.0,
            ma_qfq_10=10.0,
            ma_qfq_20=9.0,
            ma_qfq_60=8.0,
        )
    ]
    values = compute_ma_tightness(_bars_from_ma_rows(rows))
    assert len(values) == 1
    assert values[0][0] == "20260101"
    assert values[0][1] == pytest.approx((12.0 - 8.0) / 9.75)


def test_ma_tightness_zero_mean_is_missing():
    rows = [
        _pro(
            "600519.SH",
            "20260101",
            ma_qfq_5=1.0,
            ma_qfq_10=-1.0,
            ma_qfq_20=1.0,
            ma_qfq_60=-1.0,
        )
    ]
    assert compute_ma_tightness(_bars_from_ma_rows(rows)) == []


def test_bb_width_formula():
    rows = [
        _pro(
            "600519.SH",
            "20260101",
            boll_upper_qfq=12.0,
            boll_mid_qfq=10.0,
            boll_lower_qfq=8.0,
        ),
        _pro(
            "600519.SH",
            "20260102",
            boll_upper_qfq=14.0,
            boll_mid_qfq=10.0,
            boll_lower_qfq=6.0,
        ),
    ]
    widths = dict(compute_bb_width(_bars_from_ma_rows(rows)))
    assert widths["20260101"] == pytest.approx(0.4)
    assert widths["20260102"] == pytest.approx(0.8)


def test_bb_width_zero_mid_is_missing():
    rows = [
        _pro(
            "600519.SH",
            "20260101",
            boll_upper_qfq=1.0,
            boll_mid_qfq=0.0,
            boll_lower_qfq=-1.0,
        )
    ]
    assert compute_bb_width(_bars_from_ma_rows(rows)) == []


def test_bb_width_missing_band_is_omitted():
    rows = [
        _pro(
            "600519.SH",
            "20260101",
            boll_upper_qfq=12.0,
            boll_mid_qfq=10.0,
        )
    ]
    assert compute_bb_width(_bars_from_ma_rows(rows)) == []


def test_halt_day_is_not_forward_filled():
    rows = [
        _pro(
            "600519.SH",
            "20260101",
            ma_qfq_5=10,
            ma_qfq_10=9,
            ma_qfq_20=8,
            ma_qfq_60=7,
        ),
        _pro(
            "600519.SH",
            "20260103",
            ma_qfq_5=11,
            ma_qfq_10=10,
            ma_qfq_20=9,
            ma_qfq_60=8,
        ),
    ]
    values = compute_ma_align(_bars_from_ma_rows(rows), bullish=True)
    assert values == [("20260103", 1.0)]
    assert "20260102" not in {item[0] for item in values}


def _compute(factor_name: str, call_fn, **kwargs):
    reset_dataset_cache_for_test()
    return compute_derived_values(factor_name, call_fn=call_fn, now=NOW, **kwargs)


def _trade_cal_payload():
    return [
        {"cal_date": "20260907", "is_open": 1},
        {"cal_date": "20260908", "is_open": 1},
        {"cal_date": "20260909", "is_open": 1},
    ]


def test_serving_single_stock_and_market_bb_width():
    calls: list[tuple[str, dict]] = []

    def call_fn(api_name, **kwargs):
        calls.append((api_name, kwargs))
        if api_name == "trade_cal":
            return _trade_cal_payload()
        assert api_name == "stk_factor_pro"
        return [
            _pro(
                "600519.SH",
                "20260909",
                boll_upper_qfq=12.0,
                boll_mid_qfq=10.0,
                boll_lower_qfq=8.0,
            ),
            _pro(
                "000001.SZ",
                "20260909",
                boll_upper_qfq=22.0,
                boll_mid_qfq=20.0,
                boll_lower_qfq=18.0,
            ),
            _pro(
                "510050.SH",
                "20260909",
                boll_upper_qfq=3.0,
                boll_mid_qfq=2.0,
                boll_lower_qfq=1.0,
            ),
        ]

    single = _compute(
        "bb_width",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260909",
    )
    assert single == [
        {
            "factor_name": "bb_width",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
            "factor_value": pytest.approx(0.4),
        }
    ]
    assert all(api != "trade_cal" for api, _ in calls)

    reset_dataset_cache_for_test()
    calls.clear()
    market = _compute("bb_width", call_fn, trade_date="20260909")
    assert {row["ts_code"] for row in market} == {"000001.SZ", "600519.SH"}
    by_code = {row["ts_code"]: row["factor_value"] for row in market}
    assert by_code["600519.SH"] == pytest.approx(0.4)
    assert by_code["000001.SZ"] == pytest.approx(0.2)


def test_serving_ma_bull_align_fetches_prev_session_not_zero_on_halt():
    calls: list[tuple[str, str | None]] = []

    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        assert api_name == "stk_factor_pro"
        session = kwargs.get("trade_date")
        calls.append((api_name, session))
        if session == "20260909":
            return [
                _pro(
                    "600519.SH",
                    "20260909",
                    ma_qfq_5=11,
                    ma_qfq_10=10,
                    ma_qfq_20=9,
                    ma_qfq_60=8,
                ),
                _pro(
                    "000001.SZ",
                    "20260909",
                    ma_qfq_5=10,
                    ma_qfq_10=10,
                    ma_qfq_20=10,
                    ma_qfq_60=10,
                ),
            ]
        if session == "20260908":
            return [
                _pro(
                    "600519.SH",
                    "20260908",
                    ma_qfq_5=10,
                    ma_qfq_10=9,
                    ma_qfq_20=8,
                    ma_qfq_60=7,
                ),
                _pro(
                    "000001.SZ",
                    "20260908",
                    ma_qfq_5=10,
                    ma_qfq_10=10,
                    ma_qfq_20=10,
                    ma_qfq_60=10,
                ),
                _pro(
                    "000002.SZ",
                    "20260908",
                    ma_qfq_5=10,
                    ma_qfq_10=9,
                    ma_qfq_20=8,
                    ma_qfq_60=7,
                ),
            ]
        return []

    rows = _compute("ma_bull_align", call_fn, trade_date="20260909")
    by_code = {row["ts_code"]: row["factor_value"] for row in rows}
    assert by_code["600519.SH"] == 1.0
    assert by_code["000001.SZ"] == 0.0
    assert "000002.SZ" not in by_code
    assert {session for _, session in calls} <= {"20260909", "20260908", "20260907"}


def test_percent_rank_market_sample_matches_rank_semantics():
    rows = [
        {
            "factor_name": "ma_tightness",
            "ts_code": "000001.SZ",
            "trade_date": "20260909",
            "factor_value": 0.1,
        },
        {
            "factor_name": "ma_tightness",
            "ts_code": "000002.SZ",
            "trade_date": "20260909",
            "factor_value": 0.2,
        },
        {
            "factor_name": "ma_tightness",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
            "factor_value": 0.3,
        },
        {
            "factor_name": "ma_tightness",
            "ts_code": "000003.SZ",
            "trade_date": "20260909",
            "factor_value": None,
        },
    ]
    ranked = {item["ts_code"]: item["pct_rank"] for item in _percent_rank(rows)}
    assert ranked["000001.SZ"] == 0.0
    assert ranked["000002.SZ"] == 0.5
    assert ranked["600519.SH"] == 1.0
    assert ranked["000003.SZ"] is None


def test_percent_rank_ties_use_average_rank():
    rows = [
        {
            "factor_name": "ma_bull_align",
            "ts_code": f"{index:06d}.SZ",
            "trade_date": "20260909",
            "factor_value": 0.0 if index < 3 else 1.0,
        }
        for index in range(5)
    ]
    ranked = _percent_rank(rows)
    zeros = [item["pct_rank"] for item in ranked if item["factor_value"] == 0.0]
    ones = [item["pct_rank"] for item in ranked if item["factor_value"] == 1.0]
    assert zeros == [pytest.approx(0.25)] * 3
    assert ones == [pytest.approx(0.875)] * 2


def _make_client(tmp_path: Path, call_fn) -> TestClient:
    reset_dataset_cache_for_test()
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_bytes(PRODUCTION_TUSHARE_CATALOG.read_bytes())
    service = TushareFactorService(
        FactorCatalog(catalog_path, call_fn=call_fn),
        FactorCacheStore(str(tmp_path / "factor-cache.db")),
        call_fn=call_fn,
        sleep_fn=lambda _seconds: None,
        now_fn=lambda: NOW,
    )
    tushare_factor_routes._service = service
    app = FastAPI()
    app.include_router(tushare_factor_routes.router)
    return TestClient(app)


def test_value_with_pct_derived_market_and_single_filter(tmp_path):
    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        return [
            _pro(
                "000001.SZ",
                "20260909",
                ma_qfq_5=10.1,
                ma_qfq_10=10.0,
                ma_qfq_20=9.9,
                ma_qfq_60=9.8,
            ),
            _pro(
                "000002.SZ",
                "20260909",
                ma_qfq_5=12.0,
                ma_qfq_10=10.0,
                ma_qfq_20=9.0,
                ma_qfq_60=8.0,
            ),
            _pro(
                "600519.SH",
                "20260909",
                ma_qfq_5=20.0,
                ma_qfq_10=10.0,
                ma_qfq_20=5.0,
                ma_qfq_60=1.0,
            ),
        ]

    client = _make_client(tmp_path, call_fn)
    market = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "ma_tightness",
            "trade_date": "20260909",
            "with_pct": "true",
        },
    )
    assert market.status_code == 200
    body = market.json()
    by_code = {item["ts_code"]: item for item in body["items"]}
    assert by_code["000001.SZ"]["pct_rank"] == 0.0
    assert by_code["000002.SZ"]["pct_rank"] == 0.5
    assert by_code["600519.SH"]["pct_rank"] == 1.0
    assert (
        body["pct_method"] == "cross_sectional_rank_after_mean_plus_minus_5sigma_clip"
    )

    single = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "ma_tightness",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
            "with_pct": "true",
        },
    )
    assert single.status_code == 200
    assert single.json()["count"] == 1
    assert single.json()["items"][0]["ts_code"] == "600519.SH"
    assert single.json()["items"][0]["pct_rank"] == 1.0


@pytest.mark.parametrize(
    "factor_name",
    [
        "moneyflow_net",
        "margin_balance",
        "chip_winner_rate",
        "holder_number",
        "analyst_consensus",
        "pledge_ratio",
    ],
)
def test_legacy_local_factor_still_rejects_with_pct(tmp_path, factor_name):
    client = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": factor_name,
            "ts_code": "600519.SH",
            "trade_date": "20260909",
            "with_pct": True,
        },
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "local_factor_pct_unsupported"
    assert (
        body["message"] == "本地计算因子无横截面分位，不支持 with_pct；口径仅提供原始值"
    )


def test_whitelist_contains_derived_and_window_keys():
    from factors.window_factors import WINDOW_FACTOR_KEYS

    assert DERIVED_FACTOR_KEYS <= CROSS_SECTION_PCT_LOCAL_FACTORS
    assert WINDOW_FACTOR_KEYS <= CROSS_SECTION_PCT_LOCAL_FACTORS
    assert DERIVED_FACTOR_KEYS == {
        "ma_bull_align",
        "ma_bear_align",
        "ma_tightness",
        "bb_width",
    }


def test_market_range_without_trade_date_is_rejected():
    with pytest.raises(FactorError) as exc:
        _compute(
            "bb_width",
            lambda *_a, **_k: [],
            start_date="20260901",
            end_date="20260909",
        )
    assert exc.value.code == "invalid_parameters"


def _tightness_row(
    ts_code: str, trade_date: str, ma5: float, ma10: float, ma20: float, ma60: float
):
    return _pro(
        ts_code,
        trade_date,
        ma_qfq_5=ma5,
        ma_qfq_10=ma10,
        ma_qfq_20=ma20,
        ma_qfq_60=ma60,
    )


def test_single_stock_without_date_defaults_to_latest_snapshot_one_row():
    probe_dates: list[str] = []
    stock_dates: list[str] = []

    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        assert api_name == "stk_factor_pro"
        session = kwargs.get("trade_date")
        if kwargs.get("limit") == 1 and not kwargs.get("ts_code"):
            probe_dates.append(session or "")
            if session == "20260909":
                return [_pro("000001.SZ", "20260909")]
            return []
        stock_dates.append(session or "")
        if session == "20260909":
            return [
                _tightness_row("600519.SH", "20260909", 12.0, 10.0, 9.0, 8.0),
            ]
        return []

    rows = _compute("ma_tightness", call_fn, ts_codes=["600519.SH"])
    assert len(rows) == 1
    assert rows[0]["ts_code"] == "600519.SH"
    assert rows[0]["trade_date"] == "20260909"
    assert rows[0]["factor_value"] == pytest.approx((12.0 - 8.0) / 9.75)
    assert probe_dates == ["20260909"]
    assert "20260908" not in probe_dates
    assert not any(session == "" for session in stock_dates)


def test_single_stock_without_date_rolls_back_at_most_two_sessions():
    probe_dates: list[str] = []

    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        assert api_name == "stk_factor_pro"
        session = kwargs.get("trade_date")
        if kwargs.get("limit") == 1 and not kwargs.get("ts_code"):
            probe_dates.append(session or "")
            if session == "20260908":
                return [_pro("000001.SZ", "20260908")]
            return []
        if session == "20260908":
            return [_tightness_row("600519.SH", "20260908", 12.0, 10.0, 9.0, 8.0)]
        return []

    rows = _compute("ma_tightness", call_fn, ts_codes=["600519.SH"])
    assert len(rows) == 1
    assert rows[0]["trade_date"] == "20260908"
    assert rows[0]["factor_value"] == pytest.approx((12.0 - 8.0) / 9.75)
    assert probe_dates == ["20260909", "20260908"]


def test_single_stock_without_date_errors_when_snapshot_missing():
    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        return []

    with pytest.raises(FactorError) as exc:
        _compute("ma_tightness", call_fn, ts_codes=["600519.SH"])
    assert exc.value.code == "derived_factor_unavailable"
    assert exc.value.status_code == 503
    assert "无全市场快照" in exc.value.message


def test_single_stock_without_date_errors_when_stock_rows_empty():
    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        if kwargs.get("limit") == 1 and not kwargs.get("ts_code"):
            return [_pro("000001.SZ", kwargs.get("trade_date") or "20260909")]
        return []

    with pytest.raises(FactorError) as exc:
        _compute("bb_width", call_fn, ts_codes=["600519.SH"])
    assert exc.value.code == "derived_factor_unavailable"
    assert "无有效读数" in exc.value.message


def test_single_stock_without_date_errors_when_fields_missing_on_latest_day():
    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        session = kwargs.get("trade_date")
        if kwargs.get("limit") == 1 and not kwargs.get("ts_code"):
            return [_pro("000001.SZ", session or "20260909")]
        if session == "20260909":
            return [
                _pro("600519.SH", "20260909", ma_qfq_5=12.0, ma_qfq_10=10.0),
            ]
        if session == "20260908":
            return [_tightness_row("600519.SH", "20260908", 12.0, 10.0, 9.0, 8.0)]
        return []

    with pytest.raises(FactorError) as exc:
        _compute("ma_tightness", call_fn, ts_codes=["600519.SH"])
    assert exc.value.code == "derived_factor_unavailable"
    assert exc.value.status_code == 503
    assert "20260909" in exc.value.message
    assert "无有效读数" in exc.value.message


def test_explicit_trade_date_value_unchanged_and_skips_default_resolver():
    calls: list[tuple[str, dict]] = []

    def call_fn(api_name, **kwargs):
        calls.append((api_name, kwargs))
        if api_name == "trade_cal":
            return _trade_cal_payload()
        return [_tightness_row("600519.SH", "20260909", 12.0, 10.0, 9.0, 8.0)]

    rows = _compute(
        "ma_tightness",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260909",
    )
    assert rows == [
        {
            "factor_name": "ma_tightness",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
            "factor_value": pytest.approx((12.0 - 8.0) / 9.75),
        }
    ]
    assert all(api != "trade_cal" for api, _ in calls)
    assert all(kwargs.get("limit") != 1 for _, kwargs in calls)


def test_value_without_date_http_returns_latest_row(tmp_path):
    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        if kwargs.get("limit") == 1 and not kwargs.get("ts_code"):
            return [_pro("000001.SZ", "20260909")]
        return [_tightness_row("600519.SH", "20260909", 12.0, 10.0, 9.0, 8.0)]

    client = _make_client(tmp_path, call_fn)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "ma_tightness", "ts_code": "600519.SH"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["items"][0]["trade_date"] == "20260909"
    assert body["items"][0]["factor_value"] == pytest.approx((12.0 - 8.0) / 9.75)


def test_value_without_date_http_structured_error_not_empty(tmp_path):
    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        return []

    client = _make_client(tmp_path, call_fn)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "ma_tightness", "ts_code": "600519.SH"},
    )
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "derived_factor_unavailable"
    assert body["error"] == "derived_factor_unavailable"
    assert "无全市场快照" in body["message"]
    assert "items" not in body


def test_derived_with_pct_without_date_still_rejected(tmp_path):
    client = _make_client(tmp_path, lambda *_a, **_k: [])
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "ma_tightness",
            "ts_code": "600519.SH",
            "with_pct": "true",
        },
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "pct_requires_market_snapshot"
    assert "至少需要一个日期" in body["message"]
