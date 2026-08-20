# -*- coding: utf-8 -*-
"""ASPD → 标准 schema 持久化的共用辅助（P0：一致预期 / 研报）。

只提供 universe 加载、instrument_id 关联、分批、有上限的指数退避。
上游 HTTP 仍走 clients/aspd_*_client，不在这里重写。
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional, Sequence, TypeVar

from core.symbol_utils import SymbolError, infer_cn_market, parse_symbol

logger = logging.getLogger("crawl.aspd_persist")

BEIJING_TZ = timezone(timedelta(hours=8))
A_MARKETS = ("SH", "SZ", "BJ")
CONSENSUS_SOURCE = "ths"

T = TypeVar("T")


def beijing_today() -> str:
    """Asia/Shanghai 日期键 YYYY-MM-DD。"""
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def beijing_now_iso() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def trunc(val: Any, n: int) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    return s[:n]


def as_json(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, str):
        s = val.strip()
        return s or None
    return json.dumps(val, ensure_ascii=False)


def parse_publish_date(raw: Any) -> Optional[str]:
    """上游 publishDate → YYYY-MM-DD；无法解析则 None。"""
    if raw is None:
        return None
    if hasattr(raw, "strftime"):
        return raw.strftime("%Y-%m-%d")
    s = str(raw).strip()
    if not s:
        return None
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def chunks(items: Sequence[T], size: int) -> Iterable[Sequence[T]]:
    n = max(1, int(size))
    for i in range(0, len(items), n):
        yield items[i : i + n]


def build_instrument_index(rows: Sequence[dict]) -> dict[str, Any]:
    """按 code+market（主）、symbol、纯 code 建索引。"""
    by_cm: dict[tuple[str, str], int] = {}
    by_symbol: dict[str, int] = {}
    by_code: dict[str, list[tuple[str, int]]] = {}
    for raw in rows:
        try:
            iid = int(raw["id"])
        except (KeyError, TypeError, ValueError):
            continue
        code = str(raw.get("code") or "").strip()
        market = str(raw.get("market") or "").strip().upper()
        symbol = str(raw.get("symbol") or "").strip().upper()
        if code.isdigit() and len(code) <= 6:
            code = code.zfill(6)
        if code and market:
            by_cm[(code, market)] = iid
            by_code.setdefault(code, []).append((market, iid))
        if symbol:
            by_symbol[symbol] = iid
    return {"by_cm": by_cm, "by_code": by_code, "by_symbol": by_symbol}


def lookup_instrument_id(
    index: dict[str, Any],
    code: str,
    market: Optional[str] = None,
) -> Optional[int]:
    """关联 core.instruments：优先 (code, market)，再 symbol，再唯一 code。"""
    raw = str(code or "").strip()
    if not raw:
        return None
    try:
        parsed = parse_symbol(raw, market)
    except SymbolError:
        digits = "".join(ch for ch in raw if ch.isdigit())
        if not digits:
            return None
        mkt = (market or infer_cn_market(digits) or "").upper()
        parsed = {"code": digits.zfill(6), "market": mkt, "symbol": f"{digits.zfill(6)}.{mkt}" if mkt else ""}
    code6 = parsed["code"]
    mkt = parsed["market"]
    hit = index.get("by_cm", {}).get((code6, mkt))
    if hit is not None:
        return int(hit)
    sym = parsed.get("symbol")
    if sym:
        hit = index.get("by_symbol", {}).get(str(sym).upper())
        if hit is not None:
            return int(hit)
    alts = index.get("by_code", {}).get(code6) or []
    if len(alts) == 1:
        return int(alts[0][1])
    return None


def load_a_share_instruments(conn: Any, listed_only: bool = True) -> list[dict]:
    """从 core.instruments 拉 A 股（SH/SZ/BJ，非指数）。"""
    sql = (
        "SELECT id, code, market, symbol FROM `core`.`instruments` "
        "WHERE market IN ('SH','SZ','BJ') "
        "AND (is_index = 0 OR is_index IS NULL)"
    )
    if listed_only:
        sql += " AND (list_status IS NULL OR list_status = 'L')"
    sql += " ORDER BY market, code"
    rows = conn.execute(sql).fetchall()
    out: list[dict] = []
    for r in rows:
        item = dict(r)
        out.append({
            "id": int(item["id"]),
            "code": str(item["code"]),
            "market": str(item["market"]).upper(),
            "symbol": str(item.get("symbol") or ""),
        })
    return out


def table_exists(conn: Any, schema: str, table: str) -> bool:
    row = conn.execute(
        "SELECT TABLE_NAME FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s LIMIT 1",
        (schema, table),
    ).fetchone()
    return bool(row)


def call_with_backoff(
    fn: Callable[..., T],
    *args: Any,
    max_retries: int = 3,
    base_delay: float = 2.0,
    max_delay: float = 32.0,
    sleeper: Callable[[float], None] = time.sleep,
    is_retryable: Optional[Callable[[BaseException], bool]] = None,
    **kwargs: Any,
) -> T:
    """指数退避重试，次数封顶，禁止无限循环。

    默认：5xx / 无 status / 429 / 连接类错误可重试；其它立刻抛出。
    """
    last: Optional[BaseException] = None
    attempts = max(0, int(max_retries)) + 1
    for i in range(attempts):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            last = exc
            retry = _default_retryable(exc) if is_retryable is None else is_retryable(exc)
            if (not retry) or i >= attempts - 1:
                raise
            delay = min(max_delay, base_delay * (2 ** i))
            logger.warning(
                "aspd backoff attempt=%s/%s delay=%.1fs err=%s",
                i + 1, attempts, delay, exc,
            )
            sleeper(delay)
    assert last is not None
    raise last


def _default_retryable(exc: BaseException) -> bool:
    status = getattr(exc, "status_code", None)
    if status is None:
        return True
    try:
        code = int(status)
    except (TypeError, ValueError):
        return True
    return code >= 500 or code == 429


def resolve_codes_as_instruments(codes: Sequence[str], index: Optional[dict[str, Any]] = None) -> list[dict]:
    """把 CLI --codes 解析成 universe 行；查不到 id 时仍保留 code（研报可 NULL）。"""
    idx = index or {"by_cm": {}, "by_code": {}, "by_symbol": {}}
    out: list[dict] = []
    seen: set[str] = set()
    for raw in codes:
        token = str(raw).strip()
        if not token:
            continue
        try:
            parsed = parse_symbol(token)
        except SymbolError:
            digits = "".join(ch for ch in token if ch.isdigit())
            if len(digits) < 6:
                logger.warning("skip unparseable code=%s", token)
                continue
            parsed = {
                "code": digits[:6],
                "market": infer_cn_market(digits[:6]) or "",
                "symbol": "",
            }
        key = parsed.get("symbol") or f"{parsed['code']}.{parsed['market']}"
        if key in seen:
            continue
        seen.add(key)
        iid = lookup_instrument_id(idx, parsed["code"], parsed["market"] or None)
        out.append({
            "id": iid,
            "code": parsed["code"],
            "market": parsed["market"],
            "symbol": parsed.get("symbol") or key,
        })
    return out


def save_json(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_json(path: str) -> dict:
    if not os.path.isfile(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def rotate_from_cursor(universe: Sequence[dict], cursor_symbol: Optional[str]) -> list[dict]:
    """从上次 checkpoint 的下一只继续，扫完一轮再从头。"""
    items = list(universe)
    if not cursor_symbol:
        return items
    for i, row in enumerate(items):
        if str(row.get("symbol") or "") == cursor_symbol:
            return items[i + 1 :] + items[: i + 1]
    return items
