#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""paper trade 定时任务入口。"""

from __future__ import annotations

import traceback
from datetime import datetime, timezone, timedelta

from services.paper_trade import close_due_positions, execute_weekly_run_and_buy, is_trade_day, refresh_open_positions

BEIJING_TZ = timezone(timedelta(hours=8))


def weekly_buy_job() -> dict:
    now = datetime.now(BEIJING_TZ)
    trade_date = now.strftime("%Y-%m-%d")
    if not is_trade_day("ashare", trade_date):
        return {"ok": True, "skipped": True, "reason": "not_trade_day", "trade_date": trade_date}
    try:
        return execute_weekly_run_and_buy(trade_date=trade_date, dry_run=False)
    except Exception as e:
        return {"ok": False, "error": str(e), "traceback": traceback.format_exc(), "trade_date": trade_date}


def daily_sell_job() -> dict:
    now = datetime.now(BEIJING_TZ)
    trade_date = now.strftime("%Y-%m-%d")
    try:
        return close_due_positions(trade_date=trade_date)
    except Exception as e:
        return {"ok": False, "error": str(e), "traceback": traceback.format_exc(), "trade_date": trade_date}


def weekly_snapshot_job() -> dict:
    now = datetime.now(BEIJING_TZ)
    trade_date = now.strftime("%Y-%m-%d")
    if not is_trade_day("ashare", trade_date):
        return {"ok": True, "skipped": True, "reason": "not_trade_day", "trade_date": trade_date}
    try:
        return refresh_open_positions(write_snapshot=True)
    except Exception as e:
        return {"ok": False, "error": str(e), "traceback": traceback.format_exc(), "trade_date": trade_date}
