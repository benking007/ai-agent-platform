"""myfund 侧产品档案展示：名称和粗类优先 fin-data 主表。

``GET /api/v1/instruments`` 命中时覆盖展示名和粗类 ``instrument_type``。
粗类为空则保留原来的细类 / 搜索 type，不用中文名把港股猜成 ETF 或指数。
隔离行打上 ``governance_label=quarantine``，不当成普通 equity。
美股 ``unclassified`` 保持原样，不补 NASDAQ。

主表请求失败时原样返回，调用方继续用目录或 Tushare basic。
"""

from __future__ import annotations

from typing import Any, Mapping

import httpx

from . import config
from .fin_data_token import fin_data_headers

_COARSE = frozenset({"equity", "etf", "index", "other"})
_FLAGS = frozenset({"active", "unclassified", "quarantine"})
_FINE = {
    "EQUITY": "equity",
    "STOCK": "equity",
    "A_STOCK": "equity",
    "ASHARE": "equity",
    "ETF": "etf",
    "LOF": "etf",
    "REIT": "other",
    "SW_INDEX": "index",
    "INDEX": "index",
}
_CN_DISPLAY_KEYS = ("cnname", "csname", "security_name_abbr")
_NESTED_NAME_SECTIONS = ("quote", "fundamentals", "info", "ggt", "snapshot")
_LOOKUP_TIMEOUT = 0.8


def coarse_type(value: Any) -> str | None:
    raw = str(value or "").strip()
    if not raw or raw.upper() == "QUARANTINE":
        return None
    lower = raw.lower()
    if lower in _COARSE:
        return lower
    return _FINE.get(raw.upper())


def master_view(master: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(master, Mapping):
        return None
    raw_type = str(master.get("instrument_type") or "").strip()
    flag = str(master.get("governance_flag") or "").strip().lower()
    if raw_type.upper() == "QUARANTINE":
        flag = "quarantine"
    if flag not in _FLAGS:
        flag = ""
    return {
        "name": str(master.get("name") or "").strip(),
        "name_en": str(master.get("name_en") or "").strip(),
        "instrument_type": coarse_type(raw_type),
        "governance_flag": flag,
    }


def apply_search_display(item: Mapping[str, Any], master: Mapping[str, Any] | None) -> dict[str, Any]:
    """搜索行：粗类写入 instrument_type / asset_kind。隔离的 equity 不再留着 equity。"""
    out = apply_master_display(item, master)
    view = master_view(master)
    if not view:
        return out
    if view["governance_flag"] == "quarantine":
        shown = str(out.get("asset_kind") or view["instrument_type"] or "").lower()
        if shown in {"", "equity", "stock"}:
            out["asset_kind"] = ""
        elif view["instrument_type"]:
            out["asset_kind"] = view["instrument_type"]
        return out
    if view["instrument_type"]:
        out["asset_kind"] = view["instrument_type"]
    return out


def _refresh_named_section(node: Any, name: str) -> Any:
    """档案分段里已经带 name 的字典改成主表名，含 items/data/list。"""
    if not name or not isinstance(node, dict):
        return node
    out = dict(node)
    changed = False
    if "name" in out:
        out["name"] = name
        changed = True
    for key in ("items", "data", "list"):
        raw = out.get(key)
        if not isinstance(raw, list):
            continue
        refreshed: list[Any] = []
        list_changed = False
        for item in raw:
            if isinstance(item, dict) and "name" in item:
                copied = dict(item)
                copied["name"] = name
                refreshed.append(copied)
                list_changed = True
            else:
                refreshed.append(item)
        if list_changed:
            out[key] = refreshed
            changed = True
    return out if changed else node


def apply_master_display(item: Mapping[str, Any], master: Mapping[str, Any] | None) -> dict[str, Any]:
    """覆盖展示名和粗类。不改搜索 ``type``，不写交易所。"""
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
        refreshed = _refresh_named_section(out.get(section), view["name"])
        if refreshed is not out.get(section):
            out[section] = refreshed
    return out


def _items_from_payload(payload: Any) -> list[dict[str, Any]] | None:
    if not isinstance(payload, dict) or payload.get("source") != "core_instruments":
        return None
    raw = payload.get("items")
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, dict)]


def fetch_instrument_items(params: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """同步读主表。网络 / 非主表响应返回 None，空列表表示主表没有命中。"""
    try:
        response = httpx.get(
            f"{config.FIN_DATA_BASE_URL}/api/v1/instruments",
            params={key: value for key, value in params.items() if value is not None},
            headers=fin_data_headers() or None,
            timeout=_LOOKUP_TIMEOUT,
        )
        response.raise_for_status()
        return _items_from_payload(response.json())
    except Exception:
        return None


def _query_for_search_row(row: Mapping[str, Any]) -> dict[str, Any] | None:
    raw = str(row.get("ts_code") or row.get("symbol") or row.get("code") or "").strip().upper()
    if not raw:
        return None
    market = str(row.get("market") or "").upper()
    if raw.endswith(".HK") or market in {"HK", "港股·港交所"}:
        code = raw.split(".", 1)[0].zfill(5) if raw.split(".", 1)[0].isdigit() else raw.split(".", 1)[0]
        api_market = "HK"
    elif raw.endswith(".US") or market in {"US", "美股"}:
        code = raw.removesuffix(".US")
        api_market = "US"
    elif "." in raw and raw.rsplit(".", 1)[-1] in {"SH", "SZ", "BJ"}:
        code = raw.split(".", 1)[0]
        api_market = "A"
    elif market in {"CN", "A", "SH", "SZ", "BJ"}:
        code = raw.split(".", 1)[0]
        api_market = "A"
    else:
        return None
    if not code:
        return None
    return {"market": api_market, "code": code, "limit": 5, "include_quarantine": True}


async def overlay_rows_from_master(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tushare basic 扇出结果能对上主表时改展示名和粗类。失败保留原行。"""
    if not rows:
        return rows
    overlaid: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=_LOOKUP_TIMEOUT) as client:
            for row in rows:
                params = _query_for_search_row(row)
                master = None
                if params is not None:
                    try:
                        response = await client.get(
                            f"{config.FIN_DATA_BASE_URL}/api/v1/instruments",
                            params=params,
                            headers=fin_data_headers() or None,
                        )
                        response.raise_for_status()
                        master = pick_master_row(
                            _items_from_payload(response.json()),
                            str(params.get("code") or ""),
                            str(row.get("ts_code") or ""),
                        )
                    except Exception:
                        master = None
                overlaid.append(apply_search_display(row, master))
    except Exception:
        return [dict(row) for row in rows]
    return overlaid


def pick_master_row(rows: list[dict[str, Any]] | None, *needles: str) -> dict[str, Any] | None:
    if not rows:
        return None
    wanted = {str(item or "").strip().upper() for item in needles if str(item or "").strip()}
    bare = {item.split(".", 1)[0] for item in wanted}
    for row in rows:
        symbol = str(row.get("symbol") or "").strip().upper()
        code = str(row.get("code") or "").strip().upper()
        if symbol in wanted or code in wanted or code in bare or symbol.split(".", 1)[0] in bare:
            return row
    if len(rows) == 1 and not wanted:
        return rows[0]
    return None
