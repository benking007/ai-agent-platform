"""fin-data HTTP 客户端（只读 GET）。

BaseURL：``MYFUND_FIN_DATA_BASE``，缺省 ``http://127.0.0.1:8000``。
兼容回退 ``FIN_DATA_BASE_URL``（myfund 既有配置）。超时默认 8s。
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from .errors import DataError

DEFAULT_BASE = "http://127.0.0.1:8000"
DEFAULT_TIMEOUT = 8.0


def resolve_fin_data_base(explicit: str | None = None) -> str:
    if explicit:
        return explicit.rstrip("/")
    for key in ("MYFUND_FIN_DATA_BASE", "FIN_DATA_BASE_URL"):
        val = (os.getenv(key) or "").strip()
        if val:
            return val.rstrip("/")
    return DEFAULT_BASE


def decode_response(resp: httpx.Response, source: str) -> Any:
    """把 httpx 响应归一为 JSON；非 2xx / 非法 JSON 抛 DataError。"""
    try:
        payload = resp.json()
    except ValueError as exc:
        snippet = (resp.text or "")[:200]
        raise DataError(
            f"invalid json (http {resp.status_code}): {snippet}",
            source=source,
            status=resp.status_code,
        ) from exc
    if resp.status_code >= 400:
        detail = ""
        if isinstance(payload, dict):
            detail = str(
                payload.get("error")
                or payload.get("detail")
                or payload.get("message")
                or payload
            )[:300]
        raise DataError(
            f"http {resp.status_code}: {detail or 'upstream error'}",
            source=source,
            status=resp.status_code,
        )
    return payload


class FinDataClient:
    """同步 GET 客户端。任务脚本用；不走 myfund FastAPI 代理。"""

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.base_url = resolve_fin_data_base(base_url)
        self.timeout = timeout

    def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        source: str | None = None,
    ) -> Any:
        src = source or path
        cleaned = {k: v for k, v in (params or {}).items() if v is not None}
        text = path if str(path).startswith("/") else f"/{path}"
        from ..open_cutover import try_read
        from ..open_financedb import OpenFinanceDbError

        try:
            opened = try_read(text, cleaned)
        except OpenFinanceDbError as exc:
            raise DataError(str(exc), source=src, status=exc.status or 502) from exc
        if opened is not None:
            return opened
        # 待金融库纳入：这条路径公开库还没有对应数据集，临时仍读 fin-data。
        url = f"{self.base_url}{text}"
        try:
            resp = httpx.get(url, params=cleaned or None, timeout=self.timeout)
        except httpx.TimeoutException as exc:
            raise DataError(
                f"timeout after {self.timeout}s: {exc}",
                source=src,
            ) from exc
        except httpx.HTTPError as exc:
            raise DataError(f"unreachable: {exc}", source=src) from exc
        return decode_response(resp, src)

    def post(
        self, path: str, body: dict[str, Any], *, source: str | None = None
    ) -> Any:
        """待金融库纳入：筛选执行仍提交 fin-data。开放库没有这个写接口。"""
        if path != "/api/v1/screen/execute":
            raise DataError("POST endpoint not allowed", source=path)
        try:
            resp = httpx.post(f"{self.base_url}{path}", json=body, timeout=self.timeout)
        except httpx.HTTPError as exc:
            raise DataError(str(exc), source=source or path) from exc
        return decode_response(resp, source or path)
