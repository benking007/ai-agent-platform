"""CR-10: deterministic thread tests for both cache layers, without upstream IO."""

import asyncio
import threading
from concurrent.futures import Future

import pytest

from clients import tushare_client_pool as tcp
from factors import pro_tech_factors as pro


@pytest.fixture(params=["pool", "pro"])
def cache_layer(request):
    pro.reset_dataset_cache_for_test()
    pool = tcp._TushareClientPool(rate_per_min=1000)

    def make(upstream):
        if request.param == "pool":

            class Client:
                stk_factor_pro = staticmethod(upstream)

            pool._client = Client()
            return lambda day="20260910": pool.call("stk_factor_pro", trade_date=day)
        return lambda day="20260910": pro._fetch_dataset(
            lambda _api, **kwargs: upstream(**kwargs),
            ts_codes=[],
            trade_date=day,
            start_date=None,
            end_date=None,
        )

    yield (tcp if request.param == "pool" else pro), make
    pro.reset_dataset_cache_for_test()


@pytest.mark.parametrize("failure", [None, RuntimeError, asyncio.CancelledError])
def test_concurrent_cold_calls_share_result_or_failure(
    cache_layer, monkeypatch, failure
):
    module, make = cache_layer
    entered = threading.Event()
    release = threading.Event()
    all_waiting = threading.Event()
    lock = threading.Lock()
    waiters = 0
    calls = []
    outcomes = []

    class ObservedFuture(Future):
        def result(self, timeout=None):
            nonlocal waiters
            with lock:
                waiters += 1
                if waiters == 5:
                    all_waiting.set()
            return super().result(timeout)

    monkeypatch.setattr(module, "Future", ObservedFuture)

    def upstream(**kwargs):
        calls.append(kwargs)
        entered.set()
        assert release.wait(5), "test did not release upstream"
        if failure:
            raise failure("upstream stopped")
        return [{"trade_date": "20260910"}]

    call = make(upstream)

    def worker():
        try:
            outcomes.append(call())
        except BaseException as exc:  # noqa: BLE001 -- collect thread cancellation for assertion
            outcomes.append(exc)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(6)]
    threads[0].start()
    try:
        assert entered.wait(2)
        for thread in threads[1:]:
            thread.start()
        assert all_waiting.wait(2), "followers did not join the in-flight request"
    finally:
        release.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join(3)
    assert not any(thread.is_alive() for thread in threads)
    assert len(calls) == 1
    assert len(outcomes) == 6
    assert all(outcome is outcomes[0] for outcome in outcomes)
    if failure:
        expected = (
            tcp.TushareSkillUnavailable
            if module is tcp and failure is RuntimeError
            else failure
        )
        assert isinstance(outcomes[0], expected)
        with pytest.raises(expected):
            call()
        assert len(calls) == 2  # failure removed from in-flight table; retry can run
    else:
        assert outcomes[0] == [{"trade_date": "20260910"}]
        assert call() is outcomes[0]
        assert len(calls) == 1


def test_distinct_keys_do_not_block_each_other(cache_layer):
    _, make = cache_layer
    rendezvous = threading.Barrier(2)
    results = []

    def upstream(**kwargs):
        rendezvous.wait(timeout=2)
        return [{"trade_date": kwargs["trade_date"]}]

    call = make(upstream)

    def worker(day):
        try:
            results.append(call(day))
        except BaseException as exc:  # noqa: BLE001 -- collect thread failures for assertion
            results.append(exc)

    threads = [
        threading.Thread(target=worker, args=(day,), daemon=True)
        for day in ("20260909", "20260910")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(3)
    assert not any(thread.is_alive() for thread in threads)
    assert all(isinstance(result, list) for result in results)
    assert {result[0]["trade_date"] for result in results} == {"20260909", "20260910"}


def test_pool_ttl_zero_does_not_merge_concurrent_mutations():
    rendezvous = threading.Barrier(2)
    results = []
    calls = []

    class Client:
        def p_save(self, **kwargs):
            calls.append(kwargs)
            rendezvous.wait(timeout=2)
            return "saved"

    pool = tcp._TushareClientPool()
    pool._client = Client()

    def worker():
        try:
            results.append(pool.call("p_save", ttl=0, portfolio=[{"weight": 1}]))
        except BaseException as exc:  # noqa: BLE001 -- collect thread failures for assertion
            results.append(exc)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(3)
    assert not any(thread.is_alive() for thread in threads)
    assert results == ["saved", "saved"]
    assert len(calls) == 2
    assert pool.cache_stats()["size"] == 0
