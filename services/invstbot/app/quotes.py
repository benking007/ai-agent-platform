# -*- coding: utf-8 -*-
"""自选行情：读/写 quote_cache。

A 股实时仍读 ``rt_k``。港股实时读 ``rt_hk_k``，场内 ETF 实时读 ``rt_etf_k``。
美股现价读 ``rt_us_k``，没有快照时留 ``us_daily``。52 周仍读日线。
港股 52 周读 ``hk_daily``，场内 ETF 52 周读 ``fund_daily``。
贵金属 ``XAUUSD``、``XAGUSD``、``GC``、``AU9999``、``AUTD`` 读 ``rt_precious``。
港美指数盘中读 ``rt_global_idx``，日线仍读 ``index_global``。
自选不读外汇，六个字母的代码也不再拿去拉行情。
对不上 rt_k、rt_etf_k、rt_hk_k、rt_idx_k、rt_sw_k、rt_cb_k、rt_precious、
rt_us_k、rt_global_idx 的代码留空，不再打 fin-data 实时报价。
B 股、国债逆回购、通达信和同花顺板块实时本来就没有，也留空。
小数沿用上游字符串，计算用 Decimal，不在这里转成 float。
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import math
import re
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from .a_share_open import (
    a_share_equity_open_code,
    fetch_daily_rows,
    fetch_realtime_quotes,
)
from .asset_identity import get_asset_identity_resolver, resolve_asset_identity
from .db import get_conn, quote_cache_has_as_of
from .market_time import (
    BEIJING_TZ,
    is_within_window,
    market_today,
    normalize_quote_as_of,
    parse_market_ts,
)
from .open_cutover import _realtime_target, bse_old_ts_code, no_realtime_symbol
from .open_financedb import OpenFinanceDbClient, OpenFinanceDbError

logger = logging.getLogger(__name__)

STALE_SECONDS = 3  # 盘中行情过期阈值（3 秒），前端 3s 轮询实现近实时刷新
_KLINE_GAP = 1.0 / 3.0  # 52w 限速 3 次/秒
_52W_TTL_SECONDS = 3600  # 52 周高低是日线级数据，盘中不变：1 小时 TTL 复用，避免每次 45s 刷新重拉上游
_52W_CACHE_MAX = 512
_52W_CACHE: OrderedDict[str, tuple[float, float | None, float | None]] = OrderedDict()
_52W_LOCK = asyncio.Lock()
_REFRESH_RUNNING = False  # 刷新任务去重：3s 轮询下并发 stale 请求不重复堆任务
_REALTIME_ATTEMPTS = 2
_REALTIME_RETRY_BACKOFF_SECONDS = 0.2
_TRANSIENT_QUOTE_CODES = {
    "upstream_timeout",
    "upstream_unreachable",
    "upstream_fault",
    "upstream_unavailable",
}
_LAST_GOOD_QUOTES: dict[str, dict] = {}
_QUOTE_DEGRADED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "myfund_quote_fetch_degraded",
    default=False,
)
_QUOTE_PARTIAL: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "myfund_quote_fetch_partial",
    default=False,
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_ts(
    value: str | None,
    *,
    naive_tz: timezone | Any = timezone.utc,
) -> datetime | None:
    return parse_market_ts(value, naive_tz=naive_tz)


def is_stale(updated_at: str | None) -> bool:
    dt = parse_ts(updated_at)
    if dt is None:
        return True
    return (datetime.now(timezone.utc) - dt).total_seconds() > STALE_SECONDS


def to_quote_symbol(
    symbol: str,
    type_: str = "stock",
    market: str | None = None,
    exchange: str | None = None,
) -> str:
    """watchlist symbol → 腾讯 / realtime quotes 前缀（sh/sz/bj/hk/us）。"""
    s = (symbol or "").strip()
    item_type = (type_ or "stock").strip().lower()
    declared_market = market
    if not declared_market and item_type in {"hk", "us"}:
        declared_market = item_type.upper()
    asset_kind = "fund" if item_type == "fund" else "equity"
    identity = resolve_asset_identity(
        s,
        market=declared_market,
        exchange=exchange,
        asset_kind=asset_kind,
    )
    # ``legacy_realtime`` preserves the old watchlist behavior for a bare OTC
    # code; those rows are excluded from 52w below but may still share a quote tab.
    return identity.output("realtime") or identity.output("legacy_realtime") or s


def quote_kind(type_: str, market: str | None = None) -> str:
    """watchlist 行 → 行情类别：stock（A股）/ hk（港股）/ us（美股）/ fund（基金）。"""
    t = (type_ or "").strip().lower()
    mkt = (market or "").upper()
    if t in ("hk", "us"):
        return t
    if mkt in ("HK", "US"):
        return mkt.lower()
    if t == "fund":
        return "fund"
    return "stock"


def is_otc_fund(symbol: str | None) -> bool:
    """Use the shared identity rules to distinguish OTC from listed funds."""
    identity = resolve_asset_identity(symbol or "", asset_kind="fund")
    return identity.resolved and identity.listing_type == "off_exchange"


def is_52w_eligible(type_: str, market: str | None = None, symbol: str | None = None) -> bool:
    """A 股/港股/美股都拉 52 周；场内 ETF（type=fund 且不含 .OF）也拉；场外基金不拉。"""
    if quote_kind(type_, market) != "fund":
        return True
    return bool(symbol) and not is_otc_fund(symbol)


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n):
        return None
    return n


def _as_stored(value: Any) -> Any:
    """留给 quote_cache 的原值。字符串小数不转 float，非有限值统一收成 NULL。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text or text.lower() in {
            "nan",
            "+nan",
            "-nan",
            "inf",
            "+inf",
            "-inf",
            "infinity",
            "+infinity",
            "-infinity",
        }:
            return None
        return text
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        if isinstance(value, float):
            if not math.isfinite(value):
                return None
            number = Decimal(str(value))
        else:
            number = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() else None


def _change_text(close: Any, prev: Any) -> str | None:
    left, right = _decimal(close), _decimal(prev)
    if left is None or right is None or right <= 0:
        return None
    text = format((left / right - Decimal(1)) * Decimal(100), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _change_amount_text(close: Any, prev: Any) -> str | None:
    left, right = _decimal(close), _decimal(prev)
    if left is None or right is None or right <= 0:
        return None
    text = format(left - right, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _given(value: Any) -> bool:
    return value is not None and value != ""


def _first_given(row: dict, *keys: str) -> Any:
    for key in keys:
        value = row.get(key)
        if _given(value):
            return value
    return None


_DAILY_FALLBACK = {
    "rt_k": ("daily", "pct_chg"),
    "rt_etf_k": ("fund_daily", "pct_chg"),
    "rt_hk_k": ("hk_daily", "pct_chg"),
    # rt_idx_k、rt_sw_k 已在金融库全局开关里，不另做用户授权。
    # 404 或没有快照时仍退日线，不退 fin-data。开关打开后 404 应消失，退路留着。
    "rt_idx_k": ("index_daily", "pct_chg"),
    "rt_sw_k": ("sw_daily", "pct_change"),
    "rt_cb_k": ("cb_daily", "pct_chg"),
}
_BSE_MAP: dict[str, str] | None = None
# rt_global_idx 固定名单。别名折到规范代码后再请求；返回行的 ts_code 是请求代码。
GLOBAL_INDEX_CODES = frozenset({"HSI", "HSTECH", "HSCEI", "NDX", "SPX", "DJI", "IXIC"})
_GLOBAL_INDEX_ALIAS = {
    "DJIA": "DJI",
    "INDU": "DJI",
    "COMP": "IXIC",
    "GSPC": "SPX",
    "INX": "SPX",
}
_HK_GLOBAL_INDEXES = frozenset({"HSI", "HSTECH", "HSCEI"})
_HK_INDEX_FRESH_SECONDS = 20 * 60
_PRECIOUS_CODES = frozenset({"XAUUSD", "XAGUSD", "GC", "AU9999", "AUTD"})
# us_daily 没有这些指数。金融库指定指数表之前，不向 us_daily 要它们。
_US_INDEX_TICKERS = frozenset({
    "NDX",
    "SPX",
    "DJI",
    "DJIA",
    "IXIC",
    "RUT",
    "VIX",
    "SOX",
    "COMP",
    "GSPC",
    "INDU",
    "NYA",
    "OEX",
    "MID",
    "INX",
})


def _is_us_quote_symbol(symbol: str) -> bool:
    """自选美股是小写 ``us`` 前缀加代码，例如 ``usAAPL``。``USDCNY`` 这种六个字母不是美股。"""
    return bool(re.fullmatch(r"us[A-Za-z][A-Za-z0-9.\-]*", (symbol or "").strip()))


def _us_ticker(symbol: str) -> str:
    raw = (symbol or "").strip()
    if raw.lower().startswith("us") and len(raw) > 2 and raw[2].isalpha():
        raw = raw[2:]
    body = raw.upper().split(".", 1)[0]
    if body.startswith("^"):
        body = body[1:]
    return body


def is_us_index_symbol(symbol: str) -> bool:
    """美股指数没有 ``us_daily`` 行。``usNDX``、``NDX`` 都算。"""
    return _us_ticker(symbol) in _US_INDEX_TICKERS


def _precious_code(symbol: str) -> str | None:
    code = (symbol or "").strip().upper()
    if code in _PRECIOUS_CODES:
        return code
    return None


def _is_fx_quote_symbol(symbol: str) -> bool:
    """自选不读这些代码。识别出来后直接跳过，不请求 fin-data。"""
    raw = (symbol or "").strip()
    if not raw or _is_us_quote_symbol(raw):
        return False
    low = raw.lower()
    upper = raw.upper()
    if low.startswith(("fx", "wh")):
        return True
    if upper.endswith((".FX", ".FXCM")):
        return True
    body = upper.split(".", 1)[0]
    return bool(re.fullmatch(r"[A-Z]{6}", body))


def _us_daily_code(symbol: str) -> str:
    raw = (symbol or "").strip()
    if raw.lower().startswith("us") and len(raw) > 2 and raw[2].isalpha():
        raw = raw[2:]
    return raw.upper()


def _hk_ts_code(symbol: str) -> str | None:
    text = (symbol or "").strip()
    probe = text
    if not (text.lower().startswith("hk") or text.upper().endswith(".HK")):
        probe = f"hk{text}"
    target = _realtime_target(probe)
    if target and target[0] == "rt_hk_k":
        return target[1]
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return None
    return f"{digits[-5:].zfill(5)}.HK"


def _bse_n_code(client: OpenFinanceDbClient, old_code: str) -> str | None:
    """北交所旧代码换成现行代码。全表缓存在进程里，不按旧代码过滤。"""
    global _BSE_MAP
    if _BSE_MAP is None:
        mapping: dict[str, str] = {}
        cursor: str | None = None
        restarts = 0
        while True:
            try:
                page = client.get_rows("bse_mapping", cursor=cursor, limit=1000)
            except OpenFinanceDbError as exc:
                if exc.status == 409 and cursor and restarts < 3:
                    restarts += 1
                    cursor = None
                    mapping.clear()
                    continue
                mapping = {}
                break
            for row in page.rows:
                if not isinstance(row, dict):
                    continue
                old = str(row.get("o_code") or "").strip().upper()
                new = str(row.get("n_code") or "").strip().upper()
                if not old or not new:
                    continue
                mapping[old] = new
                mapping[old.split(".", 1)[0]] = new
            if not page.next_cursor or not page.rows:
                break
            cursor = page.next_cursor
        _BSE_MAP = mapping
    key = old_code.strip().upper()
    return _BSE_MAP.get(key) or _BSE_MAP.get(key.split(".", 1)[0])


def _index_body(symbol: str) -> str:
    raw = (symbol or "").strip()
    body = raw
    low = raw.lower()
    if low.startswith(("us", "hk")) and len(raw) > 2 and raw[2].isalpha():
        body = raw[2:]
    code = body.upper().split(".", 1)[0]
    if code.startswith("^"):
        code = code[1:]
    return code


def global_index_code(symbol: str) -> str | None:
    """港美指数的规范代码。DJIA、INDU→DJI，COMP→IXIC，GSPC、INX→SPX。

    NDX 保持 NDX，不换成 IXIC。名单外的代码返回 None。
    """
    code = _GLOBAL_INDEX_ALIAS.get(_index_body(symbol), _index_body(symbol))
    if code in GLOBAL_INDEX_CODES:
        return code
    return None


def _collected_within(row: dict, seconds: int) -> bool:
    """是否还在刷新看 collected_at。没有这个时间或时钟超前异常都不当有效盘中。"""
    return is_within_window(row.get("collected_at"), seconds, naive_tz=timezone.utc)


def load_index_global_quote(symbol: str) -> dict | None:
    """``index_global`` 的最新一行。读不到就缺着，NDX 不换成 IXIC。"""
    code = global_index_code(symbol)
    if code is None:
        return None
    row = _latest_daily(OpenFinanceDbClient(), "index_global", code)
    if row is None:
        return None
    return _quote_from_daily(symbol, row, "pct_chg", "open_financedb:index_global")


def classify_watchlist_symbols(
    symbols: list[str],
) -> tuple[list[str], list[str], list[str], list[str], list[str]]:
    """开放实时、美股、贵金属、港美指数，以及对不上这些表、留空的代码。

    外汇不在其中。对不上开放实时表的代码放在最后一组，调用方留空，
    不再打 fin-data ``/api/v1/realtime/quotes``。B 股、逆回购和板块指数也留空。
    """
    realtime: list[str] = []
    us: list[str] = []
    precious: list[str] = []
    indexes: list[str] = []
    pending: list[str] = []
    for symbol in symbols:
        text = (symbol or "").strip()
        if not text:
            continue
        if _precious_code(text):
            precious.append(text)
            continue
        if _is_fx_quote_symbol(text):
            continue
        if no_realtime_symbol(text):
            continue
        if global_index_code(text):
            indexes.append(text)
            continue
        if is_us_index_symbol(text):
            continue
        if bse_old_ts_code(text):
            realtime.append(text)
            continue
        if _is_us_quote_symbol(text):
            us.append(text)
            continue
        if _realtime_target(text):
            realtime.append(text)
            continue
        pending.append(text)
    return realtime, us, precious, indexes, pending


def _latest_daily(client: OpenFinanceDbClient, dataset_id: str, code: str) -> dict | None:
    try:
        page = client.get_rows(dataset_id, code=code, limit=1)
    except OpenFinanceDbError:
        return None
    rows = [row for row in page.rows if isinstance(row, dict)]
    if not rows:
        return None
    return max(rows, key=lambda row: str(row.get("trade_date") or ""))


def _daily_window(dataset_id: str, code: str, start: str, end: str) -> list[dict]:
    page = OpenFinanceDbClient().get_rows(
        dataset_id, code=code, start=start, end=end, limit=250
    )
    rows = [row for row in page.rows if isinstance(row, dict)]
    rows.sort(key=lambda row: str(row.get("trade_date") or ""))
    return rows[-250:]


def _quote_from_realtime(symbol: str, row: dict, dataset_id: str) -> dict:
    close = _first_given(row, "close", "last", "price")
    prev = _first_given(row, "pre_close", "prev_close", "last_close")
    pct = _change_text(close, prev)
    if pct is None:
        pct = _first_given(row, "change_percent", "pct_chg", "pct_change", "change_pct")
    change = row.get("change")
    if not _given(change):
        change = _change_amount_text(close, prev)
    raw_time = row.get("source_time") or row.get("trade_time") or row.get("collected_at")
    as_of = normalize_quote_as_of(raw_time, naive_tz=BEIJING_TZ)
    return {
        "symbol": symbol,
        "last": close,
        "prev_close": prev,
        "change": change,
        "change_percent": pct,
        "open": row.get("open"),
        "high": row.get("high"),
        "low": row.get("low"),
        "name": row.get("name"),
        "time": as_of,
        "as_of": as_of,
        "quote_source": f"open_financedb:{dataset_id}",
    }


def _quote_from_daily(symbol: str, row: dict, pct_field: str, source: str) -> dict:
    close = row.get("close")
    prev = row.get("pre_close")
    pct = _first_given(row, pct_field, "pct_chg", "pct_change", "change_percent", "change_pct")
    if not _given(pct):
        pct = _change_text(close, prev)
    change = row.get("change")
    if not _given(change):
        change = _change_amount_text(close, prev)
    as_of = normalize_quote_as_of(row.get("trade_date"))
    return {
        "symbol": symbol,
        "last": close,
        "prev_close": prev,
        "change": change,
        "change_percent": pct,
        "open": row.get("open"),
        "high": row.get("high"),
        "low": row.get("low"),
        "name": row.get("name"),
        "time": as_of,
        "as_of": as_of,
        "quote_source": source,
    }


def _realtime_or_empty(client: OpenFinanceDbClient, dataset_id: str, codes: list[str]) -> dict:
    """读不到快照就当缺失。美股和港美指数随后留日线，不回 fin-data 实时报价。"""
    try:
        return _realtime_body(client, dataset_id, codes)
    except OpenFinanceDbError:
        return {"rows": [], "missing": [code.upper() for code in codes]}


def _realtime_body(client: OpenFinanceDbClient, dataset_id: str, codes: list[str]) -> dict:
    try:
        body = client.get_realtime(dataset_id, codes)
    except OpenFinanceDbError as exc:
        # 404：这张实时表还没对当前调用方发布。申万和交易所指数改读日线。
        if exc.status in (404, 503) or exc.error_code == "realtime_unavailable":
            return {"rows": [], "missing": [code.upper() for code in codes]}
        raise
    if not isinstance(body, dict):
        return {"rows": [], "missing": [code.upper() for code in codes]}
    missing = [
        str(item).strip().upper()
        for item in (body.get("missing_codes") or [])
        if str(item).strip()
    ]
    rows = body.get("rows") if isinstance(body.get("rows"), list) else []
    return {"rows": rows, "missing": missing}


def load_watchlist_open_quotes(symbols: list[str]) -> tuple[list[dict], dict[str, dict]]:
    """把能对上实时表的代码读成自选报价。``rt_k`` / ``rt_etf_k`` / ``rt_hk_k`` 缺失时退回日线。"""
    client = OpenFinanceDbClient()
    grouped: dict[str, list[tuple[str, str]]] = {}
    for symbol in symbols:
        old = bse_old_ts_code(symbol)
        if old:
            mapped = _bse_n_code(client, old)
            if not mapped:
                continue
            grouped.setdefault("rt_k", []).append((symbol, mapped))
            continue
        target = _realtime_target(symbol)
        if not target:
            continue
        dataset_id, code = target
        grouped.setdefault(dataset_id, []).append((symbol, code))
    raw_rows: list[dict] = []
    quotes: dict[str, dict] = {}
    for dataset_id, pairs in grouped.items():
        codes = list(dict.fromkeys(code for _, code in pairs))
        by_code: dict[str, dict] = {}
        missing: set[str] = set()
        for offset in range(0, len(codes), 20):
            body = _realtime_body(client, dataset_id, codes[offset : offset + 20])
            missing.update(body["missing"])
            for row in body["rows"]:
                if not isinstance(row, dict):
                    continue
                raw_rows.append(row)
                ts_code = str(row.get("ts_code") or "").upper()
                if ts_code:
                    by_code[ts_code] = row
        for symbol, code in pairs:
            row = by_code.get(code.upper())
            stale = isinstance(row, dict) and row.get("stale") is True
            incomplete = isinstance(row, dict) and not _given(row.get("close"))
            if dataset_id in _DAILY_FALLBACK and (
                code.upper() in missing or stale or incomplete
            ):
                daily_name, pct_field = _DAILY_FALLBACK[dataset_id]
                daily = _latest_daily(client, daily_name, code)
                if daily is not None:
                    quotes[symbol.strip().lower()] = _quote_from_daily(
                        symbol, daily, pct_field, f"open_financedb:{daily_name}"
                    )
                    continue
            if isinstance(row, dict) and not stale and code.upper() not in missing:
                quotes[symbol.strip().lower()] = _quote_from_realtime(
                    symbol, row, dataset_id
                )
    return raw_rows, quotes


def load_precious_quotes(symbols: list[str]) -> tuple[list[dict], dict[str, dict]]:
    """贵金属读 ``rt_precious``。``stale`` 或缺失时当没有这行，不回退 fin-data。

    AUTD 用代码 AUTD，不用 AU9999 顶替。涨跌幅用表内相对昨收的 change_percent。
    XAUUSD、XAGUSD、GC 的 open、high、low 以当前快照为准。jin.js 修正后，
    旧缓存里的开高低作废。这里不另存这三项；进程内行情缓存随重启清空。
    """
    client = OpenFinanceDbClient()
    pairs = [
        (symbol, code)
        for symbol in symbols
        if (code := _precious_code(symbol))
    ]
    if not pairs:
        return [], {}
    codes = list(dict.fromkeys(code for _, code in pairs))
    raw_rows: list[dict] = []
    by_code: dict[str, dict] = {}
    missing: set[str] = set()
    for offset in range(0, len(codes), 20):
        body = _realtime_body(client, "rt_precious", codes[offset : offset + 20])
        missing.update(body["missing"])
        for row in body["rows"]:
            if not isinstance(row, dict):
                continue
            raw_rows.append(row)
            ts_code = str(row.get("ts_code") or "").upper()
            if ts_code:
                by_code[ts_code] = row
    quotes: dict[str, dict] = {}
    for symbol, code in pairs:
        row = by_code.get(code)
        if (
            code in missing
            or not isinstance(row, dict)
            or row.get("stale") is True
            or not _given(row.get("current_price"))
        ):
            continue
        price = row.get("current_price")
        prev = row.get("last_close")
        pct = row.get("change_percent")
        if not _given(pct):
            pct = _change_text(price, prev)
        change = row.get("change")
        if not _given(change):
            change = _change_amount_text(price, prev)
        raw_time = row.get("source_time") or row.get("collected_at")
        if raw_time:
            as_of = normalize_quote_as_of(raw_time, naive_tz=BEIJING_TZ)
        elif row.get("update_time"):
            as_of = normalize_quote_as_of(
                row.get("update_time"),
                naive_tz=BEIJING_TZ,
                date_hint=row.get("date"),
            )
        else:
            as_of = normalize_quote_as_of(row.get("date"))
        quotes[symbol.strip().lower()] = {
            "symbol": symbol,
            "last": price,
            "prev_close": prev,
            "change": change,
            "change_percent": pct,
            "high": row.get("high"),
            "low": row.get("low"),
            "name": row.get("name"),
            "date": row.get("date"),
            "update_time": row.get("update_time"),
            "time": as_of,
            "as_of": as_of,
            "quote_source": "open_financedb:rt_precious",
        }
    return raw_rows, quotes


def load_us_k_quotes(symbols: list[str]) -> dict[str, dict]:
    """美股现价读 ``rt_us_k``。没有快照的代码不出现在结果里。不回 fin-data 实时报价。"""
    client = OpenFinanceDbClient()
    pairs = [
        (symbol, _us_daily_code(symbol))
        for symbol in symbols
        if not is_us_index_symbol(symbol) and _us_daily_code(symbol)
    ]
    if not pairs:
        return {}
    codes = list(dict.fromkeys(code for _, code in pairs))
    by_code: dict[str, dict] = {}
    missing: set[str] = set()
    for offset in range(0, len(codes), 20):
        body = _realtime_or_empty(client, "rt_us_k", codes[offset : offset + 20])
        missing.update(body["missing"])
        for row in body["rows"]:
            if not isinstance(row, dict):
                continue
            ts_code = str(row.get("ts_code") or "").upper()
            if ts_code:
                by_code[ts_code] = row
    out: dict[str, dict] = {}
    for symbol, code in pairs:
        row = by_code.get(code.upper())
        if code.upper() in missing or not isinstance(row, dict) or not _given(row.get("close")):
            continue
        out[symbol.strip().lower()] = _quote_from_realtime(symbol, row, "rt_us_k")
    return out


def load_us_quotes(symbols: list[str]) -> dict[str, dict]:
    """有 ``rt_us_k`` 快照用快照。没有快照时现价留 ``us_daily``，不回 fin-data。"""
    live = load_us_k_quotes(symbols)
    rest = [
        symbol
        for symbol in symbols
        if symbol.strip().lower() not in live and not is_us_index_symbol(symbol)
    ]
    if rest:
        live.update(load_us_daily_quotes(rest))
    return live


def load_global_index_quotes(symbols: list[str]) -> dict[str, dict]:
    """港美指数盘中读 ``rt_global_idx``。

    港股指数大约晚 15 分钟，只认 ``collected_at`` 在 20 分钟内的快照，不只看 ``stale``。
    没有有效快照时退 ``index_global`` 日线。NDX 没有日线就缺着，不换成 IXIC。
    恒指不再用 02800.HK。
    """
    pairs = [
        (symbol, code)
        for symbol in symbols
        if (code := global_index_code(symbol))
    ]
    if not pairs:
        return {}
    client = OpenFinanceDbClient()
    codes = list(dict.fromkeys(code for _, code in pairs))
    by_code: dict[str, dict] = {}
    missing: set[str] = set()
    for offset in range(0, len(codes), 20):
        body = _realtime_or_empty(client, "rt_global_idx", codes[offset : offset + 20])
        missing.update(body["missing"])
        for row in body["rows"]:
            if not isinstance(row, dict):
                continue
            ts_code = str(row.get("ts_code") or "").upper()
            if ts_code:
                by_code[ts_code] = row
    out: dict[str, dict] = {}
    for symbol, code in pairs:
        row = by_code.get(code)
        fresh = (
            isinstance(row, dict)
            and code not in missing
            and _given(row.get("close"))
        )
        if fresh and code in _HK_GLOBAL_INDEXES and not _collected_within(
            row, _HK_INDEX_FRESH_SECONDS
        ):
            fresh = False
        if fresh and isinstance(row, dict):
            out[symbol.strip().lower()] = _quote_from_realtime(
                symbol, row, "rt_global_idx"
            )
            continue
        daily = load_index_global_quote(symbol)
        if daily:
            out[symbol.strip().lower()] = daily
    return out


def load_us_daily_quotes(symbols: list[str]) -> dict[str, dict]:
    """``rt_us_k`` 没有快照时，现价留 ``us_daily`` 最新一行。指数不读这张表。"""
    client = OpenFinanceDbClient()
    out: dict[str, dict] = {}
    for symbol in symbols:
        if is_us_index_symbol(symbol):
            continue
        row = _latest_daily(client, "us_daily", _us_daily_code(symbol))
        if row is None:
            continue
        out[symbol.strip().lower()] = _quote_from_daily(
            symbol, row, "pct_change", "open_financedb:us_daily"
        )
    return out


def upsert_quote_row(conn, row: dict) -> None:
    if quote_cache_has_as_of(conn):
        conn.execute(
            """
            INSERT INTO quote_cache (
                symbol, item_id, name, price, change, change_pct, market_cap,
                day_high, day_low, high_52w, low_52w, as_of, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol) DO UPDATE SET
                name = COALESCE(excluded.name, quote_cache.name),
                price = excluded.price,
                change = excluded.change,
                change_pct = excluded.change_pct,
                market_cap = COALESCE(excluded.market_cap, quote_cache.market_cap),
                day_high = excluded.day_high,
                day_low = excluded.day_low,
                high_52w = COALESCE(excluded.high_52w, quote_cache.high_52w),
                low_52w = COALESCE(excluded.low_52w, quote_cache.low_52w),
                as_of = COALESCE(excluded.as_of, quote_cache.as_of),
                updated_at = excluded.updated_at
            """,
            (
                row["symbol"],
                row.get("item_id"),
                row.get("name"),
                _as_stored(row.get("price")),
                _as_stored(row.get("change")),
                _as_stored(row.get("change_pct")),
                _num(row.get("market_cap")),
                _as_stored(row.get("day_high")),
                _as_stored(row.get("day_low")),
                _as_stored(row.get("high_52w")),
                _as_stored(row.get("low_52w")),
                normalize_quote_as_of(row.get("as_of")) if row.get("as_of") else None,
                row.get("updated_at") or now_iso(),
            ),
        )
        return
    conn.execute(
        """
        INSERT INTO quote_cache (
            symbol, item_id, name, price, change, change_pct, market_cap,
            day_high, day_low, high_52w, low_52w, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(symbol) DO UPDATE SET
            name = COALESCE(excluded.name, quote_cache.name),
            price = excluded.price,
            change = excluded.change,
            change_pct = excluded.change_pct,
            market_cap = COALESCE(excluded.market_cap, quote_cache.market_cap),
            day_high = excluded.day_high,
            day_low = excluded.day_low,
            high_52w = COALESCE(excluded.high_52w, quote_cache.high_52w),
            low_52w = COALESCE(excluded.low_52w, quote_cache.low_52w),
            updated_at = excluded.updated_at
        """,
        (
            row["symbol"],
            row.get("item_id"),
            row.get("name"),
            _as_stored(row.get("price")),
            _as_stored(row.get("change")),
            _as_stored(row.get("change_pct")),
            _num(row.get("market_cap")),
            _as_stored(row.get("day_high")),
            _as_stored(row.get("day_low")),
            _as_stored(row.get("high_52w")),
            _as_stored(row.get("low_52w")),
            row.get("updated_at") or now_iso(),
        ),
    )


def clear_realtime_quote_memory() -> None:
    """清空进程内最近一次成功行情，测试隔离用。"""
    _LAST_GOOD_QUOTES.clear()
    _QUOTE_DEGRADED.set(False)


def quote_fetch_degraded() -> bool:
    """本次 fetch_realtime_map 是否退回了上次成功缓存。"""
    return bool(_QUOTE_DEGRADED.get())


def quote_fetch_partial() -> bool:
    """本次 A 股实时是否有分批失败或 missing_codes。不能当成整批成功。"""
    return bool(_QUOTE_PARTIAL.get())


def _fetch_open_realtime(symbols: list[str]) -> dict:
    return fetch_realtime_quotes(symbols)


def _fetch_open_daily(symbol: str, start: str, end: str, limit: int = 250) -> list:
    return fetch_daily_rows(symbol, start=start, end=end, limit=limit)


def _is_transient_quote_error(exc: BaseException) -> bool:
    if isinstance(exc, OpenFinanceDbError):
        if exc.error_code == "missing_api_key":
            return False
        return (
            exc.status in (429, 503)
            or bool(exc.retry_after)
            or str(exc).split(" ", 1)[0] in {"timeout", "unreachable"}
        )
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return True
    detail = getattr(exc, "detail", None)
    if isinstance(detail, dict):
        if detail.get("retryable") is False:
            return False
        code = str(detail.get("error_code") or "")
        if detail.get("retryable") is True or code in _TRANSIENT_QUOTE_CODES:
            return True
    status = getattr(exc, "status_code", None)
    if status in (502, 503, 504):
        return True
    try:
        import httpx
    except Exception:  # noqa: BLE001
        return False
    if isinstance(exc, httpx.TimeoutException):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        response = getattr(exc, "response", None)
        return getattr(response, "status_code", None) in (502, 503, 504)
    return isinstance(exc, httpx.HTTPError)


def _remember_quotes(qmap: dict[str, dict]) -> None:
    for key, row in qmap.items():
        if key and isinstance(row, dict):
            _LAST_GOOD_QUOTES[key] = dict(row)


def _cached_quotes(symbols: Iterable[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for symbol in symbols:
        key = str(symbol or "").strip().lower()
        row = _LAST_GOOD_QUOTES.get(key)
        if key and isinstance(row, dict):
            out[key] = dict(row)
    return out


def _cached_quote_symbols(items: list[dict]) -> list[str]:
    """quote_cache 里仍有价格的自选代码。失败时用来避免整批刷新硬失败。"""
    symbols: list[str] = []
    seen: set[str] = set()
    for item in items:
        symbol = str(item.get("symbol") or "").strip()
        if symbol and symbol not in seen:
            seen.add(symbol)
            symbols.append(symbol)
    if not symbols:
        return []
    placeholders = ",".join("?" for _ in symbols)
    try:
        with get_conn() as conn:
            rows = conn.execute(
                f"SELECT symbol FROM quote_cache WHERE symbol IN ({placeholders}) "
                "AND price IS NOT NULL",
                tuple(symbols),
            ).fetchall()
    except Exception:  # noqa: BLE001
        logger.warning("quote_cache degrade lookup failed", exc_info=True)
        return []
    found: list[str] = []
    for row in rows:
        if hasattr(row, "keys"):
            found.append(str(row["symbol"]))
        else:
            found.append(str(row[0]))
    return found


def _enrich_quote_changes(row: dict) -> dict:
    """补齐实时/缓存行情中的涨跌额与涨跌幅（保持 Decimal 精度，不改写原始 dict）。"""
    out = dict(row)
    close = _first_given(out, "last", "close", "price")
    prev = _first_given(out, "prev_close", "pre_close", "last_close")
    if not _given(out.get("change_percent")):
        pct = _first_given(out, "change_pct", "pct_chg", "pct_change")
        if not _given(pct):
            pct = _change_text(close, prev)
        if _given(pct):
            out["change_percent"] = pct
    if not _given(out.get("change")):
        delta = _change_amount_text(close, prev)
        if _given(delta):
            out["change"] = delta
    if not _given(out.get("quote_source")) and _given(out.get("source")):
        out["quote_source"] = out["source"]
    return out


def _load_a_share_daily_fallback(
    symbols: list[str],
    *,
    client: OpenFinanceDbClient | None = None,
) -> dict[str, dict]:
    """A 股实时快照缺失或陈旧时，按 open_financedb:daily 补齐最新收盘价与涨跌幅。"""
    if not symbols:
        return {}
    api = client or OpenFinanceDbClient()
    mapped: dict[str, dict] = {}
    for symbol in symbols:
        open_code = a_share_equity_open_code(symbol)
        if not open_code:
            continue
        try:
            daily = _latest_daily(api, "daily", open_code)
        except OpenFinanceDbError as exc:
            logger.info("a_share daily fallback skip %s: %s", open_code, exc)
            continue
        if daily and _given(daily.get("close")):
            mapped[symbol.strip().lower()] = _quote_from_daily(
                symbol, daily, "pct_chg", "open_financedb:daily"
            )
    return mapped


async def fetch_realtime_map(symbols: Iterable[str]) -> dict[str, dict]:
    parts = [s.strip() for s in symbols if s and s.strip()]
    if not parts:
        return {}
    _QUOTE_DEGRADED.set(False)
    _QUOTE_PARTIAL.set(False)
    a_share = [
        symbol
        for symbol in parts
        if a_share_equity_open_code(symbol) and bse_old_ts_code(symbol) is None
    ]
    other = [symbol for symbol in parts if symbol not in a_share]
    last_exc: BaseException | None = None
    for attempt in range(1, _REALTIME_ATTEMPTS + 1):
        try:
            qmap: dict[str, dict] = {}
            partial = False
            if a_share:
                opened = await asyncio.to_thread(_fetch_open_realtime, a_share)
                partial = bool(opened.get("partial") or opened.get("failed_batches"))
                raw_items = opened.get("items_by_symbol") or {}
                missing_codes = {
                    str(code).strip().upper()
                    for code in (opened.get("missing_codes") or [])
                    if code
                }
                need_daily: list[str] = []
                enriched: dict[str, dict] = {}
                for symbol in a_share:
                    key = symbol.strip().lower()
                    row = raw_items.get(key)
                    if isinstance(row, dict):
                        has_price = _given(_first_given(row, "last", "close", "price"))
                        if row.get("stale") or not has_price:
                            need_daily.append(symbol)
                        if has_price:
                            enriched[key] = _enrich_quote_changes(row)
                    else:
                        open_code = (a_share_equity_open_code(symbol) or "").upper()
                        if open_code in missing_codes or not partial:
                            need_daily.append(symbol)
                for key, row in raw_items.items():
                    if (
                        key not in enriched
                        and isinstance(row, dict)
                        and _given(_first_given(row, "last", "close", "price"))
                    ):
                        enriched[key] = _enrich_quote_changes(row)
                if need_daily:
                    fallback = await asyncio.to_thread(
                        _load_a_share_daily_fallback, need_daily
                    )
                    enriched.update(fallback)
                qmap.update(enriched)
            if other:
                realtime, us, precious, indexes, _pending = classify_watchlist_symbols(other)
                if realtime:
                    _rows, mapped = await asyncio.to_thread(
                        load_watchlist_open_quotes, realtime
                    )
                    qmap.update(mapped)
                if us:
                    qmap.update(await asyncio.to_thread(load_us_quotes, us))
                if precious:
                    _rows, mapped = await asyncio.to_thread(load_precious_quotes, precious)
                    qmap.update(mapped)
                if indexes:
                    qmap.update(await asyncio.to_thread(load_global_index_quotes, indexes))
                # 对不上开放实时表的代码留空，不再打 fin-data /api/v1/realtime/quotes。
            _QUOTE_PARTIAL.set(partial)
            _remember_quotes(qmap)
            _QUOTE_DEGRADED.set(False)
            return qmap
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if not _is_transient_quote_error(exc) or attempt >= _REALTIME_ATTEMPTS:
                break
            logger.warning(
                "realtime quotes attempt %s/%s failed: %s",
                attempt,
                _REALTIME_ATTEMPTS,
                exc,
            )
            await asyncio.sleep(_REALTIME_RETRY_BACKOFF_SECONDS)
    cached = (
        _cached_quotes(parts)
        if last_exc is not None and _is_transient_quote_error(last_exc)
        else {}
    )
    if cached:
        _QUOTE_DEGRADED.set(True)
        logger.warning(
            "realtime quotes degraded to last good cache symbols=%s err=%s",
            ",".join(sorted(cached)),
            last_exc,
        )
        return cached
    _QUOTE_DEGRADED.set(False)
    logger.warning(
        "realtime quotes hard-fail on attempt %s/%s: %s",
        attempt,
        _REALTIME_ATTEMPTS,
        last_exc,
    )
    if last_exc is None:
        return {}
    raise last_exc


def _etf_ts_codes(symbol: str) -> list[str]:
    """Listed ETF → primary and alternate Tushare identifiers."""
    resolver = get_asset_identity_resolver()
    primary = resolver.resolve(
        symbol, asset_kind="etf", listing_type="on_exchange"
    )
    if not primary.resolved:
        return []
    codes = [primary.output("ts_code")]
    alternate_exchange = "XSHE" if primary.exchange == "XSHG" else "XSHG"
    alternate_record = {
        "code": primary.normalized_code,
        "market": "CN",
        "exchange": alternate_exchange,
        "asset_kind": "etf",
        "listing_type": "on_exchange",
    }
    alternate = resolver.resolve(
        primary.normalized_code,
        exchange=alternate_exchange,
        asset_kind="etf",
        listing_type="on_exchange",
        records=[alternate_record],
    )
    if alternate.resolved:
        codes.append(alternate.output("ts_code"))
    return [code for code in dict.fromkeys(codes) if code]


def _extrema_hl(rows: list):
    highs = []
    lows = []
    for row in rows[-250:]:
        if not isinstance(row, dict):
            continue
        high = row.get("high")
        if high is None:
            high = row.get("h")
        low = row.get("low")
        if low is None:
            low = row.get("l")
        if _decimal(high) is not None:
            highs.append(high)
        if _decimal(low) is not None:
            lows.append(low)
    if not highs or not lows:
        return None, None
    return max(highs, key=_decimal), min(lows, key=_decimal)


async def _fetch_52w_etf_daily(symbol: str, start: date, end: date):
    """场内 ETF 52 周读 ``fund_daily`` 的 high / low。"""
    codes = _etf_ts_codes(symbol)
    window_start = start.strftime("%Y%m%d")
    window_end = end.strftime("%Y%m%d")
    for i, ts_code in enumerate(codes):
        if i:
            await asyncio.sleep(1.5)
        try:
            rows = await asyncio.to_thread(
                _daily_window, "fund_daily", ts_code, window_start, window_end
            )
        except OpenFinanceDbError as exc:
            logger.info("52w fund_daily skip %s: %s", ts_code, exc)
            continue
        hi, lo = _extrema_hl(rows)
        if hi is not None:
            return hi, lo
    return None, None


async def fetch_52w(symbol: str, kind: str = "stock", *, rate_limit: bool = False):
    """52 周高低。A 股读 ``daily``，港股读 ``hk_daily``，场内 ETF 读 ``fund_daily``，美股读 ``us_daily``。

    kind: stock（A股，默认）/ hk（港股）/ us（美股日线）/ fund（场内 ETF）。
    1 小时 TTL 缓存复用（52w 是日线级数据，盘中不变），避免 3s 实时刷新反复打上游。
    rate_limit=True 时仅在缓存 miss（真正拉上游）前限速，命中缓存不 sleep（3s 轮询下不拖慢刷新）。
    """
    market_hint = {"hk": "HK", "us": "US"}.get(kind)
    asset_kind = "fund" if kind == "fund" else "equity"
    identity = resolve_asset_identity(
        symbol, market=market_hint, asset_kind=asset_kind
    )
    normalized_symbol = identity.normalized_code or (symbol or "").strip()
    resolved_kind = kind
    if kind == "stock" and identity.market in {"HK", "US"}:
        resolved_kind = identity.market.lower()
    cache_key = f"{resolved_kind}:{normalized_symbol}"
    now = time.monotonic()
    async with _52W_LOCK:
        hit = _52W_CACHE.get(cache_key)
        if hit and now - hit[0] < _52W_TTL_SECONDS:
            _52W_CACHE.move_to_end(cache_key)
            return hit[1], hit[2]
    if rate_limit:
        await asyncio.sleep(_KLINE_GAP)
    hi, lo = await _fetch_52w_uncached(normalized_symbol, resolved_kind)
    if hi is None or lo is None:
        logger.warning(
            "52w result empty; skip cache symbol=%s kind=%s high=%r low=%r",
            normalized_symbol,
            resolved_kind,
            hi,
            lo,
        )
        return hi, lo
    async with _52W_LOCK:
        _52W_CACHE[cache_key] = (time.monotonic(), hi, lo)
        _52W_CACHE.move_to_end(cache_key)
        while len(_52W_CACHE) > _52W_CACHE_MAX:
            _52W_CACHE.popitem(last=False)
    return hi, lo


async def _fetch_52w_open_daily(dataset_id: str, code: str, start: date, end: date):
    return await asyncio.to_thread(
        _daily_window,
        dataset_id,
        code,
        start.strftime("%Y%m%d"),
        end.strftime("%Y%m%d"),
    )


async def _fetch_52w_uncached(symbol: str, kind: str):
    end = market_today(kind, symbol=symbol)
    start = end - timedelta(days=400)
    if kind == "us":
        if is_us_index_symbol(symbol):
            return None, None
        try:
            rows = await _fetch_52w_open_daily("us_daily", _us_daily_code(symbol), start, end)
        except OpenFinanceDbError as exc:
            logger.info("52w us_daily skip %s: %s", symbol, exc)
            return None, None
        return _extrema_hl(rows)
    if kind == "hk":
        code = _hk_ts_code(symbol)
        if not code:
            return None, None
        try:
            rows = await _fetch_52w_open_daily("hk_daily", code, start, end)
        except OpenFinanceDbError as exc:
            logger.info("52w hk_daily skip %s: %s", symbol, exc)
            return None, None
        return _extrema_hl(rows)
    if kind == "fund":
        return await _fetch_52w_etf_daily(symbol, start, end)
    if kind == "stock" and a_share_equity_open_code(symbol):
        try:
            rows = await asyncio.to_thread(
                _fetch_open_daily,
                symbol,
                start.strftime("%Y%m%d"),
                end.strftime("%Y%m%d"),
                250,
            )
        except Exception as exc:  # noqa: BLE001 - 上游失败不阻断实时价
            logger.info("52w open daily skip %s: %s", symbol, exc)
            return None, None
        return _extrema_hl(rows)
    identity = resolve_asset_identity(symbol, market="CN", asset_kind="equity")
    ts_code = identity.output("ts_code") if identity.resolved else ""
    if not ts_code:
        return None, None
    try:
        rows = await _fetch_52w_open_daily("daily", ts_code, start, end)
    except OpenFinanceDbError as exc:
        logger.info("52w daily skip %s: %s", symbol, exc)
        return None, None
    return _extrema_hl(rows)


def _row_from_quote(item: dict, quote: dict | None, high_52w, low_52w) -> dict:
    q = quote or {}
    price = _first_given(q, "last", "price", "close")
    prev = _first_given(q, "prev_close", "pre_close", "last_close")
    change = q.get("change")
    if not _given(change):
        change = _change_amount_text(price, prev)
    change_pct = _first_given(
        q, "change_percent", "change_pct", "pct_chg", "pct_change"
    )
    if not _given(change_pct):
        change_pct = _change_text(price, prev)
    raw_as_of = _first_given(
        q, "as_of", "time", "source_time", "trade_time", "collected_at", "trade_date"
    )
    return {
        "symbol": item["symbol"],
        "item_id": item.get("id"),
        "name": item.get("name") or q.get("name"),
        "price": _as_stored(price),
        "change": _as_stored(change),
        "change_pct": _as_stored(change_pct),
        "market_cap": _num(q.get("market_cap")),
        "day_high": _as_stored(_first_given(q, "high", "day_high")),
        "day_low": _as_stored(_first_given(q, "low", "day_low")),
        "high_52w": high_52w,
        "low_52w": low_52w,
        "as_of": normalize_quote_as_of(raw_as_of) if raw_as_of else None,
        "updated_at": now_iso(),
    }


async def refresh_quotes_for_items(
    items: list[dict],
    *,
    with_52w: bool = True,
    rate_limit_52w: bool = False,
    dedupe: bool = True,
) -> dict:
    """批量刷新 items 的 quote_cache。返回统计。

    去重：3s 轮询下刷新任务耗时（~5s）> 轮询间隔，并发 stale 请求会重复 create_task；
    _REFRESH_RUNNING 保证同一时刻只有一个刷新任务在跑，多余触发直接跳过（下一轮轮询再触发）。
    请求内同步刷新传 dedupe=False：调用方自己等待结果，跳过会直接返回空行情。
    """
    global _REFRESH_RUNNING
    if not items:
        return {"refreshed": 0, "failed": 0, "w52": 0}
    if not dedupe:
        return await _refresh_quotes_inner(items, with_52w=with_52w, rate_limit_52w=rate_limit_52w)
    if _REFRESH_RUNNING:
        return {"refreshed": 0, "failed": 0, "w52": 0, "skipped": True}
    _REFRESH_RUNNING = True
    try:
        return await _refresh_quotes_inner(items, with_52w=with_52w, rate_limit_52w=rate_limit_52w)
    finally:
        _REFRESH_RUNNING = False


async def _refresh_quotes_inner(
    items: list[dict],
    *,
    with_52w: bool,
    rate_limit_52w: bool,
) -> dict:
    qmap_keys = []
    key_of: dict[int, str] = {}
    for it in items:
        key = to_quote_symbol(
            it["symbol"], it.get("type") or "stock", it.get("market"), it.get("exchange")
        )
        qmap_keys.append(key)
        key_of[it["id"]] = key
    try:
        qmap = await fetch_realtime_map(qmap_keys)
    except Exception as exc:  # noqa: BLE001
        cached_symbols = _cached_quote_symbols(items)
        if cached_symbols:
            logger.warning(
                "realtime quotes refresh degraded to quote_cache count=%s err=%s",
                len(cached_symbols),
                exc,
            )
            return {
                "refreshed": 0,
                "failed": 0,
                "degraded": len(cached_symbols),
                "w52": 0,
            }
        logger.warning("realtime quotes refresh failed: %s", exc)
        return {"refreshed": 0, "failed": len(items), "w52": 0}
    if quote_fetch_degraded():
        logger.warning(
            "realtime quotes refresh degraded; skip quote_cache upsert count=%s",
            len(qmap),
        )
        return {"refreshed": 0, "failed": 0, "degraded": len(qmap), "w52": 0}

    # 先完成所有外部 I/O 并把待写数据放进内存。get_conn() 在 MySQL 下使用
    # autocommit=False；任何 await 若位于其上下文内，都会让已取得的行锁跨越
    # 上游网络等待。52 周请求保持串行，以延续现有的限速与失败处理语义。
    w52_ok = 0
    quote_rows = []
    for it in items:
        high_52w = low_52w = None
        kind = quote_kind(it.get("type") or "stock", it.get("market"))
        if with_52w and is_52w_eligible(
            it.get("type") or "stock", it.get("market"), it.get("symbol")
        ):
            # 限速已由 fetch_52w 内部处理（仅缓存 miss 拉上游时 sleep），命中缓存不拖慢刷新
            high_52w, low_52w = await fetch_52w(
                it["symbol"], kind, rate_limit=rate_limit_52w
            )
            if high_52w is not None:
                w52_ok += 1
        key = (key_of[it["id"]] or "").strip().lower()
        quote = qmap.get(key)
        quote_rows.append(_row_from_quote(it, quote, high_52w, low_52w))

    # 短事务只包含 quote_cache 的幂等 upsert，不执行或等待任何外部请求。
    partial = quote_fetch_partial()
    if partial:
        quote_rows = [row for row in quote_rows if row.get("price") is not None]
    with get_conn() as conn:
        for row in quote_rows:
            upsert_quote_row(conn, row)
    if partial:
        return {
            "refreshed": len(quote_rows),
            "failed": len(items) - len(quote_rows),
            "partial": True,
            "w52": w52_ok,
        }
    return {"refreshed": len(items), "failed": 0, "w52": w52_ok}


async def refresh_all_quotes() -> dict:
    """全用户自选刷新（脚本入口）。实时价一次批量，52w 限速 3/s。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, symbol, name, type, market, exchange FROM watchlist_item"
        ).fetchall()
        items = [dict(r) for r in rows]
    stats = await refresh_quotes_for_items(items, with_52w=True, rate_limit_52w=True)
    stats["items"] = len(items)
    return stats
