"""A股交易日期集中口径（2026-08-24 优化：从 core/a_share_market.py 迁移）。

统一规则：
- 所有「当前时刻」一律用 BJ_TZ（UTC+8），不绑宿主时区。
- last_completed_trade_date(cutoff=...) 支持按数据源指定切日点：
  "15:00" 行情类（默认） / "17:30" 龙虎榜类（T 日 17:00 后才有）
- 内部依赖 _query_one / ymd_iso 通过函数内延迟 import，
  避免与 core.a_share_market 循环依赖（a_share_market 顶部 re-export 本模块）。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from typing import Any

BJ_TZ = None  # 占位，运行时从 _timeutil 导入（保持单一来源）
try:
    from core._timeutil import BJ_TZ as _BJ
    BJ_TZ = _BJ
except Exception:  # pragma: no cover
    from datetime import timezone
    BJ_TZ = timezone(timedelta(hours=8))

# 盘中窗口：北京时间周一至五 09:15–16:15（含端点）。
INTRADAY_START_MIN = 9 * 60 + 15
INTRADAY_END_MIN = 16 * 60 + 15


def _query_one(sql: str, params: tuple = ()) -> dict | None:
    from core.a_share_market import _query_one  # 延迟导入，规避循环

    return _query_one(sql, params)


def _ymd_iso(v: Any) -> str | None:
    from core.a_share_market import ymd_iso as _ymd

    return _ymd(v)


def today_bj() -> date:
    return datetime.now(BJ_TZ).date()


def now_naive() -> datetime:
    return datetime.now(BJ_TZ).replace(tzinfo=None)


def now_iso() -> str:
    return datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S+08:00")


def is_intraday_session(now: datetime | None = None) -> bool:
    """交易日盘中窗口：北京时间周一至五 09:15–16:15。"""
    dt = now if now is not None else datetime.now(BJ_TZ)
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    if int(dt.weekday()) >= 5:
        return False
    hm = int(dt.hour) * 60 + int(dt.minute)
    return INTRADAY_START_MIN <= hm <= INTRADAY_END_MIN


def session_trade_date(now: datetime | None = None) -> str:
    """盘中用本地日历日（不回落到宽度表最新日）。"""
    dt = now if now is not None else datetime.now(BJ_TZ)
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt.date().isoformat()


def _naive_bj(now: datetime | None = None) -> datetime:
    dt = now if now is not None else datetime.now(BJ_TZ)
    if dt.tzinfo is not None:
        dt = dt.astimezone(BJ_TZ).replace(tzinfo=None)
    return dt


def _weekday_prev_open(d: date) -> date:
    cur = d - timedelta(days=1)
    while int(cur.weekday()) >= 5:
        cur -= timedelta(days=1)
    return cur


def _is_open_trade_date(d: date) -> bool:
    """优先交易日历表；失败则 weekday<5。"""
    iso = d.isoformat()
    compact = iso.replace("-", "")
    row = _query_one(
        "SELECT is_trade_day FROM core_trade_calendar "
        "WHERE market IN ('SH','SZ') AND trade_date IN (?, ?) LIMIT 1",
        (iso, compact),
    )
    if row and row.get("is_trade_day") is not None:
        try:
            return int(row["is_trade_day"]) == 1
        except (TypeError, ValueError):
            pass
    row = _query_one(
        "SELECT MAX(is_open) AS is_open FROM tushare_trade_cal WHERE cal_date IN (?, ?)",
        (iso, compact),
    )
    if row and row.get("is_open") is not None:
        try:
            return int(row["is_open"]) == 1
        except (TypeError, ValueError):
            pass
    return int(d.weekday()) < 5


def _prev_open_trade_date(d: date) -> str:
    iso = d.isoformat()
    compact = iso.replace("-", "")
    row = _query_one(
        "SELECT MAX(trade_date) AS d FROM core_trade_calendar "
        "WHERE market IN ('SH','SZ') AND is_trade_day = 1 AND trade_date < ?",
        (iso,),
    )
    got = _ymd_iso((row or {}).get("d"))
    if got:
        return got
    row = _query_one(
        "SELECT MAX(cal_date) AS d FROM tushare_trade_cal "
        "WHERE is_open = 1 AND cal_date < ?",
        (compact,),
    )
    got = _ymd_iso((row or {}).get("d"))
    if got:
        return got
    return _weekday_prev_open(d).isoformat()


def _cutoff_minutes(cutoff: str) -> int:
    """'15:00'/'17:30' → 分钟；默认 15:00。"""
    try:
        hh, mm = str(cutoff).split(":")
        return int(hh) * 60 + int(mm)
    except (TypeError, ValueError):
        return 15 * 60


def last_completed_trade_date(now: datetime | None = None, cutoff: str = "15:00") -> str:
    """最近已完成交易日：cutoff 时间前=上一交易日；后=当日（若开市）。

    cutoff 建议：行情类 15:00（默认）；龙虎榜/两融类 17:30（T 日数据更晚出齐）。
    """
    dt = _naive_bj(now)
    today = dt.date()
    hm = int(dt.hour) * 60 + int(dt.minute)
    if hm < _cutoff_minutes(cutoff):
        return _prev_open_trade_date(today)
    if _is_open_trade_date(today):
        return today.isoformat()
    return _prev_open_trade_date(today)
