"""Unit tests for tushare_client_pool — exercises caching, rate limiting,
error normalisation, and TTL behaviour against a fake tushare client.

Lives in fin-data/tests so it picks up the package's pytest config and
sys.path injection from conftest.py.
"""
from __future__ import annotations

import time

import pytest

import clients.tushare_client_pool as tcp


class _FakeClient:
    """Stand-in for a tushare.pro_api() instance."""

    def __init__(self):
        self.calls: list[tuple[str, tuple]] = []

    def stock_basic(self, **kwargs):
        self.calls.append(("stock_basic", tuple(sorted(kwargs.items()))))
        return [{"ts_code": "000001.SZ", "name": "平安银行"}]

    def etf_basic(self, **kwargs):
        self.calls.append(("etf_basic", tuple(sorted(kwargs.items()))))
        return [{"ts_code": "510300.SH", "name": "300ETF"}]

    def fund_nav(self, **kwargs):
        self.calls.append(("fund_nav", tuple(sorted(kwargs.items()))))
        return [{"ts_code": kwargs.get("ts_code", "?"), "nav": 1.234}]

    def boom(self, **_kwargs):
        self.calls.append(("boom", ()))
        raise RuntimeError("upstream tushare error")

    def p_save(self, **kwargs):
        self.calls.append(("p_save", tuple(sorted(kwargs))))
        return [{"saved": True}]


def _make_pool(rate_per_min: int = 1000):
    pool = tcp._TushareClientPool(rate_per_min=rate_per_min)
    fake = _FakeClient()
    pool._client = fake  # bypass _init_client
    return pool, fake


def test_call_hits_underlying_client_on_first_call():
    pool, fake = _make_pool()
    out = pool.call("etf_basic")
    assert out == [{"ts_code": "510300.SH", "name": "300ETF"}]
    assert len(fake.calls) == 1


def test_cache_short_circuits_repeat_call():
    pool, fake = _make_pool()
    pool.call("etf_basic", ttl=60)
    pool.call("etf_basic", ttl=60)
    pool.call("etf_basic", ttl=60)
    assert len(fake.calls) == 1, "second/third call should be served from cache"


def test_different_kwargs_are_separate_cache_entries():
    pool, fake = _make_pool()
    pool.call("fund_nav", ts_code="000001.OF")
    pool.call("fund_nav", ts_code="000002.OF")
    pool.call("fund_nav", ts_code="000001.OF")  # cached
    assert len(fake.calls) == 2


def test_kwargs_order_does_not_split_cache():
    pool, fake = _make_pool()
    pool.call("fund_nav", ts_code="x", end_date="20260101")
    pool.call("fund_nav", end_date="20260101", ts_code="x")
    assert len(fake.calls) == 1


def test_ttl_zero_forces_refresh_each_time():
    pool, fake = _make_pool()
    pool.call("etf_basic", ttl=0)
    # Sleep a hair so monotonic time has advanced past the just-set expiry.
    time.sleep(0.01)
    pool.call("etf_basic", ttl=0)
    assert len(fake.calls) == 2


def test_ttl_zero_bypasses_cache_for_unhashable_mutation_payload():
    pool, fake = _make_pool()
    payload = [{"ts_code": "600519.SH", "weight": 1.0}]
    pool.call("p_save", ttl=0, portfolio=payload)
    pool.call("p_save", ttl=0, portfolio=payload)
    assert [name for name, _ in fake.calls] == ["p_save", "p_save"]
    assert pool.cache_stats()["size"] == 0


def test_unknown_api_raises_skill_unavailable():
    pool, _fake = _make_pool()
    with pytest.raises(tcp.TushareSkillUnavailable, match="unknown tushare api"):
        pool.call("nope_not_real")


def test_underlying_failure_wraps_as_skill_unavailable():
    pool, _fake = _make_pool()
    with pytest.raises(tcp.TushareSkillUnavailable, match="tushare call failed"):
        pool.call("boom")


def test_rate_limit_exhaustion_raises():
    # rate=60/min → cap=60 tokens; drain then the 61st call must fail fast.
    pool, _fake = _make_pool(rate_per_min=60)
    # Stop the cache from masking the rate limit by varying kwargs.
    for i in range(60):
        pool.call("stock_basic", page=i)
    with pytest.raises(tcp.TushareSkillUnavailable, match="rate limit"):
        pool.call("stock_basic", page=999)


def test_failed_call_does_not_consume_cache_slot():
    pool, fake = _make_pool()
    with pytest.raises(tcp.TushareSkillUnavailable):
        pool.call("boom")
    # Bucket consumed but cache untouched, so a successful call still works.
    pool.call("etf_basic")
    assert ("etf_basic", ()) in [(c[0], c[1]) for c in fake.calls]


def test_cache_eviction_when_capacity_exceeded():
    pool = tcp._TushareClientPool(rate_per_min=10000)
    pool._client = _FakeClient()
    pool._cache_cap = 3
    pool.call("fund_nav", ts_code="A")
    pool.call("fund_nav", ts_code="B")
    pool.call("fund_nav", ts_code="C")
    pool.call("fund_nav", ts_code="D")  # should evict A
    assert pool.cache_stats()["size"] == 3
    # Fetching A again should hit the upstream client (== a 5th call).
    assert len(pool._client.calls) == 4
    pool.call("fund_nav", ts_code="A")
    assert len(pool._client.calls) == 5


def test_health_reports_ok_with_working_client():
    pool, _fake = _make_pool()
    h = pool.health()
    assert h["ok"] is True
    assert h["stock_count"] == 1


def test_health_reports_failure_when_init_fails(monkeypatch):
    pool = tcp._TushareClientPool(rate_per_min=10000)
    # Force _init_client to raise — simulates missing token.
    monkeypatch.setattr(pool, "_init_client",
                        lambda: (_ for _ in ()).throw(
                            tcp.TushareSkillUnavailable("TUSHARE_TOKEN not set")))
    h = pool.health()
    assert h["ok"] is False
    assert "TUSHARE_TOKEN" in h["error"]


def test_module_facade_uses_singleton():
    fake = _FakeClient()
    pool = tcp._TushareClientPool(rate_per_min=10000)
    pool._client = fake
    tcp._set_pool_for_test(pool)
    try:
        tcp.call("etf_basic")
        tcp.call("etf_basic")
        assert len(fake.calls) == 1
        assert tcp.health()["ok"] is True
    finally:
        tcp.reset_for_test()
