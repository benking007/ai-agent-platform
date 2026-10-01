"""Composite routes 共享：并发拉子接口 + 字段级降级 + 统一 _meta 构造。

设计：
  - 每个 dossier 字段由一个 async fetch_<field>(client, **args) → dict 返回
  - gather_fields() 并发跑所有指定字段，asyncio.wait_for 单字段 timeout
  - 任一字段失败包成 {error, source, status_code?, latency_ms}，整个 dossier 仍 200
  - 内部走 httpx.AsyncClient localhost:8000，复用 fin-data 已有 cache + token 注入
    不直接 import 路由函数（避免重构既有 route + Query 参数解析）

不在 composite 层加 cache。各子接口已有自己的 TTL（quote 5s / daily_basic 30min /
research 30min / f10 24h），命中后 0 边际成本。
"""

from __future__ import annotations

import asyncio
import os
import logging
import time
from typing import Any, Awaitable, Callable

import httpx

log = logging.getLogger("fin-data.composite")

# fin-data 自身 base url（dossier 内部反查自己）。NOTE: 端点都在同一进程，
# 但走 HTTP 而不是函数直调——保留各路由的 Query 解析/校验/cache 全套行为，
# 也避免循环 import。
INTERNAL_BASE = os.getenv("FIN_DATA_INTERNAL_BASE_URL", "http://127.0.0.1:8000")

# 单字段默认 timeout（秒）。慢的字段如 f10/mootdx 可单独覆盖。
DEFAULT_FIELD_TIMEOUT = 6.0

# httpx 客户端模块级单例，复用连接池。
_client_lock = asyncio.Lock()
_client: httpx.AsyncClient | None = None


async def get_client() -> httpx.AsyncClient:
    """模块级 httpx.AsyncClient，进程生命周期内复用连接池。"""
    global _client
    if _client is None:
        async with _client_lock:
            if _client is None:
                _client = httpx.AsyncClient(
                    base_url=INTERNAL_BASE,
                    timeout=httpx.Timeout(10.0, connect=3.0),
                    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                )
    return _client


async def close_client() -> None:
    """app shutdown hook 调用。"""
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


# ─── 通用 GET helper ────────────────────────────────────────────────────────


# In-flight 去重：dossier 内 N 个字段恰好打同一 (path, params) 时合并成 1 次实际 HTTP。
# 合并 hk/us dossier 的 quote + quote_5d 重复请求，减少上游调用和本地节流冲突。
# hk_daily 以 0.3s 间隔连续 6 次成功，us_daily 支持按日 offset 分页；
# 旧“二者均为 1 次/分钟硬限频”的假设不成立。（2026-09-30 实测更新）
# 完成的 future 立刻从字典里 pop，不充当 cache（cache 由各子接口自身的 TTL 负责）。
_inflight_lock = asyncio.Lock()
_inflight: dict[tuple[str, frozenset], asyncio.Future] = {}


def _internal_auth_headers() -> dict[str, str]:
    """Present the service token on in-process HTTP calls.

    Direct loopback can still skip auth when bypass is left on. Sending the
    token keeps dossier self-calls working when
    ``FIN_DATA_ALLOW_LOCALHOST_BYPASS=0``.
    """
    try:
        from app.http_security import FIN_DATA_TOKEN, _HEADER_NAME
    except ImportError:
        return {}
    token = (FIN_DATA_TOKEN or "").strip()
    if not token:
        return {}
    return {_HEADER_NAME: token}


async def fetch_json(path: str, params: dict[str, Any] | None = None) -> Any:
    """GET fin-data 自己的 endpoint，返回 JSON。失败抛 httpx 异常或返回 503 body。

    并发同请求合并：同一进程内、同一时刻打 (path, params) 完全相同的请求，
    第二个起会 await 第一个的 future，共享结果。

    不在这层 catch — 让 caller (字段 fetcher) 自己决定降级 schema。
    """
    params = params or {}
    key = (path, frozenset(params.items()))

    async with _inflight_lock:
        if key in _inflight:
            fut = _inflight[key]
            is_owner = False
        else:
            fut = asyncio.get_running_loop().create_future()
            _inflight[key] = fut
            is_owner = True

    if not is_owner:
        return await fut

    try:
        client = await get_client()
        r = await client.get(path, params=params, headers=_internal_auth_headers())
        r.raise_for_status()
        result = r.json()
        if not fut.done():
            fut.set_result(result)
        return result
    except asyncio.CancelledError:
        if not fut.done():
            fut.set_exception(TimeoutError("in-flight owner cancelled"))
            try:
                fut.exception()
            except Exception:
                pass
        raise
    except Exception as e:  # noqa: BLE001
        if not fut.done():
            fut.set_exception(e)
            # Owner callers raise directly; consume the future exception so the
            # event loop does not log "Future exception was never retrieved"
            # when there were no duplicate waiters.
            try:
                fut.exception()
            except Exception:
                pass
        raise
    finally:
        async with _inflight_lock:
            _inflight.pop(key, None)


# ─── 并发 + 降级框架 ────────────────────────────────────────────────────────


def wrap_failure(field: str, source: str, err: Exception, latency_ms: float) -> dict[str, Any]:
    """字段级降级 schema：caller 看到 error 就知道这个字段不可用，但 dossier 整体仍 OK。"""
    status_code: int | None = None
    if isinstance(err, httpx.HTTPStatusError):
        status_code = err.response.status_code
    return {
        "error": str(err)[:300],
        "source": source,
        "status_code": status_code,
        "latency_ms": round(latency_ms, 1),
    }


async def gather_fields(
    fields: dict[str, tuple[Callable[..., Awaitable[Any]], str]],
    timeout: float = DEFAULT_FIELD_TIMEOUT,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """并发跑多个字段 fetcher，返回 (results, _meta)。

    fields: {field_name: (fetcher_async_fn, source_label)}
    每个 fetcher 必须是无参 async callable（用 functools.partial 提前绑定 args）。

    返回 (results, meta)：
      results[field] = fetcher 返回值 OR wrap_failure(...)
      meta = {generated_at, total_latency_ms, sources: [...], failed_fields: [...]}
    """
    start = time.time()

    async def _one(field: str, fn: Callable[..., Awaitable[Any]], source: str) -> tuple[str, Any, str, float]:
        t0 = time.time()
        try:
            result = await asyncio.wait_for(fn(), timeout=timeout)
            return field, result, source, (time.time() - t0) * 1000
        except asyncio.TimeoutError:
            return field, wrap_failure(field, source, TimeoutError(f"timeout {timeout}s"), (time.time() - t0) * 1000), source, (time.time() - t0) * 1000
        except Exception as e:  # noqa: BLE001
            log.warning("composite.gather.field_fail field=%s source=%s err=%s", field, source, e)
            return field, wrap_failure(field, source, e, (time.time() - t0) * 1000), source, (time.time() - t0) * 1000

    tasks = [_one(f, fn, src) for f, (fn, src) in fields.items()]
    done = await asyncio.gather(*tasks)

    results: dict[str, Any] = {}
    sources_meta: list[dict[str, Any]] = []
    failed: list[str] = []
    for field, value, source, lat in done:
        results[field] = value
        is_fail = isinstance(value, dict) and "error" in value and "source" in value
        sources_meta.append({
            "field": field,
            "source": source,
            "latency_ms": round(lat, 1),
            "status": "fail" if is_fail else "ok",
        })
        if is_fail:
            failed.append(field)

    meta = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total_latency_ms": round((time.time() - start) * 1000, 1),
        "sources": sources_meta,
        "failed_fields": failed,
    }
    return results, meta
