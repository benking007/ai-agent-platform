"""Resource deduplication, cancellation and isolation contracts."""
import asyncio

import pytest

from product_analysis import loader


def test_request_scope_reuses_concurrent_and_completed_resources(monkeypatch):
    calls = []

    async def fake(path, params):
        calls.append((path, params))
        await asyncio.sleep(0)
        return {"items": [{"value": 1}]}

    monkeypatch.setattr(loader, "_fetch_json", fake)

    async def run():
        async with loader.request_scope() as usage:
            a, b = await asyncio.gather(
                loader.fetch_json("/route", {"b": 2, "a": 1}),
                loader.fetch_json("/route", {"a": 1, "b": 2}),
            )
            a["items"][0]["value"] = 10
            c = await loader.fetch_json("/route", {"a": 1, "b": 2})
            assert b == c == {"items": [{"value": 1}]}
            assert usage.as_dict() == {
                "internal_http_requests": 1, "reused_requests": 2, "failed_requests": 0,
                "resource_cache_hits": 0, "resource_cache_misses": 0, "resource_cache_shared": 0,
            }
        async with loader.request_scope():
            await loader.fetch_json("/route", {"a": 1, "b": 2})

    asyncio.run(run())
    assert len(calls) == 2


def test_module_timeout_does_not_cancel_another_reader(monkeypatch):
    async def fake(*_args):
        await asyncio.sleep(0.03)
        return {"ok": True}

    monkeypatch.setattr(loader, "_fetch_json", fake)

    async def run():
        async with loader.request_scope() as usage:
            short = asyncio.create_task(asyncio.wait_for(loader.fetch_json("/same"), 0.005))
            long = asyncio.create_task(loader.fetch_json("/same"))
            with pytest.raises(asyncio.TimeoutError):
                await short
            assert await long == {"ok": True}
            assert usage.internal_http_requests == 1

    asyncio.run(run())


def test_failed_resource_is_not_retried_within_request(monkeypatch):
    async def fake(*_args):
        raise ValueError("unavailable")

    monkeypatch.setattr(loader, "_fetch_json", fake)

    async def run():
        async with loader.request_scope() as usage:
            for _ in range(2):
                with pytest.raises(ValueError):
                    await loader.fetch_json("/failed")
            assert usage.as_dict() == {
                "internal_http_requests": 1, "reused_requests": 1, "failed_requests": 1,
                "resource_cache_hits": 0, "resource_cache_misses": 0, "resource_cache_shared": 0,
            }

    asyncio.run(run())


def test_slow_forecast_reused_across_requests_and_store_instances(tmp_path, monkeypatch):
    from product_analysis.store import Store
    now = [loader.time.time()]
    monkeypatch.setattr(loader.time, "time", lambda: now[0])
    calls = []

    async def fake(path, params):
        calls.append((path, params))
        return {"code": params["code"], "records": [{"year": "2027", "eps_avg": 1.5}]}

    monkeypatch.setattr(loader, "_fetch_json", fake)
    path = tmp_path / "resources.sqlite"

    async def read(store):
        async with loader.request_scope(resource_store=store) as usage:
            value = await loader.fetch_json("/api/v1/aspd/eps-forecast", {"code": "600570"})
            return value, usage.as_dict()

    first, first_usage = asyncio.run(read(Store(path)))
    now[0] += 16  # Price/valuation TTL has expired; EPS has not.
    second, second_usage = asyncio.run(read(Store(path)))
    assert first == second
    assert "as_of" not in second  # No cache-insertion time masquerades as data time.
    assert first_usage["internal_http_requests"] == 1
    assert second_usage["internal_http_requests"] == 0
    assert second_usage["resource_cache_hits"] == 1
    now[0] += 21600
    asyncio.run(read(Store(path)))
    assert len(calls) == 2


def test_forecast_failure_uses_short_cache_without_leaking_exception(tmp_path, monkeypatch):
    from product_analysis.store import Store
    now = [loader.time.time()]
    monkeypatch.setattr(loader.time, "time", lambda: now[0])
    calls = []

    async def failed(*args):
        calls.append(args)
        raise RuntimeError("secret-connector-value")

    monkeypatch.setattr(loader, "_fetch_json", failed)
    store = Store(tmp_path / "failure.sqlite")

    async def read():
        async with loader.request_scope(resource_store=store):
            return await loader.fetch_json("/api/v1/aspd/eps-forecast", {"code": "600570"})

    assert asyncio.run(read()) == {"error": "atomic_resource_unavailable"}
    now[0] += 15
    assert asyncio.run(read()) == {"error": "atomic_resource_unavailable"}
    assert len(calls) == 1
    now[0] += 16
    asyncio.run(read())
    assert len(calls) == 2


def test_forecast_resource_lease_coalesces_independent_requests(tmp_path, monkeypatch):
    from product_analysis.store import Store
    calls = []

    async def fake(*args):
        calls.append(args)
        await asyncio.sleep(0.04)
        return {"records": [{"year": "2027", "eps_avg": 1.5}]}

    monkeypatch.setattr(loader, "_fetch_json", fake)
    path = tmp_path / "coalesced.sqlite"

    async def read(store):
        async with loader.request_scope(resource_store=store) as usage:
            data = await loader.fetch_json("/api/v1/aspd/eps-forecast", {"code": "600570"})
            return data, usage.as_dict()

    async def run():
        return await asyncio.gather(read(Store(path)), read(Store(path)))

    results = asyncio.run(run())
    assert len(calls) == 1
    assert results[0][0] == results[1][0]
    assert sum(r[1]["resource_cache_misses"] for r in results) == 1
    assert sum(r[1]["resource_cache_shared"] for r in results) == 1


def test_non_allowlisted_resources_are_never_persisted(tmp_path, monkeypatch):
    from product_analysis.store import Store
    calls = []

    async def fake(*args):
        calls.append(args)
        return {"items": []}

    monkeypatch.setattr(loader, "_fetch_json", fake)
    store = Store(tmp_path / "allowlist.sqlite")

    async def read():
        async with loader.request_scope(resource_store=store):
            await loader.fetch_json("/api/v1/realtime/quotes", {"symbols": "sh600570"})

    asyncio.run(read())
    asyncio.run(read())
    assert len(calls) == 2
    assert store.monitor()["storage"]["resource_rows"] == 0


def test_empty_forecast_keeps_honest_shape_and_retries_soon(tmp_path, monkeypatch):
    from product_analysis.store import Store
    now = [loader.time.time()]
    monkeypatch.setattr(loader.time, "time", lambda: now[0])
    calls = []

    async def fake(*args):
        calls.append(args)
        return {"code": "600570", "records": []}

    monkeypatch.setattr(loader, "_fetch_json", fake)
    store = Store(tmp_path / "empty.sqlite")

    async def read():
        async with loader.request_scope(resource_store=store):
            return await loader.fetch_json("/api/v1/aspd/eps-forecast", {"code": "600570"})

    assert asyncio.run(read()) == {"code": "600570", "records": []}
    now[0] += 16
    asyncio.run(read())
    assert len(calls) == 1
    now[0] += 15
    assert asyncio.run(read())["records"] == []
    assert len(calls) == 2


def test_optional_deadline_does_not_repeatedly_refetch_slow_forecast(tmp_path, monkeypatch):
    from product_analysis.store import Store
    calls = []

    async def slow(*args):
        calls.append(args)
        await asyncio.sleep(1)
        return {"records": [{"year": "2027", "eps_avg": 1.5}]}

    monkeypatch.setattr(loader, "_fetch_json", slow)
    store = Store(tmp_path / "interrupted.sqlite")

    async def run():
        async with loader.request_scope(resource_store=store) as first_usage:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(loader.fetch_json("/api/v1/aspd/eps-forecast", {"code": "600570"}), 0.005)
        assert first_usage.failed_requests == 1
        async with loader.request_scope(resource_store=store) as next_usage:
            result = await loader.fetch_json("/api/v1/aspd/eps-forecast", {"code": "600570"})
        assert result == {"error": "resource_request_interrupted"}
        assert next_usage.internal_http_requests == 0
        assert next_usage.resource_cache_hits == 1

    asyncio.run(run())
    assert len(calls) == 1


def test_resource_retention_and_ttl_follow_injected_service_clock(tmp_path, monkeypatch):
    from product_analysis.store import Store
    from product_analysis.service import Service

    logical = [1_793_700_000.0]
    monkeypatch.setattr(loader.time, "time", lambda: logical[0] + 30 * 86400)
    calls = []

    async def atomic(*args):
        calls.append(args)
        return {"code": "600570", "records": [{"year": "2027", "eps_avg": 1.5}]}

    async def resolve(*args, **kwargs):
        return {"status": "resolved", "subject": {"id": "CN:600570.SH", "symbol": "600570.SH",
                "market": "CN", "exchange": "SH", "asset_type": "stock", "currency": "CNY"}}

    async def module(subject, name):
        if name == "valuation":
            await loader.fetch_json("/api/v1/aspd/eps-forecast", {"code": "600570"})
        return {"status": "ok", "as_of": None, "metrics": [], "items": [], "missing": [], "limitations": []}

    monkeypatch.setattr(loader, "_fetch_json", atomic)
    service = Service(Store(tmp_path / "one-clock.sqlite"), resolver=resolve,
                      module_loader=module, clock=lambda: logical[0])

    async def run():
        first = await service.analyze("600570")
        warm = await service.analyze("600570")
        assert warm["cache"]["hits"] == 5
        assert warm["snapshot_id"] == first["snapshot_id"]
        logical[0] += 16
        refreshed = await service.analyze("600570")
        assert refreshed["usage"]["resource_cache_hits"] == 1
        assert len(calls) == 1
        logical[0] += 6 * 3600
        await service.analyze("600570")
        assert len(calls) == 2

    asyncio.run(run())
