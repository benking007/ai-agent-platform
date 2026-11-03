"""Request-local resource reuse on top of the existing read-only HTTP loader.

The counters measure internal fin-data HTTP requests, not provider RPCs: child
routes may themselves hit a mirror/cache or fan out.  No model calls occur here.
"""
from __future__ import annotations

import asyncio
import copy
import json
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable


async def _fetch_json(path: str, params: dict[str, Any] | None = None) -> Any:
    # Keep router registration independent from the optional dossier family's
    # scientific/analytics imports.  Runtime reads share its pool and flight map.
    from composite_routes._fetchers import fetch_json as shared_fetch

    return await shared_fetch(path, params)


@dataclass
class LoadUsage:
    internal_http_requests: int = 0
    reused_requests: int = 0
    failed_requests: int = 0
    resource_cache_hits: int = 0
    resource_cache_misses: int = 0
    resource_cache_shared: int = 0
    _store: Any = field(default=None, repr=False)
    _clock: Callable[[], float] = field(default_factory=lambda: time.time, repr=False)
    _tasks: dict[str, asyncio.Task] = field(default_factory=dict, repr=False)

    def as_dict(self) -> dict[str, int]:
        return {
            "internal_http_requests": self.internal_http_requests,
            "reused_requests": self.reused_requests,
            "failed_requests": self.failed_requests,
            "resource_cache_hits": self.resource_cache_hits,
            "resource_cache_misses": self.resource_cache_misses,
            "resource_cache_shared": self.resource_cache_shared,
        }


_scope: ContextVar[LoadUsage | None] = ContextVar("product_analysis_loads", default=None)


@asynccontextmanager
async def request_scope(*, resource_store=None, clock=None) -> AsyncIterator[LoadUsage]:
    """Share completed and in-flight resources only within one research request."""
    # Resource pruning and module pruning must use the same clock, including
    # simulations/replays that inject a clock into the public Service.
    usage = LoadUsage(_store=resource_store, _clock=clock or time.time)
    token = _scope.set(usage)
    try:
        yield usage
    finally:
        _scope.reset(token)
        # A module deadline must not leave request-owned work running forever.
        tasks = list(usage._tasks.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


# A short-lived valuation module must not refetch slow-changing EPS forecasts
# on every price refresh.  This is an explicit public-fact allowlist, never a
# blanket cache of arbitrary authenticated/tenant endpoints.
_RESOURCE_TTL = {"/api/v1/aspd/eps-forecast": 6 * 3600}


async def _load(path: str, params: dict[str, Any], usage: LoadUsage) -> Any:
    async def invoke():
        usage.internal_http_requests += 1
        try:
            return await _fetch_json(path, params)
        except Exception:
            usage.failed_requests += 1
            raise

    ttl = _RESOURCE_TTL.get(path)
    if ttl is None or usage._store is None:
        return await invoke()
    from .store import digest

    store = usage._store
    key = "resource:" + digest(["atomic-public-v1", path, params])
    deadline = asyncio.get_running_loop().time() + 8
    owner = None
    shared = False
    while owner is None:
        cached = store.resource(key)
        if cached is not None and cached["expires_at"] > usage._clock():
            usage.resource_cache_hits += 1
            return cached["payload"]
        owner = store.acquire(key, now=usage._clock(), seconds=15)
        if owner is None:
            if not shared:
                usage.resource_cache_shared += 1
                shared = True
            if asyncio.get_running_loop().time() >= deadline:
                return {"error": "resource_refresh_busy"}
            await asyncio.sleep(0.025)
    usage.resource_cache_misses += 1
    try:
        try:
            payload = await invoke()
            valid = isinstance(payload, (dict, list)) and not (
                isinstance(payload, dict) and (payload.get("error") or payload.get("success") is False)
            )
            if not valid:
                payload = {"error": "atomic_resource_unavailable"}
        except Exception:
            payload, valid = {"error": "atomic_resource_unavailable"}, False
        # An honest empty page remains empty, but gets a short retry window so
        # a transient hollow response cannot freeze predictions for six hours.
        populated = (valid and isinstance(payload, dict)
                     and isinstance(payload.get("records"), list) and bool(payload["records"]))
        store.put_resource(key, payload, now=usage._clock(), ttl=ttl if populated else 30, owner=owner)
        return payload
    except asyncio.CancelledError:
        # An optional-source deadline can finish a partial package while this
        # request-owned resource is still running. Keep a short interruption
        # marker so the next 15s price refresh cannot immediately stampede the
        # same slow endpoint. It is never treated as an empty factual result.
        usage.failed_requests += 1
        store.put_resource(key, {"error": "resource_request_interrupted"},
                           now=usage._clock(), ttl=30, owner=owner)
        raise
    finally:
        store.release(key, owner)


async def fetch_json(path: str, params: dict[str, Any] | None = None) -> Any:
    """GET an atomic route, reusing identical resources and isolating mutations."""
    usage = _scope.get()
    if usage is None:
        return await _fetch_json(path, params)
    params = dict(params or {})
    key = json.dumps([path, params], sort_keys=True, separators=(",", ":"))
    task = usage._tasks.get(key)
    if task is None:
        task = asyncio.create_task(_load(path, params, usage))
        usage._tasks[key] = task
    else:
        usage.reused_requests += 1
    # Cancellation of one module must not cancel another module's resource.
    return copy.deepcopy(await asyncio.shield(task))
