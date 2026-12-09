"""Watch trading sessions in Shanghai time; US hours intentionally fixed."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from templates.task_scripts._common import normalize_security

from .open_financedb import OpenFinanceDbClient, OpenFinanceDbError

logger = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")
SESSIONS = {
    "GLOBAL": "全球金属 周一06:00-周六06:00（北京时间，不含结束时刻）",
    "A": "A 股 09:30-11:30 / 13:00-15:00",
    "HK": "港股 09:30-12:00 / 13:00-16:00",
    "US": "美股 21:30-次日04:00",
}
_calendar_cache: dict[tuple[str, str], tuple[bool, float]] = {}
_calendar_lock = threading.Lock()
_CALENDARS = {"A": "trade_cal", "HK": "hk_tradecal", "US": "us_tradecal"}


def infer_market(params: dict) -> str:
    if str(params.get("symbol") or "").strip().upper() in {"XAUUSD", "XAGUSD"}:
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
    now = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    market = infer_market(params)
    hour = now.hour * 60 + now.minute + now.second / 60 + now.microsecond / 60000000
    day = now.date()
    if market == "GLOBAL":
        # Product scheduling convention, not an exchange holiday calendar.
        # Continuous [Monday 06:00, Saturday 06:00), without daily breaks.
        week_minute = now.weekday() * 1440 + hour
        return 360 <= week_minute < 5 * 1440 + 360, (
            f"非交易时段，已跳过（{SESSIONS[market]}）"
        )
    if market == "US":
        in_session = hour >= 21 * 60 + 30 or hour <= 4 * 60
        if hour <= 4 * 60:
            day -= timedelta(days=1)
    else:
        morning_end, afternoon_end = (690, 900) if market == "A" else (720, 960)
        in_session = 570 <= hour <= morning_end or 780 <= hour <= afternoon_end
    allowed = in_session and is_trading_day(market, day, today=now.date())
    return allowed, f"非交易时段，已跳过（{SESSIONS[market]}）"
