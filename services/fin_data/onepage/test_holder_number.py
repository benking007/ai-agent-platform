from __future__ import annotations

import asyncio

from onepage.holder_number import clear_cache, fetch_holder_number, latest_from_rows


def test_latest_from_rows_picks_newest_end_date() -> None:
    payload = latest_from_rows(
        [
            {"end_date": "20231231", "ann_date": "20240403", "holder_num": 161640},
            {"end_date": "20260630", "ann_date": "20260815", "holder_num": 296404},
        ]
    )
    assert payload["available"] is True
    assert payload["value"] == 296404
    assert payload["end_date"] == "2026-06-30"
    assert payload["source"] == "tushare/stk_holdernumber"


def test_latest_from_rows_skips_null_holder_num() -> None:
    payload = latest_from_rows(
        [
            {"end_date": "20260424", "ann_date": "20260424", "holder_num": None},
            {"end_date": "20260331", "ann_date": "20260429", "holder_num": 685133},
        ]
    )
    assert payload["available"] is True
    assert payload["value"] == 685133
    assert payload["end_date"] == "2026-03-31"


def test_latest_from_rows_empty_stays_missing() -> None:
    payload = latest_from_rows([])
    assert payload["available"] is False
    assert payload["value"] is None
    assert payload["status"] == "unavailable"


def test_fetch_holder_number_uses_injected_loader() -> None:
    clear_cache()
    payload = asyncio.run(
        fetch_holder_number(
            "600519.SH",
            use_cache=False,
            tushare_fetch=lambda: [{"end_date": "20260630", "holder_num": 100}],
        )
    )
    assert payload["available"] is True
    assert payload["value"] == 100.0


def test_fetch_holder_number_timeout_degrades() -> None:
    clear_cache()

    def hang():
        raise TimeoutError("slow")

    payload = asyncio.run(fetch_holder_number("600519.SH", use_cache=False, tushare_fetch=hang))
    assert payload["available"] is False
    assert payload["value"] is None
    assert "数据缺失" in (payload["note"] or "")
