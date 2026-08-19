from __future__ import annotations

from collections import Counter

from strategies.redk import weekly_pick_and_buy


def test_enrich_and_filter_excludes_gem_and_star_stocks(monkeypatch) -> None:
    candidates = [
        {"code": "300308", "name": "测试创业板"},
        {"code": "688111", "name": "测试科创板"},
        {"code": "600519", "name": "测试沪市主板"},
        {"code": "000001", "name": "测试深市主板"},
    ]
    basic_by_code = {
        "300308.SZ": {"name": "测试创业板", "list_date": "20100101", "market": "创业板"},
        "688111.SH": {"name": "测试科创板", "list_date": "20100101", "market": "科创板"},
        "600519.SH": {"name": "测试沪市主板", "list_date": "20100101", "market": "主板"},
        "000001.SZ": {"name": "测试深市主板", "list_date": "20100101", "market": "主板"},
    }
    monkeypatch.setattr(
        weekly_pick_and_buy,
        "fetch_stock_basic",
        lambda ts_code: basic_by_code[ts_code],
    )
    monkeypatch.setattr(
        weekly_pick_and_buy,
        "fetch_daily_basic",
        lambda ts_code, trade_date: {"total_mv": 300000.0},
    )

    stats = Counter()
    enriched = [
        weekly_pick_and_buy.enrich_and_filter(
            candidate,
            trade_date="2026-08-12",
            st_set=set(),
            open_symbols=set(),
            stats=stats,
        )
        for candidate in candidates
    ]

    assert [item["code"] for item in enriched if item] == ["600519", "000001"]
    assert stats["创业板/科创板排除"] == 2
