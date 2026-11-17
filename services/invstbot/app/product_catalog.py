"""Read-only public product identities for search and text links.

No quotes, model calls or per-user data enter the shared index. Fund metadata is
refreshed off the request path; an unavailable sidecar never blocks chat text.
"""

from __future__ import annotations

import re
import threading
import time

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator

from .auth import get_current_user
from .db import get_conn
from .tasksdk.ifund_client import IfundClient

router = APIRouter(prefix="/api/instruments", tags=["instrument-links"])
_lock = threading.Lock()
_snapshot = None
_expires = 0.0
_refreshing = False
_TERMINAL = ""
_COMMON = set(
    "A I AI IT ALL ON AM BE ARE FOR NOW SO OR AN IN AS TO US HK CN ETF NAV CEO CFO EPS PE PB ROE ROIC API USD CNY HKD GDP FCF TTM YOY QOQ CAGR IPO PDF IM MACD RSI KDJ HTML JSON SQL HTTP HTTPS".split()
)
_SHORT_NAMES = {
    "茅台": "贵州茅台",
    "腾讯": "腾讯控股",
    "英伟达": "英伟达",
    "苹果": "苹果",
    "微软": "微软",
    "特斯拉": "特斯拉",
}


def product_key(item):
    return ":".join(
        str(item.get(k) or "").upper() for k in ("type", "market", "exchange", "symbol")
    )


def product_target(row):
    row = dict(row)
    symbol = str(row.get("code") or row.get("symbol") or "").strip().upper()
    kind = row.get("type") or row.get("asset_type")
    coarse = str(row.get("instrument_type") or "").lower()
    if row.get("governance_flag") == "quarantine" or coarse == "index":
        return None
    if kind not in {"stock", "hk", "us", "fund", "etf", "metal"} or not re.fullmatch(
        r"[A-Z0-9.:-]{1,32}", symbol
    ):
        return None
    market = str(row.get("market") or "").upper()
    exchange = str(row.get("exchange") or "").upper()
    if kind in {"stock", "fund", "etf"}:
        market = "CN" if market in {"A", "SH", "SZ", "BJ"} else market or "CN"
        suffix = str(row.get("ts_code") or "").rsplit(".", 1)[-1]
        if not exchange and suffix in {"SH", "SZ", "BJ", "OF"}:
            exchange = suffix
        exchange = {
            "XSHG": "SH",
            "XSHE": "SZ",
            "SSE": "SH",
            "SZSE": "SZ",
            "BSE": "BJ",
        }.get(exchange, exchange)
        if kind == "fund" and exchange in {"SH", "SZ", "BJ"}:
            kind = "etf"
    elif kind == "hk":
        symbol = symbol.removesuffix(".HK").zfill(5)
        market, exchange = "HK", "HKEX"
    elif kind == "us":
        symbol, market = symbol.removesuffix(".US"), "US"
    if coarse == "etf":
        kind = "etf"
    if kind == "metal" and symbol != "XAUUSD":
        return None
    return {
        "symbol": symbol,
        "name": str(row.get("name") or symbol),
        "type": kind,
        "market": market,
        "exchange": exchange,
    }


def local_products(conn):
    items = {}
    for row in conn.execute(
        "SELECT code,name,type,market,exchange,instrument_type,governance_flag FROM security_catalog LIMIT 100000"
    ).fetchall():
        target = product_target(row)
        if target:
            items[product_key(target)] = target
    preferred = {
        (p["type"], p["market"], p["symbol"]): k
        for k, p in items.items()
        if p["exchange"]
    }
    for row in conn.execute(
        "SELECT symbol,ts_code,name,name_en,market,asset_type,instrument_type,governance_flag FROM security_master LIMIT 100000"
    ).fetchall():
        target = product_target(row)
        if target:
            key = product_key(target)
            listing = (target["type"], target["market"], target["symbol"])
            if not target["exchange"]:
                key = preferred.get(listing, key)
            if key not in items:
                items[key] = target
            if target["exchange"]:
                preferred[listing] = key
            if row["name_en"]:
                items[key] = {**items[key], "name_en": row["name_en"]}
    gold = {
        "symbol": "XAUUSD",
        "name": "伦敦金",
        "type": "metal",
        "market": "GLOBAL",
        "exchange": "SPOT",
    }
    items[product_key(gold)] = gold
    return list(items.values())


def fund_products(payload):
    if isinstance(payload, dict):
        payload = payload.get("items") or payload.get("data") or []
        if isinstance(payload, dict):
            payload = payload.get("items") or []
    result = []
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(
            row.get("code") or row.get("fund_code") or row.get("ts_code") or ""
        ).removesuffix(".OF")
        if re.fullmatch(r"\d{6}", code):
            result.append(
                {
                    "symbol": code,
                    "name": str(row.get("name") or row.get("fund_name") or code),
                    "type": "fund",
                    "market": "CN",
                    "exchange": "OF",
                }
            )
    return result


def _load_funds():
    client = IfundClient(timeout=3)
    items = []
    seen = set()
    deadline = time.monotonic() + 12
    for offset in range(0, 100000, 1000):
        page = fund_products(client.list_funds(skip=offset, limit=1000))
        fresh = [p for p in page if p["symbol"] not in seen]
        if page and not fresh:
            raise ValueError("fund catalogue pagination did not advance")
        items.extend(fresh)
        seen.update(p["symbol"] for p in fresh)
        if len(page) < 1000 or time.monotonic() > deadline:
            break
    return items


class ProductIndex:
    def __init__(self, products):
        self.products = list({product_key(p): p for p in products}.values())
        self.trie = {}
        for target in self.products:
            code = target["symbol"]
            aliases = {code, "$" + code}
            exchange = target["exchange"]
            if exchange:
                aliases.add(f"{code}.{exchange}")
                aliases.add(f"{exchange}:{code}")
                if exchange in {"SH", "SZ", "BJ"}:
                    aliases.add(exchange.lower() + code)
            if target["market"] == "HK":
                aliases.update({code + ".HK", "HK:" + code, "hk" + code})
            if target["market"] == "US":
                aliases.add(code + ".US")
            for name in (target["name"], target.get("name_en", "")):
                if len(name) >= 2 and name.upper() not in _COMMON:
                    aliases.add(name)
            for short, full in _SHORT_NAMES.items():
                if target["name"] == full:
                    aliases.add(short)
            if code == "XAUUSD":
                aliases.update({"XAU/USD", "现货黄金", "国际现货黄金", "London Gold"})
            for alias in aliases:
                node = self.trie
                for ch in alias.lower():
                    node = node.setdefault(ch, {})
                node.setdefault(_TERMINAL, {})[product_key(target)] = target

    def matches(self, text):
        found = {}
        lower = text.lower()
        cursor = 0
        while cursor < len(text) and len(found) < 250:
            node, end, best = self.trie, cursor, None
            while end < len(text) and lower[end] in node:
                node = node[lower[end]]
                end += 1
                if _TERMINAL not in node:
                    continue
                label = text[cursor:end]
                before = text[cursor - 1] if cursor else ""
                after = text[end : end + 1]
                if (
                    label[0].isascii()
                    and before
                    and (before.isascii() and (before.isalnum() or before in "_.@/"))
                ) or (
                    label[-1].isascii()
                    and after
                    and (after.isascii() and (after.isalnum() or after in "_.@/"))
                ):
                    continue
                if label.upper() in _COMMON:
                    continue
                targets = list(node[_TERMINAL].values())
                if (
                    all(
                        p["market"] == "US" and label.upper() == p["symbol"]
                        for p in targets
                    )
                    and label != label.upper()
                ):
                    continue
                # Amounts, percentages, dates and email/URL substrings aren't codes.
                if label.isdigit() and (
                    after in "%％元股份" and after or before in "¥￥$" and before
                ):
                    continue
                best = (end, label, targets)
            if best:
                end, label, targets = best
                found[label] = {
                    "text": label,
                    "targets": [
                        {k: v for k, v in p.items() if k != "name_en"}
                        for p in targets[:8]
                    ],
                }
                cursor = end
            else:
                cursor += 1
        return list(found.values())


def catalogue():
    global _snapshot, _refreshing, _expires
    with _lock:
        if _snapshot is None:
            with get_conn() as conn:
                _snapshot = ProductIndex(local_products(conn))
        if not _refreshing and time.monotonic() >= _expires:
            _refreshing = True
            threading.Thread(
                target=_refresh_catalogue, daemon=True, name="product-link-catalogue"
            ).start()
        return _snapshot, _refreshing


def _refresh_catalogue():
    global _snapshot, _refreshing, _expires
    success = False
    try:
        with get_conn() as conn:
            products = local_products(conn)
        try:
            funds = _load_funds()
            success = True
        except Exception:
            with _lock:
                funds = (
                    [
                        p
                        for p in _snapshot.products
                        if p["type"] == "fund" and p["exchange"] == "OF"
                    ]
                    if _snapshot
                    else []
                )
        products.extend(funds)
        new = ProductIndex(products)
        with _lock:
            _snapshot = new
    except Exception:
        pass  # Retain the last public index; never publish infrastructure errors.
    finally:
        with _lock:
            _refreshing = False
            _expires = time.monotonic() + (600 if success else 30)


class MentionRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def bound_text(self):
        if sum(map(len, self.texts)) > 100000:
            raise ValueError("text batch too long")
        return self


@router.post("/mentions")
def mentions(body: MentionRequest, user: dict = Depends(get_current_user)):
    index, pending = catalogue()
    return {
        "results": [{"matches": index.matches(text)} for text in body.texts],
        "pending": pending,
    }


def search_products(conn, uid, *, query, offset, limit):
    # Only these private rows are merged; other accounts never enter this result
    # or the shared text index.
    own = [
        dict(r)
        for r in conn.execute(
            "SELECT id,symbol,name,type,market,exchange,group_id,created_at FROM watchlist_item WHERE user_id=?",
            (uid,),
        ).fetchall()
    ]
    candidates = {}
    for row in own:
        target = product_target(row)
        if target:
            candidates[product_key(target)] = {**row, **target}
    index, pending = catalogue()
    own_listings = {
        (p["type"], p["market"], p["symbol"]): k for k, p in candidates.items()
    }
    for row in index.products if query else []:
        listing = (row["type"], row["market"], row["symbol"])
        own_key = own_listings.get(listing)
        if own_key:
            previous = candidates[own_key]
            if not previous.get("exchange") or not row["exchange"]:
                if row["exchange"]:
                    candidates.pop(own_key)
                    own_key = product_key(row)
                    candidates[own_key] = {
                        **row,
                        **previous,
                        "exchange": row["exchange"],
                    }
                    own_listings[listing] = own_key
                continue
        candidates.setdefault(
            product_key(row), {**row, "id": "product:" + product_key(row)}
        )
    words = query.lower().split()[:6]
    ranked = []
    for row in candidates.values():
        fields = [str(row.get(k) or "").lower() for k in ("name", "name_en", "symbol")]
        symbol = row["symbol"].lower()
        suffix = "HK" if row["market"] == "HK" else row["exchange"]
        qualified = f"{symbol}.{suffix}".lower()
        if words and not all(
            any(
                w in field
                for field in [*fields, qualified, row["exchange"].lower() + symbol]
            )
            for w in words
        ):
            continue
        exact = query.lower() in {symbol, qualified, row["name"].lower()}
        item = {k: v for k, v in row.items() if k != "name_en"}
        item.update(
            category="product",
            title=row["name"] or row["symbol"],
            summary=f"{row['symbol']} · {row['market']}",
        )
        ranked.append((0 if exact else 1, row["symbol"], product_key(row), item))
    ranked.sort(key=lambda r: r[:3])
    page = [r[3] for r in ranked[offset : offset + limit]]
    more = len(ranked) > offset + limit
    return {
        "items": page,
        "has_more": more,
        "next_offset": offset + limit if more else None,
        "pending": pending,
    }
