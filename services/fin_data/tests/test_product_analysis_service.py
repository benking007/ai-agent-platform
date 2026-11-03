"""Public-fact planning, immutable snapshots, bounded caches and usage contracts."""
import asyncio
import json
from collections import Counter

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from product_analysis.service import FOCUS, Service, SnapshotNotFound, module_key
from product_analysis.store import Store


SUBJECT = {"id": "CN:SH:600570", "symbol": "600570", "market": "CN", "exchange": "SH",
           "name": "恒生电子", "asset_type": "stock", "currency": "CNY"}


class Clock:
    now = 1000000.0

    def __call__(self):
        return self.now


class Facts:
    def __init__(self):
        self.calls = Counter()
        self.resolutions = []
        self.behaviors = {}
        self.delay = 0

    async def resolve(self, query, *, market="", exchange=""):
        self.resolutions.append((query, market, exchange))
        if query == "ambiguous":
            return {"status": "ambiguous", "candidates": [{"symbol": "000001", "market": "CN"}],
                    "message": "Please select a product."}
        return {"status": "resolved", "subject": {**SUBJECT, **({"market": market} if market else {})}}

    async def load(self, subject, name):
        self.calls[name] += 1
        await asyncio.sleep(self.delay)
        behavior = self.behaviors.get(name)
        if isinstance(behavior, Exception):
            raise behavior
        if behavior:
            return behavior
        return {"status": "ok", "as_of": "2026-11-03" if name == "quote" else "2026-09-30",
                "metrics": [{"key": name + "_1", "value": 1}, {"key": name + "_2", "value": 2}],
                "items": [{"title": str(n)} for n in range(3)], "missing": [], "limitations": []}


def make_service(tmp_path, **kwargs):
    facts, clock = Facts(), Clock()
    store = Store(tmp_path / "public-facts.sqlite")
    service = Service(store, resolver=facts.resolve, module_loader=facts.load, clock=clock, **kwargs)
    return service, facts, clock


def test_focus_is_planned_before_loading_and_cache_persists_across_services(tmp_path):
    service, facts, _ = make_service(tmp_path)

    async def run():
        first = await service.analyze("600570")
        assert set(facts.calls) == set(FOCUS["overview"])
        assert first["status"] == "ok"
        assert first["cache"]["misses"] == 5
        assert first["usage"]["llm_calls"] == 0
        assert first["modules"]["quote"]["as_of"] != first["modules"]["fundamentals"]["as_of"]
        # A separate service/connection and a display-name query use canonical identity.
        another = Service(Store(service.store.path), resolver=facts.resolve, module_loader=facts.load,
                          clock=service.clock)
        second = await another.analyze("恒生电子")
        assert second["cache"]["hits"] == 5
        assert second["snapshot_id"] == first["snapshot_id"]
        assert all(v == 1 for v in facts.calls.values())
        trading = await service.analyze("600570", focus="trading")
        assert set(trading["modules"]) == set(FOCUS["trading"])
        assert facts.calls["technicals"] == 1
        assert "ownership" not in facts.calls

    asyncio.run(run())


def test_cache_key_separates_markets_exchange_and_schema_subject(tmp_path):
    a = module_key(SUBJECT, "quote")
    assert a != module_key({**SUBJECT, "market": "HK"}, "quote")
    assert a != module_key({**SUBJECT, "exchange": "BJ"}, "quote")
    assert a != module_key(SUBJECT, "valuation")
    assert a == module_key({**SUBJECT, "name": "Renamed"}, "quote")


@pytest.mark.parametrize("separate_services", [False, True])
def test_concurrent_requests_singleflight_in_process_and_shared_sqlite_lease(tmp_path, separate_services):
    service, facts, _ = make_service(tmp_path)
    facts.delay = 0.04

    async def run():
        others = [Service(Store(service.store.path), resolver=facts.resolve, module_loader=facts.load,
                          clock=service.clock) if separate_services else service for _ in range(5)]
        results = await asyncio.gather(*(s.analyze("600570") for s in others))
        assert all(r["status"] == "ok" for r in results)
        assert len({r["snapshot_id"] for r in results}) == 1
        assert facts.calls == Counter({name: 1 for name in FOCUS["overview"]})
        assert sum(r["cache"]["shared"] for r in results) >= 5
        assert sum(r["usage"]["module_loads"] for r in results) == 5

    asyncio.run(run())


def test_partial_and_failure_are_explicit_short_cached_without_exception_secrets(tmp_path):
    service, facts, clock = make_service(tmp_path)
    facts.behaviors["events"] = RuntimeError("https://private.invalid?token=secret")
    facts.behaviors["specialty"] = {"status": "partial", "as_of": None, "metrics": [], "items": [],
                                    "missing": ["full_market_coverage"], "limitations": ["not ready"]}

    async def run():
        first = await service.analyze("600570")
        assert first["status"] == "partial"
        assert set(first["missing_modules"]) == {"events", "specialty"}
        assert first["modules"]["events"]["missing"] == ["module_load_failed"]
        assert "secret" not in json.dumps(first)
        await service.analyze("600570")
        assert facts.calls["events"] == 1
        clock.now += 31
        await service.analyze("600570")
        assert facts.calls["events"] == 2
        assert facts.calls["specialty"] == 1
        assert facts.calls["fundamentals"] == 1
        clock.now += 30
        await service.analyze("600570")
        assert facts.calls["specialty"] == 2

    asyncio.run(run())


def test_module_timeout_isolated_and_invalid_contract_not_promoted_to_ok(tmp_path):
    service, facts, _ = make_service(tmp_path, module_timeout=0.01)
    original = facts.load

    async def load(subject, name):
        if name == "quote":
            await asyncio.sleep(0.1)
        if name == "valuation":
            return {"status": "ok", "metrics": {"bad": "shape"}}
        return await original(subject, name)

    service.module_loader = load
    result = asyncio.run(service.analyze("600570"))
    assert result["modules"]["quote"]["missing"] == ["module_timeout"]
    assert result["modules"]["valuation"]["missing"] == ["invalid_module_contract"]
    assert result["modules"]["fundamentals"]["status"] == "ok"
    assert result["status"] == "partial"


def test_lazy_section_new_snapshot_preserves_original_generations_and_dates(tmp_path):
    service, facts, clock = make_service(tmp_path)

    async def run():
        original = await service.analyze("600570")
        sid = original["snapshot_id"]
        quote_id = original["modules"]["quote"]["version_id"]
        clock.now += 20
        current = await service.analyze("600570")
        assert current["modules"]["quote"]["version_id"] != quote_id
        old_page = await service.section(sid, "quote")
        assert old_page["snapshot_id"] == sid
        assert old_page["data"]["version_id"] == quote_id
        assert old_page["data"]["stale"] is True
        lazy = await service.section(sid, "ownership")
        assert lazy["snapshot_id"] != sid
        old = service.store.snapshot(sid, now=clock())
        new = service.store.snapshot(lazy["snapshot_id"], now=clock())
        assert "ownership" not in old["modules"]
        assert new["modules"]["quote"]["version_id"] == quote_id
        assert new["modules"]["ownership"]["fetched_at"] == clock()
        assert old["modules"]["quote"]["fetched_at"] < clock()
        assert facts.calls["ownership"] == 1

    asyncio.run(run())


def test_section_paginates_continuous_metrics_then_items(tmp_path):
    service, _, _ = make_service(tmp_path)

    async def run():
        sid = (await service.analyze("600570"))["snapshot_id"]
        page = await service.section(sid, "quote", offset=1, limit=3)
        assert page["total"] == 5 and page["offset"] == 1 and page["next_offset"] == 4
        assert page["data"]["metrics"] == [{"key": "quote_2", "value": 2}]
        assert page["data"]["items"] == [{"title": "0"}, {"title": "1"}]
        assert page["modules"] == {}
        last = await service.section(sid, "quote", offset=page["next_offset"], limit=3)
        assert last["data"]["items"] == [{"title": "2"}]
        assert last["next_offset"] is None
        empty = await service.section(sid, "quote", offset=100)
        assert empty["data"]["metrics"] == empty["data"]["items"] == []
        assert empty["next_offset"] is None

    asyncio.run(run())


def test_snapshot_expiry_and_pagination_errors_do_not_trigger_loading(tmp_path):
    service, facts, clock = make_service(tmp_path)

    async def run():
        sid = (await service.analyze("600570"))["snapshot_id"]
        before = facts.calls.copy()
        for name, offset, limit in (("unknown", 0, 10), ("quote", -1, 10), ("quote", 0, 101)):
            with pytest.raises(ValueError):
                await service.section(sid, name, offset=offset, limit=limit)
        clock.now += 7 * 86400 + 1
        with pytest.raises(SnapshotNotFound):
            await service.section(sid, "ownership")
        assert facts.calls == before

    asyncio.run(run())


def test_ambiguous_identity_is_not_guessed_or_sent_to_loaders(tmp_path):
    service, facts, _ = make_service(tmp_path)
    result = asyncio.run(service.analyze("ambiguous"))
    assert result["status"] == "ambiguous"
    assert result["snapshot_id"] is None and result["modules"] == {}
    assert result["candidates"] and not facts.calls


def test_monitor_aggregates_cost_and_does_not_expose_queries_or_subjects(tmp_path):
    service, _, _ = make_service(tmp_path)

    async def run():
        await service.analyze("private-user-query")
        await service.analyze("600570")

    asyncio.run(run())
    report = service.monitor()
    assert report["counts"]["requests"] == 2
    assert report["counts"]["module_loads"] == 5
    assert report["counts"]["cache_hits"] == 5
    assert report["cache_hit_ratio"] == 0.5
    assert report["counts"]["response_bytes"] > 0
    assert report["counts"]["llm_calls"] == 0
    text = json.dumps(report)
    assert "private-user-query" not in text and "600570" not in text and "恒生电子" not in text


def test_router_validation_and_not_found_without_real_network(tmp_path, monkeypatch):
    from product_analysis import router as routes

    service, _, _ = make_service(tmp_path)
    monkeypatch.setattr(routes, "get_service", lambda: service)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        url = "/api/v1/composite/product-analysis"
        body = client.get(url, params={"query": "600570"}).json()
        assert body["snapshot_id"]
        assert client.get(url, params={"query": "600570", "focus": "full"}).status_code == 422
        assert client.get(url + "/section", params={"snapshot_id": "missing", "section": "quote"}).status_code == 404
        assert client.get(url + "/section", params={"snapshot_id": body["snapshot_id"], "section": "quote", "limit": 0}).status_code == 422
        assert client.get(url + "/monitor").json()["counts"]["requests"] == 1


def test_store_lease_fences_late_workers_and_bounds_rows_bytes_and_age(tmp_path):
    store = Store(tmp_path / "bounded.sqlite", max_rows=2, max_bytes=1500)
    owner = store.acquire("k", now=0, seconds=1)
    successor = store.acquire("k", now=2, seconds=10)
    assert successor and successor != owner
    assert not store.put_module("k", {"value": "late"}, now=2, ttl=10, owner=owner)
    assert store.put_module("k", {"value": "new"}, now=2, ttl=10, owner=successor)
    store.release("k", owner)
    assert store.acquire("k", now=3, seconds=1) is None
    for n in range(4):
        key = str(n)
        lease = store.acquire(key, now=10 + n, seconds=10)
        store.put_module(key, {"value": "v" * 100}, now=10 + n, ttl=100, owner=lease)
        store.put_snapshot({"subject": n, "data": "x" * 100}, now=10 + n)
    report = store.monitor()["storage"]
    assert report["module_rows"] <= 2 and report["snapshot_rows"] <= 2
    assert report["payload_bytes"] <= 1500
    edge = store.put_snapshot({"edge": True}, now=100)
    assert store.snapshot(edge, now=100 + 7 * 86400) is not None
    assert store.snapshot(edge, now=101 + 7 * 86400) is None
    store.put_snapshot({"recent": True}, now=101 + 7 * 86400)
    assert store.module("3") is None


def test_invalid_json_is_not_cached_as_success(tmp_path):
    service, facts, _ = make_service(tmp_path)
    facts.behaviors["quote"] = {"status": "ok", "metrics": [{"value": float("nan")}], "items": []}
    result = asyncio.run(service.analyze("600570"))
    assert result["modules"]["quote"]["missing"] == ["invalid_module_json"]
    assert "quote" in result["missing_modules"]


def test_declared_missing_facts_cannot_be_promoted_to_complete(tmp_path):
    service, facts, _ = make_service(tmp_path)
    facts.behaviors["fundamentals"] = {"status": "ok", "as_of": "2026-09-30", "metrics": [],
                                       "items": [], "missing": ["cashflow"], "limitations": []}
    result = asyncio.run(service.analyze("600570"))
    assert result["status"] == "partial"
    assert result["modules"]["fundamentals"]["status"] == "partial"
    assert "fundamentals" in result["missing_modules"]


def test_fresh_cache_does_not_clear_business_data_stale_flag(tmp_path):
    service, facts, _ = make_service(tmp_path)
    facts.behaviors["ownership"] = {"status": "partial", "stale": True, "as_of": "2026-06-30",
                                    "metrics": [{"key": "holder_count", "value": 123}], "items": [],
                                    "missing": ["current_ownership"], "limitations": ["Historical data."]}

    async def run():
        result = await service.analyze("600570", focus="fundamental")
        assert result["modules"]["ownership"]["stale"] is True
        assert result["modules"]["ownership"]["cache_stale"] is False
        page = await service.section(result["snapshot_id"], "ownership")
        assert page["data"]["stale"] is True and page["data"]["cache_stale"] is False

    asyncio.run(run())


def test_partial_quotes_and_valuations_keep_the_short_market_ttl(tmp_path):
    service, facts, clock = make_service(tmp_path)
    for name in ("quote", "valuation"):
        facts.behaviors[name] = {"status": "partial", "as_of": "2026-11-03", "metrics": [{"key": "value", "value": 1}],
                                 "items": [], "missing": [], "limitations": ["Quote delayed or forecast year unknown."]}

    async def run():
        await service.analyze("600570")
        clock.now += 16
        await service.analyze("600570")
        assert facts.calls["quote"] == facts.calls["valuation"] == 2
        assert facts.calls["fundamentals"] == 1

    asyncio.run(run())


def test_cancelled_owner_keeps_shared_module_resources_alive_and_accounts_work(tmp_path, monkeypatch):
    from product_analysis import loader

    service, facts, _ = make_service(tmp_path)
    calls = []

    async def run():
        started, finish = asyncio.Event(), asyncio.Event()

        async def fake_fetch(path, params):
            calls.append(path)
            started.set()
            await finish.wait()
            return {"items": [{"value": 1}]}

        async def load(subject, name):
            data = await loader.fetch_json("/same-public-resource", {})
            return {"status": "ok", "as_of": "2026-11-03", "items": data["items"], "metrics": [],
                    "missing": [], "limitations": []}

        monkeypatch.setattr(loader, "_fetch_json", fake_fetch)
        service.module_loader = load
        owner = asyncio.create_task(service.analyze("600570"))
        await started.wait()
        waiter = asyncio.create_task(service.analyze("600570"))
        await asyncio.sleep(0.01)
        owner.cancel()
        await asyncio.sleep(0)
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await owner
        result = await waiter
        assert result["status"] == "ok"
        assert result["cache"]["shared"] == 5
        assert result["usage"]["internal_http_requests"] == 0
        report = service.monitor()
        assert report["counts"]["internal_http_requests"] == 1
        assert report["counts"]["cancelled_requests"] == 1

    asyncio.run(run())
    assert calls == ["/same-public-resource"]


def test_equal_timestamp_row_eviction_protects_the_snapshot_being_returned(tmp_path):
    store = Store(tmp_path / "small.sqlite", max_rows=1)
    first = store.put_snapshot({"a": "original"}, now=100)
    # Force the next identifier to sort below the first to catch hash-order eviction.
    from product_analysis.store import digest
    value = next({"a": i} for i in range(1000) if digest({"a": i}) < first)
    second = store.put_snapshot(value, now=100)
    assert store.snapshot(second, now=100) == value
    assert store.snapshot(first, now=100) is None


def test_monitor_has_stable_empty_counters_and_reports_current_partial_state(tmp_path):
    service, facts, clock = make_service(tmp_path)
    empty = service.monitor()
    assert empty["status"] == "no_data"
    assert empty["counts"]["cache_hits"] == empty["counts"]["module_errors"] == 0
    assert empty["mean_latency_ms"] is None
    facts.behaviors["events"] = ValueError("down")
    asyncio.run(service.analyze("600570"))
    assert service.monitor()["status"] == "partial"
    assert service.monitor()["module_error_ratio"] == 0.2
    clock.now += 7 * 86400 + 1
    assert service.monitor()["storage"]["module_rows"] == 0
    assert service.monitor()["status"] == "no_data"


def test_monitor_health_fingerprint_stays_stable_during_healthy_traffic(tmp_path):
    service, _, _ = make_service(tmp_path)

    async def run():
        await service.analyze("600570")
        first = service.monitor()
        await service.analyze("600570")
        second = service.monitor()
        assert second["counts"]["requests"] > first["counts"]["requests"]
        assert second["counts"]["response_bytes"] > first["counts"]["response_bytes"]
        assert second["state_token"] == first["state_token"]
        assert second["health"]["module_state_flags"]["ok"] is True
        assert second["health"]["capacity_full"] is False

    asyncio.run(run())


@pytest.mark.parametrize("new_status", ["error", "partial"])
def test_monitor_health_fingerprint_changes_when_module_health_degrades(tmp_path, new_status):
    service, facts, clock = make_service(tmp_path)

    async def run():
        await service.analyze("600570")
        healthy = service.monitor()
        facts.behaviors["quote"] = {"status": new_status, "as_of": None,
                                    "metrics": [], "items": [], "missing": ["quote_unavailable"], "limitations": []}
        clock.now += 16
        await service.analyze("600570")
        degraded = service.monitor()
        assert healthy["status"] == "ok" and degraded["status"] == "partial"
        assert degraded["state_token"] != healthy["state_token"]
        assert degraded["health"]["module_state_flags"][new_status] is True
        # Repeated degraded traffic is also quiet until its health changes.
        await service.analyze("600570")
        assert service.monitor()["state_token"] == degraded["state_token"]

    asyncio.run(run())
