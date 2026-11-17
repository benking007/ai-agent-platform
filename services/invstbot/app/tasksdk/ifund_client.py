# -*- coding: utf-8 -*-
"""iFund HTTP 客户端（本机 :8003）。

BaseURL：``MYFUND_IFUND_BASE``，缺省 ``http://127.0.0.1:8003``。
Token：``MYFUND_IFUND_TOKEN``（JWT 或 ``ifd_`` PAT）。无 token 时仍可调
``/api/health`` 等免鉴权端点；业务端点 401 归一为 DataError。
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from .errors import DataError
from .fin_data_client import decode_response

DEFAULT_BASE = "http://127.0.0.1:8003"
DEFAULT_TIMEOUT = 8.0


def resolve_ifund_base(explicit: str | None = None) -> str:
    if explicit:
        return explicit.rstrip("/")
    val = (os.getenv("MYFUND_IFUND_BASE") or "").strip()
    return (val or DEFAULT_BASE).rstrip("/")


class IfundClient:
    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.base_url = resolve_ifund_base(base_url)
        self.token = (
            token if token is not None else os.getenv("MYFUND_IFUND_TOKEN") or ""
        ).strip()
        self.timeout = timeout
        self._jwt: str | None = None

    def _headers(self) -> dict[str, str]:
        bearer = self._jwt or self.token
        if bearer:
            return {"Authorization": f"Bearer {bearer}"}
        return {}

    def _exchange_pat(self) -> None:
        """``ifd_`` PAT → 短期 JWT（``POST /api/auth/token/exchange``）。"""
        if self._jwt or not self.token.startswith("ifd_"):
            return
        url = f"{self.base_url}/api/auth/token/exchange"
        src = "/api/auth/token/exchange"
        try:
            resp = httpx.post(
                url,
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=self.timeout,
            )
        except httpx.TimeoutException as exc:
            raise DataError(
                f"timeout after {self.timeout}s: {exc}", source=src
            ) from exc
        except httpx.HTTPError as exc:
            raise DataError(f"unreachable: {exc}", source=src) from exc
        payload = decode_response(resp, src)
        jwt = ""
        if isinstance(payload, dict):
            jwt = str(payload.get("access_token") or payload.get("token") or "").strip()
        if not jwt:
            raise DataError("PAT exchange returned no access_token", source=src)
        self._jwt = jwt

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        source: str | None = None,
        json_body: Any = None,
    ) -> Any:
        if self.token.startswith("ifd_") and not self._jwt:
            self._exchange_pat()
        url = f"{self.base_url}{path if path.startswith('/') else '/' + path}"
        src = source or path
        cleaned = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            resp = httpx.request(
                method.upper(),
                url,
                params=cleaned or None,
                json=json_body,
                headers=self._headers(),
                timeout=self.timeout,
            )
        except httpx.TimeoutException as exc:
            raise DataError(
                f"timeout after {self.timeout}s: {exc}", source=src
            ) from exc
        except httpx.HTTPError as exc:
            raise DataError(f"unreachable: {exc}", source=src) from exc
        return decode_response(resp, src)

    def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        source: str | None = None,
    ) -> Any:
        return self.request("GET", path, params, source=source)

    def health(self) -> Any:
        """GET /api/health — 免鉴权。"""
        return self.get("/api/health", source="/api/health")

    def list_funds(self, skip: int = 0, limit: int = 10, **extra: Any) -> Any:
        """GET /api/fund/list — 需 JWT。"""
        params = {"skip": skip, "limit": limit, **extra}
        return self.get("/api/fund/list", params, source="/api/fund/list")

    def detail(self, code: str) -> Any:
        """GET /api/fund/{code} — 需 JWT。"""
        path = f"/api/fund/{code}"
        return self.get(path, source=path)

    def nav(self, code: str, limit: int = 8) -> Any:
        """GET /api/fund/{code}/nav — 需 JWT。返回累计净值序列。"""
        path = f"/api/fund/{code}/nav"
        return self.get(path, {"limit": limit}, source=path)

    def holdings(self, code: str, **extra: Any) -> Any:
        """GET /api/fund/{code}/holdings — 需 JWT。"""
        path = f"/api/fund/{code}/holdings"
        return self.get(path, extra or None, source=path)
