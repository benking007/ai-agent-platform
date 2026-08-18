from __future__ import annotations

import asyncio

import pytest

from onepage.moneyflow import (
    clear_cache,
    fetch_moneyflow,
    records_from_aspd,
    records_from_tushare,
)


def test_tushare_records_convert_wan_to_yuan_and_main_net() -> None:
    records = records_from_tushare(
        [
            {
                "trade_date": "20260818",
                "buy_sm_amount": 36.52,
                "sell_sm_amount": 88.25,
                "buy_md_amount": 268344.77,
                "sell_md_amount": 254127.87,
                "buy_lg_amount": 141442.14,
                "sell_lg_amount": 160131.74,
                "buy_elg_amount": 91306.37,
                "sell_elg_amount": 86781.95,
            }
        ]
    )
    assert len(records) == 1
    row = records[0]
    assert row["time"] == "2026-08-18"
    assert row["large_net"] == pytest.approx(-18689.6 * 10000)
    assert row["super_net"] == pytest.approx(4524.42 * 10000)
    assert row["main_net"] == pytest.approx(row["large_net"] + row["super_net"])


def test_aspd_records_keep_yuan() -> None:
    records = records_from_aspd(
        {"records": [{"time": "2026-08-18", "main_net": -1.5e8, "super_net": 1.0, "large_net": 2.0, "mid_net": 3.0, "small_net": 4.0}]}
    )
    assert records[0]["main_net"] == -1.5e8
    assert records[0]["super_net"] == 1.0


def test_fetch_moneyflow_falls_back_to_tushare() -> None:
    clear_cache()

    async def aspd_fail():
        return [], "HTTP 503"

    payload = asyncio.run(
        fetch_moneyflow(
            "600519",
            use_cache=False,
            aspd_fetch=aspd_fail,
            tushare_fetch=lambda: [
                {
                    "trade_date": "20260818",
                    "buy_lg_amount": 20.0,
                    "sell_lg_amount": 5.0,
                    "buy_elg_amount": 10.0,
                    "sell_elg_amount": 4.0,
                    "buy_md_amount": 0,
                    "sell_md_amount": 0,
                    "buy_sm_amount": 0,
                    "sell_sm_amount": 0,
                }
            ],
        )
    )
    assert payload["available"] is True
    assert payload["source"] == "tushare/moneyflow"
    assert payload["records"][0]["main_net"] == 210000.0
    assert payload["aspd_error"] == "HTTP 503"


def test_fetch_moneyflow_prefers_aspd() -> None:
    clear_cache()

    async def aspd_ok():
        return [{"time": "2026-08-18", "main_net": 99.0, "small_net": 0, "mid_net": 0, "large_net": 0, "super_net": 0}], None

    payload = asyncio.run(
        fetch_moneyflow(
            "600519",
            use_cache=False,
            aspd_fetch=aspd_ok,
            tushare_fetch=lambda: (_ for _ in ()).throw(AssertionError("should not call tushare")),
        )
    )
    assert payload["source"] == "aspd/moneyflow/daily120"
    assert payload["records"][0]["main_net"] == 99.0


def test_fetch_moneyflow_both_fail_stays_missing() -> None:
    clear_cache()

    async def aspd_fail():
        return [], "HTTP 503"

    payload = asyncio.run(
        fetch_moneyflow(
            "600519",
            use_cache=False,
            aspd_fetch=aspd_fail,
            tushare_fetch=lambda: (_ for _ in ()).throw(RuntimeError("no token")),
        )
    )
    assert payload["available"] is False
    assert payload["records"] == []
    assert payload["error"]
    assert "数据缺失" in (payload["note"] or "")


def test_moneyflow_cache_hit() -> None:
    clear_cache()

    async def aspd_ok():
        return [{"time": "2026-08-18", "main_net": 1.0, "small_net": 0, "mid_net": 0, "large_net": 0, "super_net": 0}], None

    first = asyncio.run(fetch_moneyflow("600519", aspd_fetch=aspd_ok, use_cache=True))
    second = asyncio.run(
        fetch_moneyflow(
            "600519",
            aspd_fetch=lambda: (_ for _ in ()).throw(AssertionError("cache")),
            use_cache=True,
        )
    )
    assert first["available"] is True
    assert second["cache"]["hit"] is True
    assert second["records"][0]["main_net"] == 1.0
