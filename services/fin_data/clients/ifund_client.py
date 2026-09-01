"""iFund HTTP client used by the fund compatibility routes.

iFund accepts a long-lived PAT only at ``/api/auth/token/exchange``.  The
business APIs use the short-lived JWT returned by that endpoint, so this
client keeps the JWT in-process and refreshes it shortly before expiry.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger("fin-data.ifund")

DEFAULT_BASE_URL = "http://127.0.0.1:8003"
DEFAULT_TIMEOUT = 8.0
DEFAULT_JWT_CACHE_TTL = 24 * 60 * 60
JWT_REFRESH_SKEW = 60.0

_DATE_RE = re.compile(r"^(\d{4})[-/]?(\d{2})[-/]?(\d{2})$")
_QUARTER_RE = re.compile(r"^(\d{4})\s*Q([1-4])$", re.IGNORECASE)


class IfundError(RuntimeError):
    """Raised when iFund cannot serve an authenticated API request."""

    def __init__(
        self,
        reason: str,
        *,
        status_code: int | None = None,
        endpoint: str | None = None,
    ) -> None:
        self.reason = str(reason)
        self.status_code = status_code
        self.endpoint = endpoint
        super().__init__(self.reason)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw in (None, ""):
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("%s 不是有效数字，使用默认值 %.1f", name, default)
        return default
    return value if value > 0 else default


def _jwt_expiry(token: str) -> float | None:
    """Read ``exp`` without verifying the JWT signature.

    Signature verification is the server's job.  The client only needs the
    expiry claim to avoid re-exchanging a still-valid PAT on every request.
    """
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        encoded = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(encoded).decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    try:
        return float(payload.get("exp"))
    except (AttributeError, TypeError, ValueError):
        return None


def _bare_fund_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    if "." in text:
        text = text.split(".", 1)[0]
    for prefix in ("SH", "SZ", "BJ", "OF"):
        if text.startswith(prefix) and len(text) > len(prefix):
            text = text[len(prefix) :]
            break
    return text


def _ifund_quarter(period: Any) -> str | None:
    """Convert a Tushare ``YYYYMMDD`` period to iFund's ``YYYYQn``."""
    text = str(period or "").strip().upper()
    if not text:
        return None
    quarter = _QUARTER_RE.fullmatch(text)
    if quarter:
        return f"{quarter.group(1)}Q{quarter.group(2)}"
    date_match = _DATE_RE.fullmatch(text)
    if not date_match:
        return text
    month = int(date_match.group(2))
    if not 1 <= month <= 12:
        return text
    return f"{date_match.group(1)}Q{(month - 1) // 3 + 1}"


def _rows_from_payload(payload: Any, *, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
        if isinstance(value, dict):
            nested = _rows_from_payload(value, keys=keys)
            if nested:
                return nested
    return []


class IfundClient:
    """Small async client for the authenticated iFund fund APIs."""

    def __init__(
        self,
        base_url: str | None = None,
        pat: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self.base_url = (
            (base_url or os.getenv("IFUND_BASE_URL") or DEFAULT_BASE_URL)
            .strip()
            .rstrip("/")
        )
        self.pat = (pat if pat is not None else os.getenv("IFUND_PAT") or "").strip()
        self.timeout = (
            float(timeout)
            if timeout is not None
            else _env_float("IFUND_TIMEOUT", DEFAULT_TIMEOUT)
        )
        if self.timeout <= 0:
            self.timeout = DEFAULT_TIMEOUT

        self._jwt: str | None = None
        self._jwt_expires_at = 0.0
        self._exchange_lock = asyncio.Lock()

    def _jwt_is_valid(self) -> bool:
        return bool(self._jwt) and time.time() < self._jwt_expires_at

    def _cache_jwt(self, token: str) -> None:
        expiry = _jwt_expiry(token)
        if expiry is None:
            expiry = time.time() + DEFAULT_JWT_CACHE_TTL
        self._jwt = token
        self._jwt_expires_at = expiry - JWT_REFRESH_SKEW

    async def _exchange_pat(self) -> str:
        if not self.pat:
            raise IfundError("IFUND_PAT 未配置", endpoint="/api/auth/token/exchange")

        async with self._exchange_lock:
            if self._jwt_is_valid():
                return self._jwt  # type: ignore[return-value]

            endpoint = "/api/auth/token/exchange"
            url = f"{self.base_url}{endpoint}"
            try:
                async with httpx.AsyncClient(
                    timeout=self.timeout,
                    follow_redirects=True,
                ) as client:
                    response = await client.post(
                        url,
                        headers={"Authorization": f"Bearer {self.pat}"},
                    )
            except (httpx.TimeoutException, TimeoutError) as exc:
                raise IfundError(
                    f"iFund PAT 交换超时（{self.timeout:g}s）: {exc}",
                    endpoint=endpoint,
                ) from exc
            except httpx.HTTPError as exc:
                raise IfundError(
                    f"iFund PAT 交换网络错误: {exc}", endpoint=endpoint
                ) from exc
            except Exception as exc:
                raise IfundError(
                    f"iFund PAT 交换失败: {type(exc).__name__}: {exc}",
                    endpoint=endpoint,
                ) from exc

            payload = self._decode_response(response, endpoint)
            token = ""
            if isinstance(payload, dict):
                token = str(
                    payload.get("access_token") or payload.get("token") or ""
                ).strip()
            if not token:
                raise IfundError("iFund PAT 交换未返回 access_token", endpoint=endpoint)
            self._cache_jwt(token)
            return token

    @staticmethod
    def _response_detail(response: httpx.Response) -> str:
        try:
            payload = response.json()
        except (ValueError, json.JSONDecodeError):
            return response.text[:200]
        if isinstance(payload, dict):
            detail = (
                payload.get("detail") or payload.get("message") or payload.get("error")
            )
            if detail:
                return str(detail)[:200]
        return str(payload)[:200]

    @classmethod
    def _decode_response(cls, response: httpx.Response, endpoint: str) -> Any:
        if response.status_code >= 400:
            if response.status_code == 401:
                reason = "iFund 认证失败"
            else:
                reason = f"iFund HTTP {response.status_code}"
            detail = cls._response_detail(response)
            if detail:
                reason += f": {detail}"
            raise IfundError(
                reason, status_code=response.status_code, endpoint=endpoint
            )
        try:
            return response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise IfundError(
                f"iFund 返回不是有效 JSON: {exc}", endpoint=endpoint
            ) from exc

    async def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        token = await self._exchange_pat()
        endpoint = path if path.startswith("/") else f"/{path}"
        url = f"{self.base_url}{endpoint}"
        cleaned = {
            key: value
            for key, value in (params or {}).items()
            if value is not None and value != ""
        }
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=True,
            ) as client:
                response = await client.get(
                    url,
                    params=cleaned or None,
                    headers={"Authorization": f"Bearer {token}"},
                )
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise IfundError(
                f"iFund 请求超时（{self.timeout:g}s）: {exc}",
                endpoint=endpoint,
            ) from exc
        except httpx.HTTPError as exc:
            raise IfundError(f"iFund 请求网络错误: {exc}", endpoint=endpoint) from exc
        except Exception as exc:
            raise IfundError(
                f"iFund 请求失败: {type(exc).__name__}: {exc}",
                endpoint=endpoint,
            ) from exc

        try:
            return self._decode_response(response, endpoint)
        except IfundError as exc:
            if exc.status_code == 401:
                self._jwt = None
                self._jwt_expires_at = 0.0
            raise

    async def get_fund_list(
        self,
        ts_code: str | None = None,
        name: str | None = None,
        limit: int = 20,
        page: int = 1,
    ) -> list[dict[str, Any]]:
        """Return iFund fund rows, optionally filtered by code/name.

        The deployed iFund router uses ``keyword``/``name_contains`` and
        ``skip``; the public method keeps the fin-data-facing ``ts_code`` and
        ``page`` vocabulary and translates it here.
        """
        limit = max(1, int(limit))
        page = max(1, int(page))
        params: dict[str, Any] = {
            "limit": limit,
            "skip": (page - 1) * limit,
        }
        if ts_code:
            params["keyword"] = _bare_fund_code(ts_code)
        if name:
            params["name_contains"] = name

        payload = await self._get_json("/api/fund/list", params)
        rows = _rows_from_payload(payload, keys=("items", "records", "data", "results"))
        if ts_code:
            wanted = {
                _bare_fund_code(value)
                for value in str(ts_code).split(",")
                if value.strip()
            }
            rows = [
                row
                for row in rows
                if _bare_fund_code(
                    row.get("ts_code") or row.get("code") or row.get("fund_code")
                )
                in wanted
            ]
        if name:
            needle = name.strip().casefold()
            rows = [
                row
                for row in rows
                if needle
                in str(row.get("name") or row.get("fund_name") or "").casefold()
            ]
        return rows

    async def get_fund_detail(self, code: str) -> dict[str, Any]:
        """Return one iFund detail object."""
        raw_code = quote(_bare_fund_code(code), safe="")
        payload = await self._get_json(f"/api/fund/{raw_code}")
        if not isinstance(payload, dict):
            raise IfundError(
                "iFund 基金详情响应不是对象", endpoint=f"/api/fund/{raw_code}"
            )
        return payload

    async def get_fund_holdings(
        self,
        code: str,
        period: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return one fund's holdings, optionally constrained to a quarter."""
        raw_code = quote(_bare_fund_code(code), safe="")
        params = {"quarter": _ifund_quarter(period)} if period else None
        payload = await self._get_json(f"/api/fund/{raw_code}/holdings", params)
        return _rows_from_payload(
            payload, keys=("holdings", "items", "records", "data")
        )


__all__ = ["IfundClient", "IfundError"]
