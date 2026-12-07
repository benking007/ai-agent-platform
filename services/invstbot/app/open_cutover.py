# -*- coding: utf-8 -*-
"""把仍指向 fin-data 的读取改到开放库。

路径能对上在线数据集时，返回该数据集的 ``rows``，小数保持上游 JSON 原类型。
在线目录里没有的路径抛 ``OpenDatasetUnavailable``，不再请求 fin-data。
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .a_share_open import a_share_equity_open_code
from .open_financedb import OpenFinanceDbClient

_ROUTES_PATH = Path(__file__).with_name("open_dataset_routes.json")
_CODE_KEYS = ("code", "ts_code", "symbol", "symbols", "tsCode")
_DATE_KEYS = (
    "start",
    "end",
    "start_date",
    "end_date",
    "trade_date",
    "date",
    "ann_date",
    "nav_date",
    "cal_date",
    "list_date",
)
_SGE_CODES = {
    "AU9999": "Au99.99",
    "AU9995": "Au99.95",
    "AUTD": "Au(T+D)",
    "AU(T+D)": "Au(T+D)",
    "MAUTD": "mAu(T+D)",
}


class OpenDatasetUnavailable(Exception):
    """公开库没有这条数据集或写接口。调用方应把功能标成不可用。"""

    def __init__(self, path: str, detail: str = "") -> None:
        self.path = path
        self.detail = detail
        text = detail or f"开放库没有对应数据集，入口已停用：{path}"
        super().__init__(text)


@lru_cache(maxsize=1)
def _tables() -> tuple[dict[str, str], dict[str, dict[str, Any]], frozenset[str]]:
    payload = json.loads(_ROUTES_PATH.read_text(encoding="utf-8"))
    legacy = {str(key): str(value) for key, value in payload["legacy"].items()}
    datasets = payload["datasets"]
    realtime = frozenset(str(item) for item in payload["realtime"])
    return legacy, datasets, realtime


def legacy_paths() -> frozenset[str]:
    legacy, _datasets, _realtime = _tables()
    return frozenset(legacy)


def open_dataset_ids() -> frozenset[str]:
    legacy, datasets, realtime = _tables()
    return frozenset(legacy.values()) | frozenset(datasets) | realtime


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


# 这些表在公开库里有，但行接口不能按 1/5/15/30/60 分钟过滤。多周期入口临时仍读 fin-data。
_MINUTE_DATASETS = frozenset(
    {"hk_mins", "etf_mins", "opt_mins", "ft_mins", "idx_mins", "sw_mins", "stk_mins"}
)


def dataset_for_legacy(path: str) -> str | None:
    text = str(path or "").strip()
    legacy, _datasets, realtime = _tables()
    found = legacy.get(text)
    if found and found not in _MINUTE_DATASETS:
        return found
    matched = re.fullmatch(r"/api/v1/findata/raw/([A-Za-z0-9_]+)", text)
    if matched and matched.group(1) not in _MINUTE_DATASETS and (
        matched.group(1) in _tables()[1] or matched.group(1) in realtime
    ):
        return matched.group(1)
    return None


def is_open_get_path(path: str) -> bool:
    """``/v1/datasets/.../rows`` 与 ``/v1/realtime/...`` 里、目录确认存在的 GET。"""
    text = str(path or "").strip()
    if text == "/v1/realtime/quotes":
        return True
    _legacy, datasets, realtime = _tables()
    if text.startswith("/v1/realtime/"):
        return text.rsplit("/", 1)[-1] in realtime
    prefix = "/v1/datasets/"
    suffix = "/rows"
    if text.startswith(prefix) and text.endswith(suffix):
        return text[len(prefix) : -len(suffix)] in datasets
    return False


def open_rows_path(dataset_id: str) -> str:
    if dataset_id in _tables()[2]:
        return f"/v1/realtime/{dataset_id}"
    return f"/v1/datasets/{dataset_id}/rows"


def _first(params: dict[str, Any], names: tuple[str, ...]) -> str:
    for name in names:
        text = _text(params.get(name))
        if text:
            return text
    return ""


def _limit(value: Any) -> int:
    if isinstance(value, bool) or value is None or value == "":
        return 20
    if isinstance(value, int) and 1 <= value <= 1000:
        return value
    if isinstance(value, str) and value.isdigit():
        number = int(value)
        if 1 <= number <= 1000:
            return number
    return 20


def _client(client: OpenFinanceDbClient | None) -> OpenFinanceDbClient:
    return client or OpenFinanceDbClient()


def _normalize_code(dataset_id: str, code: str) -> str:
    text = code.strip()
    upper = text.upper()
    if dataset_id == "sge_daily":
        return _SGE_CODES.get(upper, text)
    if dataset_id.startswith("us_") and upper.endswith(".US"):
        return upper[: -3]
    if dataset_id == "fx_daily" and upper in {"XAU", "XAUUSD", "GOLD"}:
        return "XAUUSD.FXCM"
    if dataset_id == "hk_daily" or dataset_id == "hk_basic":
        if upper.endswith(".HK"):
            return upper
        digits = "".join(ch for ch in text if ch.isdigit())
        if digits:
            return f"{digits[-5:].zfill(5)}.HK"
    if text.isdigit() and len(text) == 6 and not dataset_id.startswith(("hk_", "us_", "fx_")):
        equity = a_share_equity_open_code(text)
        if equity:
            return equity
    return text


def _query_window(dataset_id: str, params: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    code = _first(params, _CODE_KEYS)
    if "," in code:
        code = code.split(",", 1)[0].strip()
    code = _normalize_code(dataset_id, code) if code else ""
    start = _first(params, ("start", "start_date", "start_m", "start_q"))
    end = _first(params, ("end", "end_date", "end_m", "end_q"))
    _meta_datasets = _tables()[1]
    date_field = str((_meta_datasets.get(dataset_id) or {}).get("date_field") or "")
    if not start and not end and date_field:
        point = _first(params, (date_field, "trade_date", "date", "ann_date", "nav_date", "cal_date"))
        if point:
            start = end = point
    return code or None, start or None, end or None


def _filter_rows(rows: list[dict[str, Any]], params: dict[str, Any]) -> list[dict[str, Any]]:
    used = set(_CODE_KEYS) | set(_DATE_KEYS) | {"fields", "limit", "cursor", "products"}
    extra = {key: _text(value) for key, value in params.items() if key not in used and _text(value)}
    if not extra:
        return rows
    kept = []
    for row in rows:
        if all(_text(row.get(key)) == value or _text(row.get(key)).upper() == value.upper() for key, value in extra.items() if key in row):
            kept.append(row)
    return kept if extra else rows


def _page_payload(dataset_id: str, page: Any, params: dict[str, Any]) -> dict[str, Any]:
    rows = _filter_rows(list(page.rows), params)
    return {
        "dataset_id": dataset_id,
        "rows": rows,
        "fields": list(page.fields),
        "next_cursor": page.next_cursor,
        "page_count": page.page_count,
        "source": f"open:{dataset_id}",
    }


def _read_dataset(
    dataset_id: str,
    params: dict[str, Any],
    *,
    client: OpenFinanceDbClient | None,
) -> dict[str, Any]:
    code, start, end = _query_window(dataset_id, params)
    fields = params.get("fields")
    if fields is not None and not isinstance(fields, str):
        fields = None
    page = _client(client).get_rows(
        dataset_id,
        code=code,
        start=start,
        end=end,
        fields=fields,
        limit=_limit(params.get("limit", params.get("page_size"))),
    )
    return _page_payload(dataset_id, page, params)


def _split_symbols(params: dict[str, Any]) -> list[str]:
    raw = _first(params, ("symbols", "symbol", "codes", "code", "ts_code", "products"))
    return [part.strip() for part in raw.replace("，", ",").split(",") if part.strip()]


def _realtime_target(symbol: str) -> tuple[str, str] | None:
    raw = symbol.strip()
    low = raw.lower()
    if low.startswith("hk") or raw.upper().endswith(".HK"):
        digits = "".join(ch for ch in raw if ch.isdigit())
        if digits:
            return "rt_hk_k", f"{digits[-5:].zfill(5)}.HK"
        return None
    if low.startswith("us") and re.fullmatch(r"us[A-Za-z0-9.\-]+", low):
        return None
    if low.startswith(("sh", "sz", "bj")) and low[2:3].isdigit():
        suffix = {"sh": "SH", "sz": "SZ", "bj": "BJ"}[low[:2]]
        digits = "".join(ch for ch in raw[2:] if ch.isdigit())[-6:]
        if len(digits) < 6:
            return None
        code = f"{digits}.{suffix}"
        if digits.startswith(("000", "399", "880", "881")):
            return "rt_idx_k", code
        if digits.startswith(("51", "56", "58", "15", "16")):
            return "rt_etf_k", code
        if digits.startswith(("11", "12")):
            return "rt_cb_k", code
    equity = a_share_equity_open_code(raw)
    if equity:
        head = equity.split(".", 1)[0]
        if head.startswith(("51", "56", "58", "15", "16")):
            return "rt_etf_k", equity
        if head.startswith(("11", "12")):
            return "rt_cb_k", equity
        if head.startswith(("000", "399", "88")):
            return "rt_idx_k", equity
        return "rt_k", equity
    upper = raw.upper()
    if upper in _SGE_CODES or upper.startswith("AU"):
        return None
    return None


def _read_realtime_symbols(
    params: dict[str, Any],
    *,
    client: OpenFinanceDbClient | None,
    only: str | None = None,
) -> dict[str, Any]:
    groups: dict[str, list[str]] = {}
    unavailable: list[str] = []
    for symbol in _split_symbols(params):
        target = _realtime_target(symbol)
        if target is None or (only and target[0] != only):
            unavailable.append(symbol)
            continue
        dataset_id, code = target
        groups.setdefault(dataset_id, [])
        if code not in groups[dataset_id]:
            groups[dataset_id].append(code)
    http = _client(client)
    rows: list[dict[str, Any]] = []
    fields: list[str] = []
    for dataset_id, codes in groups.items():
        for offset in range(0, len(codes), 20):
            payload = http.get_realtime(dataset_id, codes[offset : offset + 20])
            body = payload if isinstance(payload, dict) else {}
            got = body.get("rows")
            if isinstance(got, list):
                rows.extend(row for row in got if isinstance(row, dict))
            if not fields and isinstance(body.get("fields"), list):
                fields = [str(item) for item in body["fields"]]
    return {
        "dataset_id": only or "realtime",
        "rows": rows,
        "fields": fields,
        "unavailable_symbols": unavailable,
        "source": "open:realtime" if not only else f"open:{only}",
    }


def _open_dataset_id(path: str) -> str | None:
    text = str(path or "").strip()
    found = dataset_for_legacy(text)
    if found:
        return found
    prefix = "/v1/datasets/"
    suffix = "/rows"
    if text.startswith(prefix) and text.endswith(suffix):
        dataset_id = text[len(prefix) : -len(suffix)]
        if dataset_id in _tables()[1]:
            return dataset_id
    return None


def _requires_symbol(dataset_id: str) -> bool:
    """按证券代码取数的表。没给代码时不拉一整页，留给原来的缺参推断。"""
    meta = _tables()[1].get(dataset_id) or {}
    return str(meta.get("code_field") or "") == "ts_code"


def try_read(
    path: str,
    params: dict[str, Any] | None = None,
    *,
    client: OpenFinanceDbClient | None = None,
) -> dict[str, Any] | None:
    """对得上开放库就返回样本字段。没有对应数据集时返回 None，调用方临时仍读 fin-data。"""
    text = str(path or "").strip()
    query = params if isinstance(params, dict) else {}
    if text in {"/api/v1/realtime/quotes", "/v1/realtime/quotes", "/api/v1/web/quote"}:
        return None
    dataset_id = _open_dataset_id(text)
    if dataset_id and _requires_symbol(dataset_id) and not _first(query, _CODE_KEYS):
        return None
    if is_open_get_path(text) or dataset_for_legacy(text):
        return read_legacy(text, query, client=client)
    return None


def partition_realtime(symbols: list[str]) -> tuple[list[str], list[str]]:
    """能落到实时数据集的代码，以及仍要临时读 fin-data 的代码。"""
    opened: list[str] = []
    pending: list[str] = []
    for symbol in symbols:
        if _realtime_target(symbol):
            opened.append(symbol)
        else:
            pending.append(symbol)
    return opened, pending


def read_legacy(
    path: str,
    params: dict[str, Any] | None = None,
    *,
    client: OpenFinanceDbClient | None = None,
) -> dict[str, Any]:
    """读一条旧路径或开放路径。没有数据集时抛 ``OpenDatasetUnavailable``。"""
    text = str(path or "").strip()
    query = params if isinstance(params, dict) else {}
    if text in {"/api/v1/realtime/quotes", "/v1/realtime/quotes", "/api/v1/web/quote"}:
        return _read_realtime_symbols(query, client=client)
    dataset_id = dataset_for_legacy(text)
    if dataset_id is None:
        prefix = "/v1/datasets/"
        suffix = "/rows"
        if text.startswith(prefix) and text.endswith(suffix):
            dataset_id = text[len(prefix) : -len(suffix)]
            if dataset_id not in _tables()[1]:
                dataset_id = None
        elif text.startswith("/v1/realtime/"):
            name = text.rsplit("/", 1)[-1]
            if name in _tables()[2]:
                return _read_realtime_symbols(query, client=client, only=name)
    if dataset_id is None:
        raise OpenDatasetUnavailable(text)
    if dataset_id in _tables()[2]:
        return _read_realtime_symbols(query, client=client, only=dataset_id)
    if dataset_id == "fx_daily" and not _first(query, _CODE_KEYS):
        query = {**query, "ts_code": "XAUUSD.FXCM"}
    return _read_dataset(dataset_id, query, client=client)
