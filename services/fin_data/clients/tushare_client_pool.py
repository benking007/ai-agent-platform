#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tushare client pool — thread-safe singleton + TTL cache + token-bucket
rate limiter for the fin-data Tushare wrapper skills.

Design notes
------------
* Module-level singleton: one TushareAPI per process. Construction is lazy
  and locked, so concurrent FastAPI handlers can call `call(...)` without
  racing the first init.
* TTL cache keyed by `(api_name, sorted-kwargs)`. Per-API TTL via
  ``_TTL_BY_API``; everything else falls back to ``DEFAULT_TTL_S`` (30 min).
  Static lists (``*_basic``) get 24 h since they only change at most once
  per day.
* Token-bucket rate limit (default 100 req/min, override via
  ``TUSHARE_RATE_PER_MIN`` env). On exhaustion we raise instead of blocking
  so an IM caller gets a fast "稍后再试" rather than a 30 s hang.
* All call failures (token missing, package missing, unknown api,
  underlying tushare error, rate limit) surface as
  :class:`TushareSkillUnavailable` so route handlers can return one
  consistent 503-ish JSON shape.

Caches and the bucket are reset by :func:`reset_for_test` for unit tests.
"""

from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Optional


class TushareSkillUnavailable(RuntimeError):
    """Raised when the Tushare client / pool cannot serve a request.

    Reasons include: token missing, tushare package missing, unknown API
    name, underlying tushare RPC failure, or rate-limit exhaustion.
    """


# ---------------------------------------------------------------------------
# Per-API TTLs (seconds). Anything not listed uses DEFAULT_TTL_S.
# ---------------------------------------------------------------------------
DEFAULT_TTL_S = 30 * 60

# Static-ish reference lists that only change at most once per trading day.
_TTL_LONG = 24 * 3600
# Realtime quotes — keep stale data out of the LLM's mouth.
_TTL_REALTIME = 5

_TTL_BY_API: dict[str, int] = {
    # ETF — note: several "ETF" data points share APIs with the fund/stock
    # families (fund_daily covers ETF & open-end funds; stk_mins covers
    # stocks & ETFs; fund_adj covers fund-family adjustment factors).
    "etf_basic": _TTL_LONG,
    "etf_index": _TTL_LONG,
    "rt_etf_k": _TTL_REALTIME,
    # Public funds
    "fund_basic": _TTL_LONG,
    "fund_company": _TTL_LONG,
    "fund_manager": _TTL_LONG,
    # Spot gold
    "sge_basic": _TTL_LONG,
    # FX
    "fx_obasic": _TTL_LONG,
    # A-share static reference
    "stock_basic": _TTL_LONG,
    "namechange": _TTL_LONG,
    "trade_cal": _TTL_LONG,
    "stock_company": _TTL_LONG,
    "stk_managers": _TTL_LONG,
}


def _strip_token(v: str) -> str:
    v = (v or "").strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        v = v[1:-1].strip()
    return v


def _read_env_file_token(env_path: Path) -> str:
    if not env_path.is_file():
        return ""
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        if key.strip() != "TUSHARE_TOKEN":
            continue
        return _strip_token(raw)
    return ""


def _read_env_token() -> str:
    """Resolve TUSHARE_TOKEN: project .env wins over inherited env.

    Agent/CLI shells often inherit a stale TUSHARE_TOKEN that shadows
    ``services/fin_data/.env``. systemd EnvironmentFile already injects
    that file, so preferring it keeps service and CLI on the same key.
    """
    secret_file = os.environ.get("FIN_DATA_TUSHARE_TOKEN_FILE") or os.environ.get("TUSHARE_TOKEN_FILE")
    if secret_file:
        import re
        try:
            path = Path(secret_file)
            if path.stat().st_size > 4096:
                raise ValueError("provider secret file too large")
            value = path.read_text(encoding="utf-8").strip()
            if not re.fullmatch(r"[a-fA-F0-9]{40,80}", value):
                raise ValueError("provider secret file must contain one plain token")
            return value
        except (OSError, ValueError) as exc:
            raise TushareSkillUnavailable("Configured Tushare secret file is unavailable or invalid") from exc
    env_path = Path(__file__).resolve().parent.parent / ".env"
    token = _read_env_file_token(env_path)
    if token:
        return token
    return _strip_token(os.environ.get("TUSHARE_TOKEN") or "")


class _TokenBucket:
    """Thread-safe leaky-bucket. Fractional-token aware so a 100/min limit
    truly averages 100/min instead of bursting at multiples of 60."""

    def __init__(self, rate_per_min: int):
        self.cap = float(max(1, rate_per_min))
        self.tokens = self.cap
        self.refill_per_s = self.cap / 60.0
        self.last = time.monotonic()
        self._lock = threading.Lock()

    def take(self, n: float = 1.0) -> bool:
        with self._lock:
            now = time.monotonic()
            self.tokens = min(self.cap, self.tokens + (now - self.last) * self.refill_per_s)
            self.last = now
            if self.tokens >= n:
                self.tokens -= n
                return True
            return False


class _TushareClientPool:
    def __init__(self, *, rate_per_min: Optional[int] = None, cache_capacity: int = 256):
        self._client: Any = None
        self._client_lock = threading.Lock()
        self._cache: "OrderedDict[tuple[str, tuple], tuple[float, Any]]" = OrderedDict()
        self._cache_lock = threading.Lock()
        self._inflight: dict[tuple[str, tuple], Future] = {}
        self._cache_cap = cache_capacity
        rate = rate_per_min if rate_per_min is not None else int(os.getenv("TUSHARE_RATE_PER_MIN", "100"))
        self._bucket = _TokenBucket(rate)

    # -- client construction -------------------------------------------------

    def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        with self._client_lock:
            if self._client is not None:
                return self._client
            self._client = self._init_client()
            return self._client

    def _init_client(self) -> Any:  # split out so tests can monkeypatch.
        token = _read_env_token()
        if not token:
            raise TushareSkillUnavailable(
                "TUSHARE_TOKEN not set; configure in env or fin-data/.env"
            )
        try:
            import tushare as ts  # type: ignore
        except ImportError as e:
            raise TushareSkillUnavailable(
                "tushare package not installed; pip install tushare"
            ) from e
        # tushare.pro_api() with no arg prefers os.environ over set_token file.
        os.environ["TUSHARE_TOKEN"] = token
        ts.set_token(token)
        return ts.pro_api(token)

    # -- public API ----------------------------------------------------------

    def call(self, api_name: str, *, ttl: Optional[int] = None, **kwargs) -> Any:
        """Invoke ``client.<api_name>(**kwargs)`` with cache + rate limit.

        ``ttl`` lets the caller override the per-API default — e.g. a
        route serving "today's daily quote" can pass a shorter TTL during
        trading hours. A non-positive TTL bypasses the cache entirely; this
        is required for mutating APIs such as ``p_save`` / ``p_delete`` and
        also permits their JSON parameters to contain unhashable lists/dicts.
        """
        ttl_s = ttl if ttl is not None else _TTL_BY_API.get(api_name, DEFAULT_TTL_S)

        if ttl_s <= 0:
            # Mutations must execute independently, even when concurrent.
            return self._call_upstream(api_name, **kwargs)
        cache_key = (api_name, tuple(sorted(kwargs.items())))
        # Check cache and elect one owner atomically; wait without holding locks.
        with self._cache_lock:
            hit = self._cache.get(cache_key)
            if hit is not None:
                expire_ts, value = hit
                if expire_ts > time.monotonic():
                    self._cache.move_to_end(cache_key)
                    return value
                del self._cache[cache_key]
            flight = self._inflight.get(cache_key)
            owner = flight is None
            if owner:
                flight = self._inflight[cache_key] = Future()
        assert flight is not None
        if not owner:
            return flight.result()
        try:
            result = self._call_upstream(api_name, **kwargs)
            with self._cache_lock:
                self._cache[cache_key] = (time.monotonic() + ttl_s, result)
                self._cache.move_to_end(cache_key)
                while len(self._cache) > self._cache_cap:
                    self._cache.popitem(last=False)
                flight.set_result(result)
                del self._inflight[cache_key]
            return result
        except BaseException as exc:
            # Publish cancellations and failures from init/rate-limit/RPC alike.
            with self._cache_lock:
                flight.set_exception(exc)
                del self._inflight[cache_key]
            raise

    def _call_upstream(self, api_name: str, **kwargs) -> Any:
        # Rate-limit guard. Failure is fast: don't queue, let the caller retry.
        if not self._bucket.take():
            raise TushareSkillUnavailable(
                "tushare rate limit exceeded; retry shortly"
            )

        client = self._ensure_client()
        method = getattr(client, api_name, None)
        if not callable(method):
            raise TushareSkillUnavailable(f"unknown tushare api: {api_name}")
        try:
            result = method(**kwargs)
        except Exception as e:  # noqa: BLE001 — re-wrap so callers see one type
            msg = str(e)
            # Tushare 对"接口未在 pro 白名单/未上线"与"接口名拼写错误"都返回同一句
            # "请指定正确的接口名"，无法从错误文本区分。对已在文档登记、但当前 token
            # 不可达的接口（如 fund_sales_ratio / fund_sales_vol，属"基金销售行业数据"
            # 类别，Tushare 文档标注"陆续上线中"），统一改写为"未开放/无权限"，避免误导
            # 为"接口名写错了"。真正无权限(抱歉，您没有接口...)与限频(频率超限)仍保留原样。
            if "请指定正确的接口名" in msg:
                raise TushareSkillUnavailable(
                    f"tushare 接口 {api_name} 未开放或无访问权限"
                    "（该接口未在 Tushare Pro 上线，或当前 token 积分/权限不足）"
                ) from e
            raise TushareSkillUnavailable(
                f"tushare call failed: {api_name}: {msg}"
            ) from e

        return result

    def health(self) -> dict:
        """Cheap probe: token loaded + a low-cost API responds."""
        try:
            df = self.call(
                "stock_basic",
                ttl=60,
                list_status="L",
                fields="ts_code,name",
            )
            count = len(df) if hasattr(df, "__len__") else 0
            return {"ok": True, "stock_count": count}
        except TushareSkillUnavailable as e:
            return {"ok": False, "error": str(e)}

    def cache_stats(self) -> dict:
        with self._cache_lock:
            return {
                "size": len(self._cache),
                "capacity": self._cache_cap,
                "keys": [k[0] for k in list(self._cache.keys())[-16:]],
            }


# ---------------------------------------------------------------------------
# Module singleton + thin functional facade.
# ---------------------------------------------------------------------------
_pool = _TushareClientPool()


def call(api_name: str, *, ttl: Optional[int] = None, **kwargs) -> Any:
    return _pool.call(api_name, ttl=ttl, **kwargs)


def health() -> dict:
    return _pool.health()


def cache_stats() -> dict:
    return _pool.cache_stats()


def reset_for_test() -> None:
    """Replace the singleton with a fresh pool. Test-only."""
    global _pool
    _pool = _TushareClientPool()


def _set_pool_for_test(pool: _TushareClientPool) -> None:
    """Inject a custom pool (e.g. with a fake tushare client). Test-only."""
    global _pool
    _pool = pool
