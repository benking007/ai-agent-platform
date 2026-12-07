# -*- coding: utf-8 -*-
"""只读开放库客户端。

只实现公开文档里的 GET。A 股日线和实时报价经 ``a_share_open`` 调用本模块，其它 fin-data 读取不导入它。
密钥只从环境变量读取，不写入日志、异常文本或 ``repr``。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping

import httpx

API_KEY_ENV = "FINANCEDB_API_KEY"
BASE_URL_ENV = "FINANCEDB_BASE_URL"
DEFAULT_BASE_URL = "https://api.open.invstbot.com"
DEFAULT_TIMEOUT = 30.0
_DATASET_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,127}$")
_DECIMAL_TEXT = re.compile(r"^-?\d+\.\d+$")
_MAX_LIMIT = 1000
_MAX_CODES = 20
_LIST_KEYS = ("datasets", "items", "data", "rows")


class OpenFinanceDbError(Exception):
    """开放接口错误。``message`` 不得包含密钥或请求头。"""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        error_code: str | None = None,
        retry_after: str | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.error_code = error_code
        self.retry_after = retry_after
        self.request_id = request_id

    def __str__(self) -> str:
        bits = [super().__str__()]
        if self.status is not None:
            bits.append(f"status={self.status}")
        if self.error_code:
            bits.append(f"error_code={self.error_code}")
        if self.retry_after:
            bits.append(f"retry_after={self.retry_after}")
        if self.request_id:
            bits.append(f"request_id={self.request_id}")
        return " ".join(bits)


@dataclass(frozen=True)
class DatasetRows:
    """一页记录。``rows`` 与 ``raw`` 保持上游原值，小数串不会被转成 float。"""

    dataset_id: str
    rows: list[dict[str, Any]]
    fields: list[str]
    next_cursor: str | None
    page_count: int | None
    raw: dict[str, Any]


def resolve_base_url(explicit: str | None = None) -> str:
    if explicit is not None and explicit.strip():
        return explicit.strip().rstrip("/")
    raw = (os.getenv(BASE_URL_ENV) or "").strip()
    return (raw or DEFAULT_BASE_URL).rstrip("/")


def resolve_api_key(explicit: str | None = None) -> str:
    if explicit is not None:
        return explicit.strip()
    return (os.getenv(API_KEY_ENV) or "").strip()


def json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, str):
        return "str"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def summarize_value_types(row: Mapping[str, Any]) -> dict[str, str]:
    return {str(key): json_type(value) for key, value in row.items()}


def _require_dataset_id(dataset_id: str) -> str:
    text = (dataset_id or "").strip()
    if not _DATASET_ID.fullmatch(text):
        raise OpenFinanceDbError("invalid dataset_id")
    return text


def _redact(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "[redacted]")
    return text


def _as_item_list(payload: Any) -> list[Any] | None:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in _LIST_KEYS:
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return None


def _field_names(payload: Mapping[str, Any]) -> list[str]:
    fields = payload.get("fields")
    names: list[str] = []
    if not isinstance(fields, list):
        return names
    for item in fields:
        if isinstance(item, str):
            names.append(item)
        elif isinstance(item, dict):
            name = item.get("name") or item.get("id")
            if isinstance(name, str):
                names.append(name)
    return names


def _parse_rows(dataset_id: str, payload: Any) -> DatasetRows:
    if not isinstance(payload, dict):
        raise OpenFinanceDbError("rows body is not an object")
    raw_rows = payload.get("rows")
    rows = [row for row in raw_rows if isinstance(row, dict)] if isinstance(raw_rows, list) else []
    cursor = payload.get("next_cursor")
    if cursor is not None and not isinstance(cursor, str):
        cursor = str(cursor)
    page_count = payload.get("page_count")
    if not isinstance(page_count, int) or isinstance(page_count, bool):
        page_count = None
    reported = payload.get("dataset_id")
    return DatasetRows(
        dataset_id=reported if isinstance(reported, str) and reported else dataset_id,
        rows=rows,
        fields=[str(item) for item in payload.get("fields") or []]
        if isinstance(payload.get("fields"), list)
        and all(isinstance(item, str) for item in payload.get("fields") or [])
        else _field_names(payload),
        next_cursor=cursor,
        page_count=page_count,
        raw=payload,
    )


class OpenFinanceDbClient:
    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = resolve_base_url(base_url)
        self._api_key = resolve_api_key(api_key)
        self.timeout = timeout
        self._transport = transport

    def __repr__(self) -> str:
        return (
            f"OpenFinanceDbClient(base_url={self.base_url!r}, "
            f"api_key_set={bool(self._api_key)})"
        )

    def _request(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not self._api_key:
            raise OpenFinanceDbError(
                f"missing {API_KEY_ENV}",
                error_code="missing_api_key",
            )
        url = f"{self.base_url}{path}"
        headers = {"X-API-Key": self._api_key, "Accept": "application/json"}
        cleaned = {key: value for key, value in (params or {}).items() if value is not None}
        try:
            with httpx.Client(transport=self._transport, timeout=self.timeout) as client:
                response = client.get(
                    url,
                    params=cleaned or None,
                    headers=headers,
                    follow_redirects=False,
                )
        except httpx.TimeoutException as exc:
            raise OpenFinanceDbError("timeout") from exc
        except httpx.HTTPError as exc:
            raise OpenFinanceDbError("unreachable") from exc
        return self._decode(response)

    def _decode(self, response: httpx.Response) -> Any:
        retry_after = response.headers.get("Retry-After")
        if 300 <= response.status_code < 400:
            raise OpenFinanceDbError(
                "redirect refused",
                status=response.status_code,
                retry_after=retry_after,
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise OpenFinanceDbError(
                "invalid json",
                status=response.status_code,
                retry_after=retry_after,
            ) from exc
        if response.status_code >= 400:
            body = payload if isinstance(payload, dict) else {}
            error_code = body.get("error_code")
            message = body.get("message") or body.get("error") or "upstream error"
            if not isinstance(message, str):
                message = "upstream error"
            request_id = body.get("request_id")
            raise OpenFinanceDbError(
                _redact(message[:300], self._api_key),
                status=response.status_code,
                error_code=str(error_code) if error_code else None,
                retry_after=retry_after,
                request_id=str(request_id) if request_id else None,
            )
        return payload

    def list_datasets(self) -> Any:
        return self._request("/v1/datasets")

    def get_dataset(self, dataset_id: str) -> Any:
        dataset_id = _require_dataset_id(dataset_id)
        return self._request(f"/v1/datasets/{dataset_id}")

    def get_rows(
        self,
        dataset_id: str,
        *,
        code: str | None = None,
        start: str | None = None,
        end: str | None = None,
        fields: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> DatasetRows:
        dataset_id = _require_dataset_id(dataset_id)
        if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > _MAX_LIMIT):
            raise OpenFinanceDbError("limit out of range 1..1000")
        payload = self._request(
            f"/v1/datasets/{dataset_id}/rows",
            {
                "code": code,
                "start": start,
                "end": end,
                "fields": fields,
                "cursor": cursor,
                "limit": limit,
            },
        )
        return _parse_rows(dataset_id, payload)

    def list_realtime(self) -> Any:
        return self._request("/v1/realtime")

    def get_realtime(self, dataset_id: str, codes: list[str]) -> Any:
        dataset_id = _require_dataset_id(dataset_id)
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in codes:
            code = str(raw).strip().upper()
            if not code or code in seen:
                continue
            seen.add(code)
            cleaned.append(code)
        if not cleaned or len(cleaned) > _MAX_CODES:
            raise OpenFinanceDbError("codes must contain 1..20 distinct values")
        return self._request(
            f"/v1/realtime/{dataset_id}",
            {"codes": ",".join(cleaned)},
        )


def _call_summary(name: str, fn: Callable[[], Any]) -> dict[str, Any]:
    try:
        return {"name": name, "ok": True, "body": fn()}
    except OpenFinanceDbError as exc:
        return {
            "name": name,
            "ok": False,
            "status": exc.status,
            "error_code": exc.error_code,
            "retry_after": exc.retry_after,
            "request_id": exc.request_id,
        }


def _summarize_datasets(payload: Any) -> dict[str, Any]:
    items = _as_item_list(payload)
    sample = items[0] if items and isinstance(items[0], dict) else {}
    ids = [
        item.get("id")
        for item in (items or [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    ]
    return {
        "name": "list_datasets",
        "ok": True,
        "top_type": json_type(payload),
        "top_keys": sorted(payload) if isinstance(payload, dict) else [],
        "count": len(items) if items is not None else None,
        "sample_keys": sorted(sample),
        "sample_value_types": summarize_value_types(sample),
        "has_daily": "daily" in ids,
    }


def _summarize_definition(payload: Any) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    row_count = body.get("row_count")
    return {
        "name": "get_dataset",
        "ok": True,
        "id": body.get("id") if isinstance(body.get("id"), str) else None,
        "top_keys": sorted(body),
        "field_names": _field_names(body),
        "row_count_type": json_type(row_count),
        "row_count": row_count if isinstance(row_count, (int, str)) and not isinstance(row_count, bool) else None,
    }


def _summarize_rows(page: DatasetRows) -> dict[str, Any]:
    first = page.rows[0] if page.rows else {}
    return {
        "name": "get_rows",
        "ok": True,
        "dataset_id": page.dataset_id,
        "returned": len(page.rows),
        "fields": page.fields,
        "first_row_types": summarize_value_types(first),
        "next_cursor_type": json_type(page.raw.get("next_cursor")),
        "page_count": page.page_count,
        "decimal_fields_are_strings": [
            key
            for key, value in first.items()
            if isinstance(value, str) and _DECIMAL_TEXT.fullmatch(value)
        ],
    }


def _summarize_realtime(payload: Any) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    items = _as_item_list(payload) or []
    datasets = []
    for item in items:
        if not isinstance(item, dict):
            continue
        datasets.append(
            {
                "id": item.get("id") if isinstance(item.get("id"), str) else None,
                "frequency": item.get("frequency") if isinstance(item.get("frequency"), str) else None,
                "field_names": _field_names(item),
            }
        )
    refresh = body.get("platform_refresh_seconds")
    return {
        "name": "list_realtime",
        "ok": True,
        "top_keys": sorted(body),
        "count": len(datasets),
        "datasets": datasets,
        "platform_refresh_seconds_type": json_type(refresh),
        "platform_refresh_seconds": refresh if isinstance(refresh, int) and not isinstance(refresh, bool) else None,
    }


def read_only_check(
    *,
    dataset_id: str = "daily",
    code: str = "600000.SH",
    limit: int = 2,
    client: OpenFinanceDbClient | None = None,
) -> dict[str, Any]:
    """列数据集、读一条定义、读一页记录、读实时目录。

    没有密钥时不发请求。结果只保留状态、字段名和 JSON 类型。
    """
    if client is None:
        if not resolve_api_key():
            return {
                "online": False,
                "skipped": True,
                "reason": f"missing {API_KEY_ENV}",
                "base_url": resolve_base_url(),
            }
        client = OpenFinanceDbClient()

    report: dict[str, Any] = {
        "online": True,
        "skipped": False,
        "base_url": client.base_url,
        "calls": [],
    }
    listed = _call_summary("list_datasets", client.list_datasets)
    if listed.get("ok"):
        report["calls"].append(_summarize_datasets(listed["body"]))
    else:
        listed.pop("body", None)
        report["calls"].append(listed)

    defined = _call_summary("get_dataset", lambda: client.get_dataset(dataset_id))
    if defined.get("ok"):
        report["calls"].append(_summarize_definition(defined["body"]))
    else:
        defined.pop("body", None)
        report["calls"].append(defined)

    rows = _call_summary(
        "get_rows",
        lambda: client.get_rows(dataset_id, code=code, limit=limit),
    )
    if rows.get("ok"):
        report["calls"].append(_summarize_rows(rows["body"]))
    else:
        rows.pop("body", None)
        report["calls"].append(rows)

    realtime = _call_summary("list_realtime", client.list_realtime)
    if realtime.get("ok"):
        report["calls"].append(_summarize_realtime(realtime["body"]))
    else:
        realtime.pop("body", None)
        report["calls"].append(realtime)
    return report
