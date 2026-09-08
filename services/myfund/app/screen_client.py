"""Typed myfund client for fin-data's deterministic screen endpoint.

This module is intentionally not wired into automation or chat.  D2/D3 may
consume it behind their own default-off flags without changing legacy routes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Annotated, Any

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

from . import config
from .http_pool import LoopBoundPool
from .screen_spec import ScreenSpecV1, validate_screen_spec

SCREEN_EXECUTE_PATH = "/api/v1/screen/execute"
SW_L1_MEMBERS_PATH = "/api/v1/tushare/index/member/sw"

# Agent tools already use a 120s outer limit and disable the nested HTTP limit.
# This deterministic call does not necessarily run inside that tool boundary,
# so keep an explicit 120s cap; D2/D3 may pass a smaller remaining-run budget.
DEFAULT_SCREEN_TIMEOUT_SEC = 120.0

NonNegativeStrictInt = Annotated[StrictInt, Field(ge=0)]


class ScreenClientError(RuntimeError):
    """Base class for errors a D2/D3 consumer must handle fail-closed."""

    code = "screen_client_error"

    def __init__(self, message: str, *, url: str, retryable: bool) -> None:
        super().__init__(message)
        self.url = url
        self.retryable = retryable


class ScreenConnectionError(ScreenClientError):
    """fin-data could not be reached or the request timed out."""

    code = "screen_connection_failed"


class ScreenHTTPError(ScreenClientError):
    """fin-data returned a non-2xx status, preserving its typed payload."""

    code = "screen_http_error"

    def __init__(
        self,
        message: str,
        *,
        url: str,
        status_code: int,
        payload: Any,
        response_text: str,
    ) -> None:
        super().__init__(
            message,
            url=url,
            retryable=status_code >= 500 or status_code in {408, 429},
        )
        self.status_code = status_code
        self.payload = payload
        self.response_text = response_text


class ScreenReceiptParseError(ScreenClientError):
    """A successful HTTP response did not contain a valid C2 receipt."""

    code = "screen_receipt_parse_failed"


class SectorGroupMappingError(ScreenClientError):
    """Candidate symbols cannot be bound to one complete SW L1 grouping."""

    code = "sector_group_binding_unavailable"

    def __init__(
        self,
        message: str,
        *,
        missing_symbols: Sequence[str] = (),
        ambiguous_symbols: Sequence[str] = (),
    ) -> None:
        super().__init__(message, url=SW_L1_MEMBERS_PATH, retryable=False)
        self.missing_symbols = tuple(missing_symbols)
        self.ambiguous_symbols = tuple(ambiguous_symbols)


class _ReceiptCoverage(BaseModel):
    model_config = ConfigDict(extra="allow")

    scanned: NonNegativeStrictInt
    matched: NonNegativeStrictInt
    returned: NonNegativeStrictInt
    truncated: StrictBool
    truncated_count: NonNegativeStrictInt
    per_predicate: list[dict[str, Any]]


class _ReceiptCandidate(BaseModel):
    model_config = ConfigDict(extra="allow")

    symbol: str = Field(min_length=1, max_length=64)
    name: str | None = Field(default=None, max_length=256)
    score: Annotated[StrictFloat, Field(allow_inf_nan=False)]
    evidence: dict[str, Any]

    @field_validator("symbol")
    @classmethod
    def normalize_symbol(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not normalized:
            raise ValueError("screen result symbol 不能为空")
        return normalized


class _ScreenExecutionReceipt(BaseModel):
    model_config = ConfigDict(extra="allow")

    as_of: str
    coverage: _ReceiptCoverage
    results: list[_ReceiptCandidate]
    empty_reason: str | None = None
    partial_failures: list[dict[str, Any]] | None = None

    @field_validator("as_of")
    @classmethod
    def validate_as_of(cls, value: str) -> str:
        normalized = value.strip()
        try:
            parsed = date.fromisoformat(normalized)
        except (TypeError, ValueError) as exc:
            raise ValueError("screen receipt as_of 必须是 ISO 日期") from exc
        if parsed.isoformat() != normalized:
            raise ValueError("screen receipt as_of 必须是 ISO 日期")
        return normalized

    @model_validator(mode="after")
    def validate_counts(self):
        returned = len(self.results)
        if self.coverage.returned != returned:
            raise ValueError("coverage.returned 与 results 数量不一致")
        if self.coverage.matched < returned:
            raise ValueError("coverage.matched 不能小于 returned")
        if self.coverage.truncated != (self.coverage.truncated_count > 0):
            raise ValueError("coverage truncated 与 truncated_count 不一致")
        if self.coverage.truncated_count != self.coverage.matched - returned:
            raise ValueError("coverage.truncated_count 与 matched/returned 不一致")
        if not self.results and not str(self.empty_reason or "").strip():
            raise ValueError("空 results 必须提供 empty_reason")
        return self


_pool = LoopBoundPool(
    lambda: httpx.AsyncClient(
        timeout=httpx.Timeout(DEFAULT_SCREEN_TIMEOUT_SEC),
        limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
    )
)


def _client() -> httpx.AsyncClient:
    return _pool.get()


def _timeout(value: float) -> float:
    resolved = float(value)
    if resolved <= 0:
        raise ValueError("screen timeout 必须大于 0")
    return resolved


def _url(path: str) -> str:
    return f"{config.FIN_DATA_BASE_URL}{path}"


def _http_error(response: httpx.Response, url: str) -> ScreenHTTPError:
    try:
        payload: Any = response.json()
    except ValueError:
        payload = None
    text = (response.text or "")[:1000]
    return ScreenHTTPError(
        f"fin-data HTTP {response.status_code}",
        url=url,
        status_code=response.status_code,
        payload=payload,
        response_text=text,
    )


def _decode_receipt(response: httpx.Response, url: str) -> dict[str, Any]:
    if not response.is_success:
        raise _http_error(response, url)
    try:
        payload = response.json()
    except ValueError as exc:
        raise ScreenReceiptParseError(
            "fin-data screen 回执不是有效 JSON", url=url, retryable=True
        ) from exc
    try:
        receipt = _ScreenExecutionReceipt.model_validate(payload)
    except (TypeError, ValidationError) as exc:
        raise ScreenReceiptParseError(
            "fin-data screen 回执不符合 C2 契约", url=url, retryable=True
        ) from exc
    return receipt.model_dump(mode="json", exclude_none=True)


def _decode_items(response: httpx.Response, url: str) -> list[dict[str, Any]]:
    if not response.is_success:
        raise _http_error(response, url)
    try:
        payload = response.json()
    except ValueError as exc:
        raise ScreenReceiptParseError(
            "fin-data 行业回执不是有效 JSON", url=url, retryable=True
        ) from exc
    items = payload.get("items") if isinstance(payload, Mapping) else None
    if not isinstance(items, list) or not all(
        isinstance(item, Mapping) for item in items
    ):
        raise ScreenReceiptParseError(
            "fin-data 行业回执缺少 items", url=url, retryable=True
        )
    return [dict(item) for item in items]


async def execute_screen_spec(
    spec: ScreenSpecV1 | Mapping[str, Any],
    *,
    timeout: float = DEFAULT_SCREEN_TIMEOUT_SEC,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """POST a validated ScreenSpecV1 and return a validated C2 receipt dict."""

    request_body = validate_screen_spec(spec).model_dump(mode="json")
    url = _url(SCREEN_EXECUTE_PATH)
    try:
        response = await (client or _client()).post(
            url, json=request_body, timeout=_timeout(timeout)
        )
    except httpx.RequestError as exc:
        raise ScreenConnectionError(
            f"fin-data screen 连接失败: {str(exc) or type(exc).__name__}",
            url=url,
            retryable=True,
        ) from exc
    return _decode_receipt(response, url)


def execute_screen_spec_sync(
    spec: ScreenSpecV1 | Mapping[str, Any],
    *,
    timeout: float = DEFAULT_SCREEN_TIMEOUT_SEC,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Synchronous counterpart for non-async consumers and isolated jobs."""

    request_body = validate_screen_spec(spec).model_dump(mode="json")
    url = _url(SCREEN_EXECUTE_PATH)
    resolved_timeout = _timeout(timeout)
    try:
        if client is not None:
            response = client.post(url, json=request_body, timeout=resolved_timeout)
        else:
            with httpx.Client(timeout=resolved_timeout) as owned_client:
                response = owned_client.post(url, json=request_body)
    except httpx.RequestError as exc:
        raise ScreenConnectionError(
            f"fin-data screen 连接失败: {str(exc) or type(exc).__name__}",
            url=url,
            retryable=True,
        ) from exc
    return _decode_receipt(response, url)


def aggregate_sector_groups(
    symbols: Sequence[str], membership_items: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Map every candidate to exactly one current SW L1 group and summarize it.

    The fin-data C2 receipt is symbol-level only.  Its existing SW membership
    endpoint is the deterministic source; myfund watchlist groups are user-owned
    and universe-specific, so they are deliberately not used as industry truth.
    """

    candidates = tuple(
        dict.fromkeys(
            normalized
            for raw in symbols
            if (normalized := str(raw or "").strip().upper())
        )
    )
    if not candidates:
        return {"group_keys": [], "groups": [], "mapped_count": 0}
    target = set(candidates)
    memberships: dict[str, set[tuple[str, str]]] = {
        symbol: set() for symbol in candidates
    }
    for row in membership_items:
        symbol = str(row.get("ts_code") or "").strip().upper()
        if symbol not in target:
            continue
        if str(row.get("is_new") or "Y").strip().upper() not in {"", "Y"}:
            continue
        group_key = str(row.get("l1_code") or "").strip().upper()
        group_name = str(row.get("l1_name") or "").strip()
        if group_key and group_name:
            memberships[symbol].add((group_key, group_name))

    missing = [symbol for symbol in candidates if not memberships[symbol]]
    ambiguous = [
        symbol
        for symbol in candidates
        if len({key for key, _name in memberships[symbol]}) > 1
    ]
    if missing or ambiguous:
        details = []
        if missing:
            details.append(f"缺失 {len(missing)} 只")
        if ambiguous:
            details.append(f"多重归属 {len(ambiguous)} 只")
        raise SectorGroupMappingError(
            "申万 L1 行业映射不完整（" + "，".join(details) + "）",
            missing_symbols=missing,
            ambiguous_symbols=ambiguous,
        )

    grouped: dict[str, dict[str, Any]] = {}
    for symbol in candidates:
        group_key = next(iter({key for key, _name in memberships[symbol]}))
        group_names = sorted(
            name for key, name in memberships[symbol] if key == group_key
        )
        group = grouped.setdefault(
            group_key,
            {
                "group_key": group_key,
                "group_name": group_names[0],
                "count": 0,
                "symbols": [],
            },
        )
        group["count"] += 1
        group["symbols"].append(symbol)

    groups = [grouped[key] for key in sorted(grouped)]
    return {
        "group_keys": [item["group_key"] for item in groups],
        "groups": groups,
        "mapped_count": len(candidates),
    }


async def resolve_sector_groups(
    symbols: Sequence[str],
    *,
    timeout: float = DEFAULT_SCREEN_TIMEOUT_SEC,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Fetch current SW members once and aggregate candidate group bindings."""

    url = _url(SW_L1_MEMBERS_PATH)
    try:
        response = await (client or _client()).get(
            url,
            params={"is_new": "Y", "limit": 10000},
            timeout=_timeout(timeout),
        )
    except httpx.RequestError as exc:
        raise ScreenConnectionError(
            f"fin-data 行业映射连接失败: {str(exc) or type(exc).__name__}",
            url=url,
            retryable=True,
        ) from exc
    return aggregate_sector_groups(symbols, _decode_items(response, url))


async def close_screen_client() -> None:
    """Close the current event loop's pooled client."""

    await _pool.close()


def _reset_screen_clients_for_tests() -> None:
    _pool.reset_for_tests()


__all__ = [
    "DEFAULT_SCREEN_TIMEOUT_SEC",
    "SCREEN_EXECUTE_PATH",
    "SW_L1_MEMBERS_PATH",
    "ScreenClientError",
    "ScreenConnectionError",
    "ScreenHTTPError",
    "ScreenReceiptParseError",
    "SectorGroupMappingError",
    "aggregate_sector_groups",
    "close_screen_client",
    "execute_screen_spec",
    "execute_screen_spec_sync",
    "resolve_sector_groups",
]
