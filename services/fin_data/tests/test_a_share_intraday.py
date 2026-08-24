# -*- coding: utf-8 -*-
"""A 股看板盘中窗口判定（不连库）。"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.a_share_market import is_intraday_session, session_trade_date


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
