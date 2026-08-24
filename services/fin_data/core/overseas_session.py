"""港股 / 美股看板：盘中窗口、会话日、交易日口径、overview TTL。

不连库、不调上游。交易日历 open_dates 由调用方注入。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

BJ_TZ = timezone(timedelta(hours=8))

TTL_OK = 5 * 60
TTL_INTRADAY = 30
TTL_FAIL = 60

HK_OPEN_START_MIN = 9 * 60
HK_OPEN_END_MIN = 16 * 60 + 15
US_OPEN_START_MIN = 21 * 60 + 30
US_OPEN_END_MIN = 4 * 60


def now_bj(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(BJ_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=BJ_TZ)
    return now.astimezone(BJ_TZ)


def normalize_date(value: Any) -> str | None:
    """把 YYYYMMDD / YYYY-MM-DD / datetime 收成 YYYY-MM-DD。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    s = str(value).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        try:
            year = int(digits[0:4])
        except ValueError:
            return None
        if 1990 <= year <= 2100:
            return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def parse_quote_session_date(time_str: Any) -> str | None:
    """解析腾讯行情 time。港美 fields[30] 常非 14 位，失败返回 None，不抛。"""
    if time_str is None:
        return None
    s = str(time_str).strip()
    if not s:
        return None
    return normalize_date(s)


def is_hk_market_open(now: datetime | None = None) -> bool:
    """港股盘中粗判：北京时间周一至五 09:00–16:15（含午休与收市竞价）。"""
    dt = now_bj(now)
    if int(dt.weekday()) >= 5:
        return False
    hm = int(dt.hour) * 60 + int(dt.minute)
    return HK_OPEN_START_MIN <= hm <= HK_OPEN_END_MIN


def is_us_market_open(now: datetime | None = None) -> bool:
    """美股盘中粗判（北京时间，夏令时近似）。

    - 周日 21:30 起 / 周一至五 21:30 起：当晚开盘
    - 周一至六 00:00–04:00：昨夜场次仍在进行
    """
    dt = now_bj(now)
    hm = int(dt.hour) * 60 + int(dt.minute)
    wd = int(dt.weekday())
    if hm >= US_OPEN_START_MIN:
        return wd <= 4 or wd == 6
    if hm < US_OPEN_END_MIN:
        return wd <= 5
    return False


def hk_session_date(now: datetime | None = None) -> str:
    """港股会话日 = 北京日历日。"""
    return now_bj(now).date().isoformat()


def us_session_date(now: datetime | None = None) -> str:
    """美股会话日（北京时间映射）。

    盘中：21:30 后用当天，04:00 前用昨天。
    盘后 04:00–21:30：上一已开场次（昨天往回落到工作日）。
    """
    dt = now_bj(now)
    if is_us_market_open(dt):
        if dt.hour > 21 or (dt.hour == 21 and dt.minute >= 30):
            return dt.date().isoformat()
        return (dt.date() - timedelta(days=1)).isoformat()
    candidate = dt.date() - timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate -= timedelta(days=1)
    return candidate.isoformat()


def last_open_on_or_before(open_dates: list[str], as_of: str) -> str | None:
    """open_dates / as_of 为 YYYY-MM-DD，返回 <= as_of 的最近开市日。"""
    target = (normalize_date(as_of) or "").replace("-", "")
    if not target:
        return None
    best: str | None = None
    for raw in open_dates or []:
        iso = normalize_date(raw)
        if not iso:
            continue
        key = iso.replace("-", "")
        if key <= target and (best is None or key > best.replace("-", "")):
            best = iso
    return best


def resolve_session_trade_date(
    *,
    session_date: str,
    market_open: bool,
    open_dates: list[str],
    daily_as_of: str | None,
    quote_date: str | None,
) -> str | None:
    """会话交易日：盘中用日历今日（腾讯 time 为空不阻塞）；否则最近开市日。

    Tushare 日线末日只应放在 daily_as_of，不在这里当盘中 trade_date。
    """
    session = normalize_date(session_date)
    as_of = normalize_date(daily_as_of)
    qdate = normalize_date(quote_date)
    if not session:
        return as_of
    tencent_ok = qdate is None or qdate == session
    open_set = {normalize_date(d) for d in (open_dates or []) if normalize_date(d)}
    if market_open and tencent_ok:
        if not open_set or session in open_set:
            return session
        return last_open_on_or_before(list(open_set), session) or session
    if qdate and open_set:
        return last_open_on_or_before(list(open_set), qdate) or as_of
    if open_set:
        return last_open_on_or_before(list(open_set), session) or as_of
    return as_of


def overview_ttl(ok: bool, market_open: bool) -> float:
    """盘中成功 30s，盘后成功 5min，失败 60s。"""
    if not ok:
        return TTL_FAIL
    return TTL_INTRADAY if market_open else TTL_OK


def mmdd(value: Any) -> str:
    iso = normalize_date(value)
    if not iso:
        return ""
    return iso[5:7] + "-" + iso[8:10]


def tencent_quote_date(tencent: dict[str, Any] | None, symbol: str) -> str | None:
    if not tencent:
        return None
    item = tencent.get(symbol)
    if not isinstance(item, dict):
        return None
    return parse_quote_session_date(item.get("time"))
