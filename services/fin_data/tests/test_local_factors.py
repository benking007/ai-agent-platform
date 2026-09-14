"""本地计算因子：6 因子口径、单票/全市场与 A 股过滤（mock 上游）。"""

from __future__ import annotations

from datetime import datetime

import pytest

from core._timeutil import BJ_TZ
from factors.local_factors import compute_local_values
from factors.service import FactorError

NOW = datetime(2026, 9, 9, 15, 0, tzinfo=BJ_TZ)


def _compute(factor_name: str, call_fn, **kwargs):
    return compute_local_values(factor_name, call_fn=call_fn, now=NOW, **kwargs)


def test_moneyflow_net_single_stock_snapshot():
    def call_fn(api_name, **kwargs):
        assert api_name == "moneyflow"
        assert kwargs["ts_code"] == "600519.SH"
        assert kwargs["end_date"] == "20260909"
        return [
            {"ts_code": "600519.SH", "trade_date": "20260901", "net_mf_amount": 100},
            {"ts_code": "600519.SH", "trade_date": "20260909", "net_mf_amount": 500},
            {"ts_code": "000001.SZ", "trade_date": "20260909", "net_mf_amount": 9},
        ]

    rows = _compute(
        "moneyflow_net",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260909",
    )
    assert rows == [
        {
            "factor_name": "moneyflow_net",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
            "factor_value": 500.0,
        }
    ]


def test_moneyflow_net_without_date_still_returns_last_ten_not_derived_error():
    payload = [
        {
            "ts_code": "600519.SH",
            "trade_date": f"202608{day:02d}",
            "net_mf_amount": float(day),
        }
        for day in range(1, 16)
    ]

    def call_fn(api_name, **_kwargs):
        assert api_name == "moneyflow"
        return payload

    rows = _compute("moneyflow_net", call_fn, ts_codes=["600519.SH"])
    assert len(rows) == 10
    assert rows[-1]["trade_date"] == "20260815"
    assert rows[-1]["factor_value"] == 15.0
    assert all(row["factor_name"] == "moneyflow_net" for row in rows)


def test_moneyflow_net_without_date_empty_stays_empty_array():
    rows = _compute("moneyflow_net", lambda *_a, **_k: [], ts_codes=["600519.SH"])
    assert rows == []


def test_moneyflow_net_range_keeps_last_ten():
    payload = [
        {
            "ts_code": "600519.SH",
            "trade_date": f"202608{day:02d}",
            "net_mf_amount": float(day),
        }
        for day in range(1, 16)
    ]

    def call_fn(api_name, **_kwargs):
        assert api_name == "moneyflow"
        return payload

    rows = _compute(
        "moneyflow_net",
        call_fn,
        ts_codes=["600519.SH"],
        start_date="20260801",
        end_date="20260815",
    )
    assert len(rows) == 10
    assert rows[0]["trade_date"] == "20260806"
    assert rows[-1]["trade_date"] == "20260815"
    assert rows[-1]["factor_value"] == 15.0


def test_moneyflow_net_market_filters_non_a_share_and_rolls_back():
    calls: list[str] = []

    def call_fn(api_name, **kwargs):
        assert api_name == "moneyflow"
        calls.append(kwargs["trade_date"])
        if kwargs["trade_date"] == "20260909":
            return []
        return [
            {"ts_code": "000001.SZ", "trade_date": "20260908", "net_mf_amount": 120},
            {"ts_code": "600519.SH", "trade_date": "20260908", "net_mf_amount": 500},
            {"ts_code": "510050.SH", "trade_date": "20260908", "net_mf_amount": 9999},
            {"ts_code": "00700.HK", "trade_date": "20260908", "net_mf_amount": 1},
        ]

    rows = _compute("moneyflow_net", call_fn, trade_date="20260909")
    assert calls[0] == "20260909"
    assert calls[1] == "20260908"
    assert {row["ts_code"] for row in rows} == {"000001.SZ", "600519.SH"}
    assert all(row["trade_date"] == "20260908" for row in rows)


def test_margin_balance_single_and_market():
    def call_fn(api_name, **kwargs):
        assert api_name == "margin_detail"
        if kwargs.get("ts_code"):
            return [
                {
                    "ts_code": "000001.SZ",
                    "trade_date": "20260909",
                    "rzye": 17_034_742_324,
                }
            ]
        return [
            {"ts_code": "000001.SZ", "trade_date": "20260909", "rzye": 300},
            {"ts_code": "600519.SH", "trade_date": "20260909", "rzye": 100},
        ]

    single = _compute(
        "margin_balance",
        call_fn,
        ts_codes=["000001.SZ"],
        trade_date="20260909",
    )
    assert single[0]["factor_value"] == 17_034_742_324.0

    market = _compute("margin_balance", call_fn, trade_date="20260909")
    assert [row["ts_code"] for row in market] == ["000001.SZ", "600519.SH"]
    assert market[0]["factor_value"] == 300.0


def test_chip_winner_rate_single_stock_and_rejects_market():
    def call_fn(api_name, **kwargs):
        assert api_name == "cyq_perf"
        assert kwargs["ts_code"] == "600519.SH"
        return [
            {"ts_code": "600519.SH", "trade_date": "20260908", "winner_rate": 40.0},
            {"ts_code": "600519.SH", "trade_date": "20260909", "winner_rate": 43.12},
        ]

    rows = _compute(
        "chip_winner_rate",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260909",
    )
    assert rows[0]["factor_value"] == 43.12

    with pytest.raises(FactorError) as exc:
        _compute("chip_winner_rate", call_fn, trade_date="20260909")
    assert exc.value.code == "local_factor_market_unsupported"
    assert "cyq_perf" in exc.value.message


def test_holder_number_uses_ann_date_and_rejects_market():
    def call_fn(api_name, **kwargs):
        assert api_name == "stk_holdernumber"
        return [
            {
                "ts_code": "600519.SH",
                "ann_date": "20260515",
                "end_date": "20260331",
                "holder_num": 300_000,
            },
            {
                "ts_code": "600519.SH",
                "ann_date": "20260815",
                "end_date": "20260630",
                "holder_num": 296_404,
            },
        ]

    rows = _compute(
        "holder_number",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260904",
    )
    assert rows == [
        {
            "factor_name": "holder_number",
            "ts_code": "600519.SH",
            "trade_date": "20260815",
            "factor_value": 296_404.0,
        }
    ]

    with pytest.raises(FactorError) as exc:
        _compute("holder_number", lambda *_a, **_k: [], trade_date="20260904")
    assert exc.value.code == "local_factor_market_unsupported"


def test_analyst_consensus_median_latest_per_org():
    def call_fn(api_name, **kwargs):
        assert api_name == "report_rc"
        assert kwargs["start_date"] == "20260101"
        return [
            {
                "ts_code": "600519.SH",
                "report_date": "20260901",
                "org_name": "机构A",
                "quarter": "2026Q4",
                "np": 8_000_000,
            },
            {
                "ts_code": "600519.SH",
                "report_date": "20260901",
                "org_name": "机构B",
                "quarter": "2026Q4",
                "np": 10_000_000,
            },
            {
                "ts_code": "600519.SH",
                "report_date": "20260903",
                "org_name": "机构A",
                "quarter": "2026Q4",
                "np": 9_000_000,
            },
            {
                "ts_code": "600519.SH",
                "report_date": "20260903",
                "org_name": "机构A",
                "quarter": "2027Q4",
                "np": 11_000_000,
            },
        ]

    snapshot = _compute(
        "analyst_consensus",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260904",
    )
    assert snapshot == [
        {
            "factor_name": "analyst_consensus",
            "ts_code": "600519.SH",
            "trade_date": "20260903",
            "factor_value": 9_500_000.0,
        }
    ]

    series = _compute(
        "analyst_consensus",
        call_fn,
        ts_codes=["600519.SH"],
        start_date="20260901",
        end_date="20260904",
    )
    assert [row["trade_date"] for row in series] == ["20260901", "20260903"]
    assert [row["factor_value"] for row in series] == [9_000_000.0, 9_500_000.0]

    with pytest.raises(FactorError) as exc:
        _compute("analyst_consensus", lambda *_a, **_k: [], trade_date="20260904")
    assert exc.value.code == "local_factor_market_unsupported"


def test_pledge_ratio_single_and_friday_market_rollback():
    calls: list[dict] = []

    def call_fn(api_name, **kwargs):
        assert api_name == "pledge_stat"
        calls.append(kwargs)
        if kwargs.get("ts_code") == "600519.SH":
            return [
                {"ts_code": "600519.SH", "end_date": "20260828", "pledge_ratio": 0.03},
                {"ts_code": "600519.SH", "end_date": "20260904", "pledge_ratio": 0.04},
            ]
        if kwargs.get("end_date") == "20260908":
            return []
        return [
            {"ts_code": "000001.SZ", "end_date": "20260904", "pledge_ratio": 0.2},
            {"ts_code": "600519.SH", "end_date": "20260904", "pledge_ratio": 0.04},
        ]

    single = _compute(
        "pledge_ratio",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260908",
    )
    assert single[0]["trade_date"] == "20260904"
    assert single[0]["factor_value"] == 0.04

    market = _compute("pledge_ratio", call_fn, trade_date="20260908")
    assert [row["trade_date"] for row in market] == ["20260904", "20260904"]
    assert {row["ts_code"] for row in market} == {"000001.SZ", "600519.SH"}
    assert any(item.get("end_date") == "20260908" for item in calls)
    assert any(item.get("end_date") == "20260904" for item in calls)


def test_non_a_share_ts_code_is_skipped():
    def call_fn(*_args, **_kwargs):
        raise AssertionError("非 A 股不应回源")

    assert (
        _compute(
            "moneyflow_net",
            call_fn,
            ts_codes=["00700.HK"],
            trade_date="20260909",
        )
        == []
    )


def test_market_range_without_trade_date_is_rejected():
    with pytest.raises(FactorError) as exc:
        _compute(
            "moneyflow_net",
            lambda *_a, **_k: [],
            start_date="20260901",
            end_date="20260909",
        )
    assert exc.value.code == "invalid_parameters"
