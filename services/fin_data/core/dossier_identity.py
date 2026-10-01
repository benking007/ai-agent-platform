# -*- coding: utf-8 -*-
"""产品档案展示：名称和粗类优先 ``core_instruments``。

主表有行时，覆盖展示名（``name``，以及行上已经存在的中文简称 / 英文名）
和粗类 ``instrument_type``。粗类为空则保留调用方原来的细类，不用名称猜
港股 ETF / 指数，也不把美股空 venue 写成 NASDAQ。

``governance_flag=quarantine``（以及历史哨兵 ``instrument_type=QUARANTINE``）
只打标，不改成普通 equity，不删行。``unclassified`` 保持未分类。

主表没有行、库不可用或表不存在时，原样返回。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from core.db_connection import get_connection
from core.symbol_utils import canonical_instrument_type

_COARSE = frozenset({"equity", "etf", "index", "other"})
_FLAGS = frozenset({"active", "unclassified", "quarantine"})
_CN_DISPLAY_KEYS = ("cnname", "csname", "security_name_abbr")
_NESTED_NAME_SECTIONS = ("quote", "fundamentals", "info", "ggt", "snapshot")


def master_view(master: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """把主表行收成展示用的名称 / 粗类 / 治理标记。没有行则 None。"""
    if not isinstance(master, Mapping):
        return None
    raw_type = str(master.get("instrument_type") or "").strip()
    sentinel = raw_type.upper() == "QUARANTINE"
    coarse = None
    if raw_type and not sentinel:
        mapped = canonical_instrument_type(raw_type)
        if mapped in _COARSE:
            coarse = mapped
    flag = str(master.get("governance_flag") or "").strip().lower()
    if sentinel:
        flag = "quarantine"
    if flag not in _FLAGS:
        flag = ""
    return {
        "name": str(master.get("name") or "").strip(),
        "name_en": str(master.get("name_en") or "").strip(),
        "instrument_type": coarse,
        "governance_flag": flag,
    }


def _refresh_named_section(node: Any, name: str, name_en: str) -> Any:
    """档案分段里已经带 name 的字典改成主表名，含 items/data/list。"""
    if not isinstance(node, dict) or not (name or name_en):
        return node
    out = dict(node)
    changed = False
    if name and "name" in out:
        out["name"] = name
        changed = True
    if name_en and "enname" in out:
        out["enname"] = name_en
        changed = True
    for key in ("items", "data", "list"):
        raw = out.get(key)
        if not isinstance(raw, list):
            continue
        refreshed: list[Any] = []
        list_changed = False
        for item in raw:
            if not isinstance(item, dict):
                refreshed.append(item)
                continue
            if (name and "name" in item) or (name_en and "enname" in item):
                copied = dict(item)
                if name and "name" in copied:
                    copied["name"] = name
                if name_en and "enname" in copied:
                    copied["enname"] = name_en
                refreshed.append(copied)
                list_changed = True
            else:
                refreshed.append(item)
        if list_changed:
            out[key] = refreshed
            changed = True
    return out if changed else node


def apply_master_display(item: Mapping[str, Any], master: Mapping[str, Any] | None) -> dict[str, Any]:
    """主表命中时覆盖展示名和粗类。未命中返回浅拷贝，不发明类型。"""
    out = dict(item)
    view = master_view(master)
    if not view:
        return out
    if view["name"]:
        out["name"] = view["name"]
        out["name_source"] = "core_instruments"
        for key in _CN_DISPLAY_KEYS:
            if key in out:
                out[key] = view["name"]
    if view["name_en"]:
        out["name_en"] = view["name_en"]
        if "enname" in out:
            out["enname"] = view["name_en"]
    if view["instrument_type"]:
        out["instrument_type"] = view["instrument_type"]
    if view["governance_flag"]:
        out["governance_flag"] = view["governance_flag"]
    if view["governance_flag"] == "quarantine":
        out["governance_label"] = "quarantine"
        out["display_role"] = "quarantine"
    for section in _NESTED_NAME_SECTIONS:
        refreshed = _refresh_named_section(
            out.get(section), view["name"], view["name_en"]
        )
        if refreshed is not out.get(section):
            out[section] = refreshed
    return out


def _text(value: Any) -> str:
    return str(value or "").strip().upper()


def candidate_keys(row: Mapping[str, Any]) -> list[str]:
    """一行档案或 basic 记录上，可能对上主表的代码。"""
    keys: list[str] = []

    def add(value: str) -> None:
        if value and value not in keys:
            keys.append(value)

    for field in ("ts_code", "symbol", "code"):
        add(_text(row.get(field)))
    market = _text(row.get("market"))
    raw_code = _text(row.get("code") or row.get("symbol") or row.get("ts_code"))
    bare = raw_code.split(".", 1)[0]
    if market == "HK" and bare.isdigit():
        add(bare.zfill(5))
        add(f"{bare.zfill(5)}.HK")
    elif market == "US" and bare:
        add(bare.removesuffix(".US"))
        add(f"{bare.removesuffix('.US')}.US")
    elif market in {"SH", "SZ", "BJ", "SI"} and bare:
        add(f"{bare}.{market}")
    return keys


def index_master_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """symbol / ``code.market`` / 唯一裸代码 → 主表行。"""
    indexed: dict[str, dict[str, Any]] = {}
    by_code: dict[str, list[dict[str, Any]]] = {}
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        row = dict(raw)
        symbol = _text(row.get("symbol"))
        code = _text(row.get("code"))
        market = _text(row.get("market"))
        if symbol:
            indexed.setdefault(symbol, row)
        if code and market:
            indexed.setdefault(f"{code}.{market}", row)
            if market == "HK" and code.isdigit():
                padded = code.zfill(5)
                indexed.setdefault(padded, row)
                indexed.setdefault(f"{padded}.HK", row)
            if market == "US":
                indexed.setdefault(code.removesuffix(".US"), row)
                indexed.setdefault(f"{code.removesuffix('.US')}.US", row)
        if code:
            by_code.setdefault(code, []).append(row)
    for code, group in by_code.items():
        if len(group) == 1:
            indexed.setdefault(code, group[0])
    return indexed


def match_master(
    rows: Sequence[Mapping[str, Any]],
    item: Mapping[str, Any],
    *,
    symbol: str = "",
    code: str = "",
    market: str = "",
) -> dict[str, Any] | None:
    """按 symbol，其次唯一裸代码，对上一条主表行。对不上返回 None。"""
    indexed = index_master_rows(rows)
    probe = dict(item)
    if symbol:
        probe.setdefault("symbol", symbol)
    if code:
        probe.setdefault("code", code)
    if market:
        probe.setdefault("market", market)
    for key in candidate_keys(probe):
        found = indexed.get(key)
        if found is not None:
            return found
    bare = _text(code or item.get("code") or item.get("symbol") or item.get("ts_code")).split(".", 1)[0]
    if market in {"A", "CN"} and bare:
        hits = [
            row
            for row in rows
            if isinstance(row, Mapping) and _text(row.get("code")) == bare and _text(row.get("market")) in {"SH", "SZ", "BJ"}
        ]
        if len(hits) == 1:
            return dict(hits[0])
    return None


def _mapping(row: Any) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return {str(key): row[key] for key in row.keys()}
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    return {}


def _load_rows(conn, symbols: Sequence[str], codes: Sequence[str]) -> list[dict[str, Any]]:
    symbols = [item for item in dict.fromkeys(symbols) if item]
    codes = [item for item in dict.fromkeys(codes) if item]
    if not symbols and not codes:
        return []
    clauses: list[str] = []
    params: list[Any] = []
    if symbols:
        marks = ", ".join(["%s"] * len(symbols))
        clauses.append(f"symbol IN ({marks})")
        params.extend(symbols)
    if codes:
        marks = ", ".join(["%s"] * len(codes))
        clauses.append(f"code IN ({marks})")
        params.extend(codes)
    sql = (
        "SELECT symbol, code, market, name, name_en, instrument_type, governance_flag "
        f"FROM core_instruments WHERE {' OR '.join(clauses)}"
    )
    return [_mapping(row) for row in conn.execute(sql, params).fetchall()]


def _split_keys(keys: Sequence[str]) -> tuple[list[str], list[str]]:
    symbols: list[str] = []
    codes: list[str] = []
    for key in keys:
        text = _text(key)
        if not text:
            continue
        if "." in text:
            symbols.append(text)
            bare = text.split(".", 1)[0]
            if bare:
                codes.append(bare)
        else:
            codes.append(text)
            symbols.append(text)
            if text.isdigit():
                symbols.append(f"{text.zfill(5)}.HK")
                codes.append(text.zfill(5))
    return symbols, codes


def _subject_keys(*, code: str = "", market: str = "", symbol: str = "") -> list[str]:
    item: dict[str, Any] = {}
    if code:
        item["code"] = code
    if market:
        item["market"] = market
    if symbol:
        item["symbol"] = symbol
    keys = candidate_keys(item)
    market_code = _text(market)
    bare = _text(code or symbol).split(".", 1)[0]
    if bare and market_code in {"A", "CN", ""}:
        for suffix in ("SH", "SZ", "BJ"):
            dotted = f"{bare}.{suffix}"
            if dotted not in keys:
                keys.append(dotted)
    if bare and market_code == "US":
        for extra in (bare.removesuffix(".US"), f"{bare.removesuffix('.US')}.US"):
            if extra not in keys:
                keys.append(extra)
    return keys


def _query(conn, keys: Sequence[str]) -> list[dict[str, Any]]:
    symbols, codes = _split_keys(keys)
    rows: list[dict[str, Any]] = []
    step = 300
    for start in range(0, max(len(symbols), len(codes), 1), step):
        chunk_symbols = symbols[start : start + step]
        chunk_codes = codes[start : start + step]
        if not chunk_symbols and not chunk_codes:
            continue
        rows.extend(_load_rows(conn, chunk_symbols, chunk_codes))
    return rows


def _connect():
    conn = get_connection()
    return conn


def enrich_rows(rows: Sequence[Any]) -> list[Any]:
    """列表里每一行能对上主表时覆盖名称和粗类。失败则原样返回。"""
    if not rows:
        return list(rows)
    dict_rows = [row for row in rows if isinstance(row, Mapping)]
    if not dict_rows:
        return list(rows)
    keys: list[str] = []
    for row in dict_rows:
        keys.extend(candidate_keys(row))
    conn = None
    try:
        conn = _connect()
        loaded = _query(conn, keys)
    except Exception:
        return list(rows)
    finally:
        if conn is not None:
            conn.close()
    enriched: list[Any] = []
    for row in rows:
        if not isinstance(row, Mapping):
            enriched.append(row)
            continue
        master = match_master(loaded, row)
        enriched.append(apply_master_display(row, master))
    return enriched


def enrich_items_response(body: Any) -> Any:
    """``{items: [...]}`` 产品列表。没有 items 的错误体不动。"""
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        return body
    items = enrich_rows(body["items"])
    if items == list(body["items"]):
        merged = dict(body)
        merged["items"] = items
        return merged
    merged = dict(body)
    merged["items"] = items
    return merged


def enrich_subject(
    payload: Any,
    *,
    code: str = "",
    market: str = "",
    symbol: str = "",
) -> Any:
    """单标的 dossier / 详情。主表未命中时不增加粗类。"""
    if not isinstance(payload, dict):
        return payload
    keys = _subject_keys(code=code, market=market, symbol=symbol or str(payload.get("ts_code") or payload.get("symbol") or ""))
    if not keys and not code:
        return payload
    conn = None
    try:
        conn = _connect()
        loaded = _query(conn, keys)
    except Exception:
        return payload
    finally:
        if conn is not None:
            conn.close()
    probe = {
        "code": code or payload.get("code"),
        "symbol": symbol or payload.get("symbol") or payload.get("ts_code"),
        "ts_code": payload.get("ts_code") or symbol,
        "market": market or payload.get("market"),
    }
    master = match_master(loaded, probe, symbol=symbol, code=code, market=market)
    return apply_master_display(payload, master)


__all__ = [
    "apply_master_display",
    "candidate_keys",
    "enrich_items_response",
    "enrich_rows",
    "enrich_subject",
    "index_master_rows",
    "master_view",
    "match_master",
]
