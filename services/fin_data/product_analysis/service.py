"""Plan facts before acquisition; cache modules rather than expensive whole pages.

No LLM or OnePage interpretation is called.  A snapshot binds exact generations;
different modules retain their own observation/report dates, never a fake common
as-of date.  Lazy section reads derive a new snapshot without altering the old.
"""
from __future__ import annotations

import asyncio
import copy
import inspect
import time
import uuid
from contextlib import asynccontextmanager

from .loader import request_scope
from .store import Store, digest, dumps

SCHEMA_VERSION = "product-analysis-v1"
MODULES = ("quote", "fundamentals", "valuation", "events", "ownership", "technicals", "specialty")
FOCUS = {
    "overview": ("quote", "fundamentals", "valuation", "events", "specialty"),
    "fundamental": ("quote", "fundamentals", "valuation", "ownership", "events"),
    "trading": ("quote", "technicals", "events", "specialty"),
    "risk": ("quote", "fundamentals", "events", "ownership", "specialty"),
}
TTL = {"quote": 15, "fundamentals": 21600, "valuation": 15, "events": 300,
       "ownership": 21600, "technicals": 300, "specialty": 300}
FAILURE_TTL = 30
PARTIAL_TTL = 60
SUBJECT_FIELDS = ("id", "symbol", "market", "exchange", "asset_type", "currency")


class SnapshotNotFound(LookupError):
    pass


async def _call(fn, *args, **kwargs):
    if inspect.iscoroutinefunction(fn):
        return await fn(*args, **kwargs)
    result = await asyncio.to_thread(fn, *args, **kwargs)
    return await result if inspect.isawaitable(result) else result


def module_key(subject, name):
    # The display name is not identity.  A/HK/US codes cannot share a cache row.
    return digest([SCHEMA_VERSION, {k: subject.get(k) for k in SUBJECT_FIELDS}, name, {}])


def _failure(reason):
    return {"status": "error", "as_of": None, "metrics": [], "items": [],
            "missing": [reason], "limitations": ["No values were inferred or zero-filled."]}


def _normalise(payload):
    if not isinstance(payload, dict) or payload.get("status") not in {
        "ok", "partial", "unavailable", "unsupported", "error"
    }:
        return _failure("invalid_module_contract")
    out = copy.deepcopy(payload)
    for name in ("metrics", "items", "missing", "limitations"):
        if not isinstance(out.get(name, []), list):
            return _failure("invalid_module_contract")
        out.setdefault(name, [])
    out.setdefault("as_of", None)
    if out["status"] == "ok" and out["missing"]:
        out["status"] = "partial"
    try:
        dumps(out)
    except (ValueError, TypeError):
        return _failure("invalid_module_json")
    return out


async def _gather_settled(*awaitables):
    """Keep the owning request scope alive until shared module work settles."""
    group = asyncio.gather(*awaitables)
    try:
        return await asyncio.shield(group)
    except asyncio.CancelledError:
        # Disconnecting the owner must not cancel resources active waiters use.
        # Each module still has its own deadline; this is a bounded wait.
        try:
            await asyncio.shield(group)
        finally:
            raise


class Service:
    def __init__(self, store=None, *, resolver=None, module_loader=None, clock=None,
                 module_timeout=8.0, resolution_timeout=8.0):
        self.store = store or Store()
        self.resolver, self.module_loader = resolver, module_loader
        self.clock = clock or time.time
        self.module_timeout, self.resolution_timeout = module_timeout, resolution_timeout
        self._flights = {}

    def _functions(self):
        if self.resolver is not None and self.module_loader is not None:
            return self.resolver, self.module_loader
        from . import facts
        return self.resolver or facts.resolve_subject, self.module_loader or facts.load_module

    def _fresh(self, entry):
        return entry is not None and entry["expires_at"] > self.clock()

    async def _module(self, subject, name):
        key = module_key(subject, name)
        cached = self.store.module(key)
        if self._fresh(cached):
            return cached["payload"], "hit"
        loop_key = (asyncio.get_running_loop(), key)
        flight = self._flights.get(loop_key)
        if flight is not None:
            payload, _ = await asyncio.shield(flight)
            return copy.deepcopy(payload), "shared"
        flight = asyncio.create_task(self._load(subject, name, key))
        self._flights[loop_key] = flight
        try:
            payload, source = await asyncio.shield(flight)
            return copy.deepcopy(payload), source
        except asyncio.CancelledError:
            try:
                await asyncio.shield(flight)
            finally:
                raise
        finally:
            if flight.done():
                self._flights.pop(loop_key, None)
            else:
                flight.add_done_callback(lambda _: self._flights.pop(loop_key, None))

    async def _load(self, subject, name, key):
        # A short DB lease prevents parallel workers acquiring the same public
        # module.  Waiters read the winner's cache; a crashed worker expires.
        deadline = asyncio.get_running_loop().time() + self.module_timeout + 1
        owner = None
        while owner is None:
            entry = self.store.module(key)
            if self._fresh(entry):
                return entry["payload"], "shared"
            owner = self.store.acquire(key, now=self.clock(), seconds=self.module_timeout + 5)
            if owner is None:
                if asyncio.get_running_loop().time() >= deadline:
                    result = _failure("module_refresh_busy")
                    return self._generation(result, ttl=0), "shared"
                await asyncio.sleep(0.025)
        try:
            _, load_module = self._functions()
            try:
                result = await asyncio.wait_for(_call(load_module, subject, name), self.module_timeout)
                result = _normalise(result)
            except asyncio.TimeoutError:
                result = _failure("module_timeout")
            except Exception:
                # Provider exception text may contain URLs/auth details.
                result = _failure("module_load_failed")
            ttl = TTL[name] if result["status"] == "ok" else (
                min(TTL[name], PARTIAL_TTL) if result["status"] == "partial" else FAILURE_TTL)
            payload = self._generation(result, ttl)
            if len(dumps(payload).encode()) > self.store.max_bytes // (len(MODULES) + 1):
                ttl = FAILURE_TTL
                payload = self._generation(_failure("module_exceeds_cache_capacity"), ttl)
            self.store.put_module(key, payload, now=self.clock(), ttl=ttl, owner=owner)
            self.store.record(module_loads=1, module_errors=int(payload["status"] == "error"))
            return payload, "miss"
        finally:
            self.store.release(key, owner)

    def _generation(self, result, ttl):
        now = self.clock()
        return {**result, "version_id": uuid.uuid4().hex, "fetched_at": now, "expires_at": now + ttl}

    def _render(self, snapshot, sid, cache, usage, started):
        modules = copy.deepcopy(snapshot["modules"])
        for module in modules.values():
            module["cache_stale"] = module["expires_at"] <= self.clock()
            module["stale"] = bool(module.get("stale")) or module["cache_stale"]
        missing = [n for n, m in modules.items() if m["status"] != "ok" or m["stale"]]
        result = {"subject": snapshot["subject"], "snapshot_id": sid,
                  "status": "partial" if missing else "ok", "focus": snapshot["focus"],
                  "schema_version": SCHEMA_VERSION, "modules": modules,
                  "missing_modules": missing, "available_sections": list(MODULES),
                  "cache": {**cache, "snapshot_immutable": True},
                  "usage": {**usage.as_dict(), "module_loads": cache.get("misses", 0),
                            "llm_calls": 0, "model_tokens": "not_measured",
                            "accounting": "Internal HTTP work is attributed to its initiating request; shared waiters do not imply zero provider cost.",
                            "latency_ms": round((time.monotonic() - started) * 1000, 2)}}
        return result

    def _record_response(self, result):
        cache, usage = result["cache"], result["usage"]
        self.store.record(requests=1, cache_hits=cache.get("hits", 0), cache_misses=cache.get("misses", 0),
                          shared_waits=cache.get("shared", 0), partial_responses=int(result["status"] == "partial"),
                          response_bytes=len(dumps(result).encode()), latency_ms=usage["latency_ms"], llm_calls=0)

    @asynccontextmanager
    async def _request_scope(self):
        usage = None
        try:
            async with request_scope(resource_store=self.store, clock=self.clock) as usage:
                yield usage
        except asyncio.CancelledError:
            self.store.record(cancelled_requests=1)
            raise
        finally:
            if usage is not None:
                self.store.record(**usage.as_dict())

    async def analyze(self, query, *, market="", exchange="", focus="overview"):
        if focus not in FOCUS:
            raise ValueError("unknown focus")
        started = time.monotonic()
        async with self._request_scope() as usage:
            resolve, _ = self._functions()
            try:
                resolution = await asyncio.wait_for(_call(resolve, query, market=market, exchange=exchange),
                                                    self.resolution_timeout)
            except Exception:
                resolution = {"status": "unavailable", "message": "Product identity lookup is temporarily unavailable."}
            if not isinstance(resolution, dict):
                resolution = {"status": "unavailable", "message": "Product identity lookup returned an invalid result."}
            if resolution.get("status") != "resolved" or not resolution.get("subject"):
                result = {"subject": None, "snapshot_id": None, "status": resolution.get("status", "not_found"),
                          "message": resolution.get("message"), "candidates": resolution.get("candidates", []),
                          "modules": {}, "missing_modules": [], "available_sections": [],
                          "cache": {"hits": 0, "misses": 0, "shared": 0},
                          "usage": {**usage.as_dict(), "module_loads": 0, "llm_calls": 0,
                                    "model_tokens": "not_measured",
                                    "latency_ms": round((time.monotonic() - started) * 1000, 2)}}
                self._record_response(result)
                return result
            subject = resolution["subject"]
            names = FOCUS[focus]
            loaded = await _gather_settled(*(self._module(subject, name) for name in names))
            snapshot = {"subject": subject, "focus": focus, "schema_version": SCHEMA_VERSION,
                        "modules": {name: item[0] for name, item in zip(names, loaded)}}
            sid = self.store.put_snapshot(snapshot, now=self.clock())
            cache = {"hits": sum(s == "hit" for _, s in loaded), "misses": sum(s == "miss" for _, s in loaded),
                     "shared": sum(s == "shared" for _, s in loaded)}
            result = self._render(snapshot, sid, cache, usage, started)
            self._record_response(result)
            return result

    async def section(self, snapshot_id, section, *, offset=0, limit=10):
        if section not in MODULES:
            raise ValueError("unknown section")
        if isinstance(offset, bool) or isinstance(limit, bool) or not isinstance(offset, int) or not isinstance(limit, int) or offset < 0 or not 1 <= limit <= 100:
            raise ValueError("offset must be nonnegative and limit must be 1..100")
        started = time.monotonic()
        snapshot = self.store.snapshot(snapshot_id, now=self.clock())
        if snapshot is None:
            raise SnapshotNotFound("Snapshot expired or was evicted; request a new research package.")
        async with self._request_scope() as usage:
            cache = {"hits": 0, "misses": 0, "shared": 0}
            sid = snapshot_id
            if section not in snapshot["modules"]:
                payload, source = await self._module(snapshot["subject"], section)
                snapshot["modules"][section] = payload
                sid = self.store.put_snapshot(snapshot, now=self.clock())
                cache[{"hit": "hits", "miss": "misses", "shared": "shared"}[source]] = 1
            else:
                cache["hits"] = 1
            module = snapshot["modules"][section]
            metrics, items = module["metrics"], module["items"]
            total = len(metrics) + len(items)
            end = min(offset + limit, total)
            page_metrics = metrics[offset:min(end, len(metrics))] if offset < len(metrics) else []
            page_items = items[max(0, offset - len(metrics)):max(0, end - len(metrics))]
            result = self._render(snapshot, sid, cache, usage, started)
            # Section APIs return one continuous page, not the full research pack.
            result["modules"] = {}
            result.update({"section": section, "offset": offset, "limit": limit, "total": total,
                           "next_offset": end if end < total else None,
                           "data": {**{k: v for k, v in result_module(module, self.clock()).items()
                                       if k not in {"metrics", "items"}},
                                    "metrics": page_metrics, "items": page_items}})
            self._record_response(result)
            return result

    def monitor(self):
        out = self.store.monitor(now=self.clock())
        fields = ("requests", "cache_hits", "cache_misses", "shared_waits", "partial_responses", "module_loads",
                  "module_errors", "response_bytes", "latency_ms", "internal_http_requests", "reused_requests",
                  "failed_requests", "cancelled_requests", "resource_cache_hits", "resource_cache_misses",
                  "resource_cache_shared", "llm_calls")
        counts = {name: out["counts"].get(name, 0) for name in fields}
        out["counts"] = counts
        requests = counts.get("requests", 0)
        lookups = counts.get("cache_hits", 0) + counts.get("cache_misses", 0) + counts.get("shared_waits", 0)
        states = out["module_states"]
        status = "no_data" if not sum(states.values()) else ("partial" if any(v for k, v in states.items() if k != "ok") else "ok")
        state_flags = {name: bool(states.get(name, 0)) for name in ("ok", "partial", "unavailable", "unsupported", "error")}
        state_flags["stale"] = bool(states.get("expired", 0))
        storage = out["storage"]
        capacity_full = storage["payload_bytes"] >= storage["max_payload_bytes"] or any(
            storage[name] >= storage["max_rows_per_table"] for name in ("module_rows", "resource_rows", "snapshot_rows"))
        # A health bot must not interpret normal request traffic as a health
        # change. Counts and exact row/byte totals remain observable separately.
        health = {"status": status, "module_state_flags": state_flags, "capacity_full": capacity_full}
        return {"status": status, "schema_version": SCHEMA_VERSION, **out,
                "cache_hit_ratio": counts.get("cache_hits", 0) / lookups if lookups else None,
                "mean_latency_ms": counts.get("latency_ms", 0) / requests if requests else None,
                "partial_response_ratio": counts["partial_responses"] / requests if requests else None,
                "module_error_ratio": counts["module_errors"] / counts["module_loads"] if counts["module_loads"] else None,
                "model_tokens": "not_measured",
                "state_token": digest(health), "health": health,
                "limitations": ["Internal HTTP counts are not actual provider request counts.",
                                "Module dates differ; a package does not imply a common observation date."]}


def result_module(module, now):
    cache_stale = module["expires_at"] <= now
    return {**module, "cache_stale": cache_stale, "stale": bool(module.get("stale")) or cache_stale}
