# -*- coding: utf-8 -*-
"""港股/美股看板会话日与 TTL（不连库）。"""
import os
import sys
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.overseas_session import (
    TTL_FAIL,
    TTL_INTRADAY,
    TTL_OK,
    hk_session_date,
    is_hk_market_open,
    is_us_market_open,
    overview_ttl,
    parse_quote_session_date,
    resolve_session_trade_date,
    us_session_date,
)

BJ = timezone(timedelta(hours=8))


def _bj(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=BJ)


def test_hk_open_weekday_window():
    assert is_hk_market_open(_bj(2026, 8, 24, 9, 0)) is True
    assert is_hk_market_open(_bj(2026, 8, 24, 12, 30)) is True
    assert is_hk_market_open(_bj(2026, 8, 24, 16, 15)) is True
    assert is_hk_market_open(_bj(2026, 8, 24, 8, 59)) is False
    assert is_hk_market_open(_bj(2026, 8, 24, 16, 16)) is False


def test_hk_open_weekend_off():
    assert is_hk_market_open(_bj(2026, 8, 22, 10, 0)) is False
    assert is_hk_market_open(_bj(2026, 8, 23, 10, 0)) is False


def test_us_open_dst_approx():
    assert is_us_market_open(_bj(2026, 8, 24, 21, 30)) is True  # Mon night
    assert is_us_market_open(_bj(2026, 8, 25, 2, 0)) is True   # Tue 02:00 = Mon session
    assert is_us_market_open(_bj(2026, 8, 22, 2, 0)) is True   # Sat 02:00 = Fri session
    assert is_us_market_open(_bj(2026, 8, 23, 21, 30)) is True  # Sun night DST
    assert is_us_market_open(_bj(2026, 8, 24, 10, 0)) is False
    assert is_us_market_open(_bj(2026, 8, 22, 10, 0)) is False


def test_session_dates():
    assert hk_session_date(_bj(2026, 8, 24, 10, 56)) == "2026-08-24"
    assert us_session_date(_bj(2026, 8, 24, 22, 0)) == "2026-08-24"
    assert us_session_date(_bj(2026, 8, 25, 2, 0)) == "2026-08-24"
    assert us_session_date(_bj(2026, 8, 24, 10, 0)) == "2026-08-21"


def test_parse_quote_session_date_tolerant():
    assert parse_quote_session_date("2026-08-24T11:00:00+08:00") == "2026-08-24"
    assert parse_quote_session_date("20260824110000") == "2026-08-24"
    assert parse_quote_session_date("2026/08/24 11:00:00") == "2026-08-24"
    assert parse_quote_session_date("08-24 11:00") is None
    assert parse_quote_session_date("") is None
    assert parse_quote_session_date(None) is None


def test_resolve_intraday_uses_calendar_today():
    got = resolve_session_trade_date(
        session_date="2026-08-24",
        market_open=True,
        open_dates=["2026-08-21", "2026-08-24"],
        daily_as_of="2026-08-21",
        quote_date="2026-08-24",
    )
    assert got == "2026-08-24"


def test_resolve_intraday_empty_tencent_time_ok():
    got = resolve_session_trade_date(
        session_date="2026-08-24",
        market_open=True,
        open_dates=["2026-08-21", "2026-08-24"],
        daily_as_of="2026-08-21",
        quote_date=None,
    )
    assert got == "2026-08-24"


def test_resolve_stale_quote_falls_back():
    got = resolve_session_trade_date(
        session_date="2026-08-24",
        market_open=True,
        open_dates=["2026-08-21", "2026-08-24"],
        daily_as_of="2026-08-21",
        quote_date="2026-08-21",
    )
    assert got == "2026-08-21"


def test_resolve_after_hours_last_open():
    got = resolve_session_trade_date(
        session_date="2026-08-22",
        market_open=False,
        open_dates=["2026-08-20", "2026-08-21"],
        daily_as_of="2026-08-21",
        quote_date=None,
    )
    assert got == "2026-08-21"


def test_resolve_no_calendar_after_hours_keeps_daily_as_of():
    got = resolve_session_trade_date(
        session_date="2026-08-24",
        market_open=False,
        open_dates=[],
        daily_as_of="2026-08-21",
        quote_date=None,
    )
    assert got == "2026-08-21"


def test_overview_ttl():
    assert overview_ttl(True, True) == TTL_INTRADAY
    assert overview_ttl(True, False) == TTL_OK
    assert overview_ttl(False, True) == TTL_FAIL
