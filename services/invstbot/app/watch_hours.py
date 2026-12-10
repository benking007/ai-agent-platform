"""Watch trading sessions locked to each market's exchange timezone."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta

from templates.task_scripts._common import normalize_security

from .market_time import BEIJING_TZ, HONG_KONG_TZ, NEW_YORK_TZ
from .open_financedb import OpenFinanceDbClient, OpenFinanceDbError

logger = logging.getLogger(__name__)
SHANGHAI = BEIJING_TZ
SESSIONS = {
    "GLOBAL": "全球金属 周日18:00-周五18:00（美东时间，含夏冬令时）",
    "A": "A 股 09:30-11:30 / 13:00-15:00（北京时间）",
    "HK": "港股 09:30-12:00 / 13:00-16:00（香港时间）",
    "US": "美股 09:30-16:00（美东时间，含夏冬令时）",
}
_calendar_cache: dict[tuple[str, str], tuple[bool, float]] = {}
_calendar_lock = threading.Lock()
_CALENDARS = {"A": "trade_cal", "HK": "hk_tradecal", "US": "us_tradecal"}


def infer_market(params: dict) -> str:
    if str(params.get("symbol") or "").strip().upper() in {"XAUUSD", "XAGUSD", "GC"}:
        return "GLOBAL"
    explicit = str(params.get("market") or "").strip().upper()
    if explicit in SESSIONS:
        return explicit
    try:
        return normalize_security(params.get("symbol"))[1]
    except ValueError:
        return "A"


def is_trading_day(market: str, day, *, today) -> bool:
    key = market, day.strftime("%Y%m%d")
    # Keep yesterday for the overnight US session, expire older dates.
    oldest = (today - timedelta(days=1)).strftime("%Y%m%d")
    with _calendar_lock:
        for old in list(_calendar_cache):
            if old[1] < oldest or _calendar_cache[old][1] <= time.monotonic():
                del _calendar_cache[old]
        if key in _calendar_cache:
            return _calendar_cache[key][0]
        dataset_id = _CALENDARS[market]
        try:
            page = OpenFinanceDbClient().get_rows(
                dataset_id,
                start=key[1],
                end=key[1],
                fields="cal_date,is_open",
                limit=20,
            )
            rows = [row for row in page.rows if isinstance(row, dict)]
            values = [
                str(row.get("is_open"))
                for row in rows
                if str(row.get("cal_date", key[1])).replace("-", "") == key[1]
            ]
            if not values or any(v not in {"0", "1", "True", "False"} for v in values):
                raise ValueError("invalid trade calendar response")
            opened = any(v in {"1", "True"} for v in values)
            ttl = 86400
        except (
            OpenFinanceDbError,
            ValueError,
            TypeError,
            KeyError,
            OSError,
            RuntimeError,
        ):
            logger.warning("watch calendar unavailable: %s %s; using weekdays", *key)
            opened = day.weekday() < 5
            ttl = 60  # Retry soon after an upstream outage, without a poll storm.
        _calendar_cache[key] = opened, time.monotonic() + ttl
        return opened


def watch_session(params: dict, *, now: datetime | None = None) -> tuple[bool, str]:
    current = now or datetime.now(SHANGHAI)
    if current.tzinfo is None:
        current = current.replace(tzinfo=SHANGHAI)
    market = infer_market(params)
    if market == "GLOBAL":
        # Continuous COMEX/CME electronic session in America/New_York with DST:
        # [Sunday 18:00 ET, Friday 18:00 ET).
        et_now = current.astimezone(NEW_YORK_TZ)
        et_minute = (
            et_now.hour * 60
            + et_now.minute
            + et_now.second / 60
            + et_now.microsecond / 60000000
        )
        sunday_idx = (et_now.weekday() + 1) % 7
        week_minute = sunday_idx * 1440 + et_minute
        return 18 * 60 <= week_minute < 5 * 1440 + 18 * 60, (
            f"非交易时段，已跳过（{SESSIONS[market]}）"
        )
    if market == "US":
        local = current.astimezone(NEW_YORK_TZ)
        minute_of_day = (
            local.hour * 60
            + local.minute
            + local.second / 60
            + local.microsecond / 60000000
        )
        in_session = 9 * 60 + 30 <= minute_of_day <= 16 * 60
        day = local.date()
    else:
        zone = HONG_KONG_TZ if market == "HK" else BEIJING_TZ
        local = current.astimezone(zone)
        minute_of_day = (
            local.hour * 60
            + local.minute
            + local.second / 60
            + local.microsecond / 60000000
        )
        morning_end, afternoon_end = (690, 900) if market == "A" else (720, 960)
        in_session = (
            570 <= minute_of_day <= morning_end
            or 780 <= minute_of_day <= afternoon_end
        )
        day = local.date()
    allowed = in_session and is_trading_day(market, day, today=day)
    return allowed, f"非交易时段，已跳过（{SESSIONS[market]}）"
