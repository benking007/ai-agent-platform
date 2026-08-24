# -*- coding: utf-8 -*-
"""A 股看板盘中窗口 / 温度计刻度 / 空列表语义（不连库）。"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.a_share_market import (
    TTL_INTRADAY,
    TTL_INTRADAY_NEWS,
    _md_slash,
    compute_thermometer,
    counts_from_xgb_pools,
    is_intraday_session,
    normalize_sentiment_score,
    session_trade_date,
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
