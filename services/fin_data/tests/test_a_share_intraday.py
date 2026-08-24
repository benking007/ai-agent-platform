# -*- coding: utf-8 -*-
"""A 股看板盘中窗口 / 温度计刻度 / 空列表语义（不连库）。"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.a_share_market import (
    BRIEF_SNAPSHOT_KEYS,
    ENDPOINTS,
    SNAPSHOT_READ_KEYS,
    TTL_INTRADAY,
    TTL_INTRADAY_NEWS,
    _index_score,
    _md_slash,
    _to_qq_symbol,
    compute_thermometer,
    counts_from_xgb_pools,
    is_empty_sectors_payload,
    is_intraday_session,
    last_completed_trade_date,
    normalize_sentiment_score,
    session_trade_date,
    snapshot_usable,
)


def test_intraday_weekday_window():
    assert is_intraday_session(datetime(2026, 8, 24, 9, 15)) is True
    assert is_intraday_session(datetime(2026, 8, 24, 10, 9)) is True
    assert is_intraday_session(datetime(2026, 8, 24, 16, 15)) is True
    assert is_intraday_session(datetime(2026, 8, 24, 16, 16)) is False
    assert is_intraday_session(datetime(2026, 8, 24, 9, 14)) is False
    assert is_intraday_session(datetime(2026, 8, 24, 16, 30)) is False


def test_intraday_weekend_off():
    assert is_intraday_session(datetime(2026, 8, 22, 10, 0)) is False  # Sat
    assert is_intraday_session(datetime(2026, 8, 23, 10, 0)) is False  # Sun


def test_session_trade_date_local():
    assert session_trade_date(datetime(2026, 8, 24, 10, 9)) == "2026-08-24"


def test_ttl_intraday_layers():
    assert TTL_INTRADAY == 15
    assert TTL_INTRADAY_NEWS == 60


def test_normalize_sentiment_score_unit_interval():
    assert normalize_sentiment_score(0.48) == 48.0
    assert normalize_sentiment_score(0.0) == 0.0
    assert normalize_sentiment_score(1.0) == 100.0
    assert normalize_sentiment_score(48.0) == 48.0
    assert normalize_sentiment_score(100.0) == 100.0
    assert normalize_sentiment_score(None) is None
    assert normalize_sentiment_score(-0.2) == 0.0
    assert normalize_sentiment_score(120.0) == 100.0


def test_thermometer_before_after_sentiment_scale():
    """修复前：0.48 当 0–100 原值 → 仅情绪因子约 0.5，冰点假象。
    修复后：×100 → 48；叠加 93 家涨停应落在 30–70。
    """
    th_before = compute_thermometer(
        sentiment=0.48,
        up=None,
        down=None,
        limit_up=None,
        amount=None,
        amount_avg20=None,
        hsgt_net=None,
    )
    assert th_before["score"] is not None
    assert th_before["score"] < 5
    assert th_before["level"] == "冰点"

    th_after_sent_only = compute_thermometer(
        sentiment=normalize_sentiment_score(0.48),
        up=None,
        down=None,
        limit_up=None,
        amount=None,
        amount_avg20=None,
        hsgt_net=None,
    )
    assert th_after_sent_only["score"] == 48.0
    assert th_after_sent_only["level"] == "中性"

    th_live = compute_thermometer(
        sentiment=normalize_sentiment_score(0.48),
        up=2000,
        down=2500,
        limit_up=93,
        amount=12000,
        amount_avg20=10000,
        hsgt_net=0,
    )
    assert th_live["score"] is not None
    assert 30 <= th_live["score"] <= 70


def test_empty_limit_list_is_null_not_zero():
    out, notes = counts_from_xgb_pools({})
    assert out == {"limit_up": None, "limit_down": None, "limit_z": None}
    assert any("不记 0" in n for n in notes)

    out_empty, notes_empty = counts_from_xgb_pools(
        {"limit_up": [], "limit_down": [], "limit_up_broken": []}
    )
    assert out_empty["limit_up"] is None
    assert out_empty["limit_down"] is None
    assert out_empty["limit_z"] is None
    assert 0 not in out_empty.values()
    assert any("不记 0" in n for n in notes_empty)

    out_ok, notes_ok = counts_from_xgb_pools(
        {
            "limit_up": [{"symbol": "1"}] * 93,
            "limit_down": [{"symbol": "2"}] * 39,
            "limit_up_broken": [{"symbol": "3"}] * 23,
        }
    )
    assert out_ok == {"limit_up": 93, "limit_down": 39, "limit_z": 23}
    assert not notes_ok


def test_md_slash_val_date():
    assert _md_slash("2026-08-21") == "8/21"
    assert _md_slash("20260821") == "8/21"


def test_index_factor_minus_175():
    """-1.75% → 50+(-1.75/2.5)*50 = 15；大跌场景总分约 21、不偏热。"""
    assert abs((_index_score(-1.75) or 0) - 15.0) < 0.05
    assert abs((_index_score(-2.5) or 0) - 0.0) < 0.05
    assert abs((_index_score(0.0) or 0) - 50.0) < 0.05
    assert abs((_index_score(2.5) or 0) - 100.0) < 0.05

    th_idx = compute_thermometer(
        sentiment=None,
        up=None,
        down=None,
        limit_up=None,
        amount=None,
        amount_avg20=None,
        hsgt_net=None,
        index_pct=-1.75,
    )
    idx = next(f for f in th_idx["factors"] if f["key"] == "index")
    assert abs((idx["raw"] or 0) - 15.0) < 0.2

    # 周五中性涨跌比若计入会拉高；盘中昨值必须跳过
    th = compute_thermometer(
        sentiment=30.0,
        up=2600,
        down=2400,
        limit_up=10,
        amount=12000,
        amount_avg20=10000,
        hsgt_net=50,
        index_pct=-1.75,
        stale={"up_down", "amount", "hsgt"},
    )
    assert "up_down" in th["missing"]
    up_f = next(f for f in th["factors"] if f["key"] == "up_down")
    assert up_f["weight_used"] in (None, 0, 0.0)
    assert up_f.get("stale") is True
    # 30*0.225 + 12.5*0.15 + 15*0.25 = 12.375 / 0.625 = 19.8 ≈ 21
    assert th["score"] is not None
    assert 15 <= th["score"] <= 28
    assert th["score"] < 50
    assert th["level"] not in ("偏热", "过热")

    th_hot_trap = compute_thermometer(
        sentiment=48.0,
        up=2500,
        down=2500,
        limit_up=93,
        amount=10000,
        amount_avg20=10000,
        hsgt_net=0,
        index_pct=-1.75,
        stale={"up_down", "amount", "hsgt"},
    )
    assert th_hot_trap["score"] is not None
    assert th_hot_trap["score"] < 50
    assert th_hot_trap["level"] != "偏热"


def test_empty_sectors_snapshot_fallback():
    empty = {"success": True, "items": [], "top10": [], "bottom10": [], "count": 0}
    assert is_empty_sectors_payload(empty) is True
    assert snapshot_usable("sectors", empty) is False
    assert snapshot_usable("sectors", {"success": True, "top10": [{"n": 1}], "count": 1}) is True
    assert snapshot_usable("overview", {"success": True, "limit": {}}) is True
    assert snapshot_usable("overview", {"success": True}) is False
    assert snapshot_usable("sectors", {"success": False, "items": [{"n": 1}]}) is False


def test_brief_snapshot_keys_readable_not_in_close_set():
    assert len(ENDPOINTS) == 15
    assert "ai_daily_brief_preview" not in ENDPOINTS
    assert "ai_daily_brief_evening" not in ENDPOINTS
    assert BRIEF_SNAPSHOT_KEYS == ("ai_daily_brief_preview", "ai_daily_brief_evening")
    assert "ai_daily_brief_preview" in SNAPSHOT_READ_KEYS
    assert "ai_daily_brief_evening" in SNAPSHOT_READ_KEYS


def test_ai_daily_brief_degraded_snapshot_unusable():
    ok = {"success": True, "sections": [{"title": "x"}], "degraded": False}
    assert snapshot_usable("ai_daily_brief", ok) is True
    assert snapshot_usable("ai_daily_brief_preview", ok) is True
    bad = {"success": True, "sections": [{"title": "x"}], "degraded": True, "note": "LLM 摘要降级：401"}
    assert snapshot_usable("ai_daily_brief", bad) is False
    assert snapshot_usable("ai_daily_brief_evening", bad) is False
    legacy = {"success": True, "sections": [{"title": "x"}]}
    assert snapshot_usable("ai_daily_brief", legacy) is True


def test_last_completed_trade_date_weekday_fallback(monkeypatch):
    monkeypatch.setattr("core.a_share_market._query_one", lambda *a, **k: None)
    assert last_completed_trade_date(datetime(2026, 8, 24, 10, 0)) == "2026-08-21"
    assert last_completed_trade_date(datetime(2026, 8, 24, 15, 0)) == "2026-08-24"
    assert last_completed_trade_date(datetime(2026, 8, 22, 16, 0)) == "2026-08-21"
    assert last_completed_trade_date(datetime(2026, 8, 21, 14, 59)) == "2026-08-20"
    assert last_completed_trade_date(datetime(2026, 8, 21, 15, 0)) == "2026-08-21"
    # 17:30 cutoff：17:00 eod 仍会落到上一交易日，故 crawl 默认不改 cutoff。
    assert last_completed_trade_date(datetime(2026, 8, 24, 17, 0), cutoff="17:30") == "2026-08-21"
    assert last_completed_trade_date(datetime(2026, 8, 24, 17, 30), cutoff="17:30") == "2026-08-24"


def test_step_b_missing_idempotent():
    from crawl.crawl_a_share import STEP_B_FIELDS, _step_b_missing

    assert _step_b_missing(None) is True
    assert _step_b_missing({}) is True
    complete = {k: 1 for k in STEP_B_FIELDS}
    assert _step_b_missing(complete) is False
    partial = dict(complete)
    partial["breadth20"] = None
    assert _step_b_missing(partial) is True
    partial["breadth20"] = 0.15
    partial["pb_below1"] = None
    assert _step_b_missing(partial) is True


def test_deprecated_a_share_tabs_openapi():
    from fastapi import FastAPI

    from composite_routes.a_share_market_dashboard import router

    app = FastAPI()
    app.include_router(router)
    schema = app.openapi()
    deprecated = (
        "/a-share-sentiment",
        "/a-share-dragon-tiger",
        "/a-share-valuation-risk",
        "/a-share-ai-sentiment-cycle",
    )
    for path in deprecated:
        assert schema["paths"][path]["get"]["deprecated"] is True
    assert schema["paths"]["/a-share-overview"]["get"].get("deprecated") is not True


def test_to_qq_symbol_a_share():
    assert _to_qq_symbol("600519.SH") == "sh600519"
    assert _to_qq_symbol("000001.SZ") == "sz000001"
    assert _to_qq_symbol("sz000001") == "sz000001"
    assert _to_qq_symbol("300750") == "sz300750"
