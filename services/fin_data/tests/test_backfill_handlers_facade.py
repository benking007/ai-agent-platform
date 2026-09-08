"""Direct-module and jobs.handlers compatibility tests for backfill handlers."""

from __future__ import annotations

import inspect

import pytest

from core.job_errors import RetryableJobError, is_retryable_job_error
from jobs import backfill_handlers, handler_utils, handlers, registry


@pytest.mark.parametrize(
    ("name", "scope"),
    (
        ("tushare_financial_backfill", "tushare_financial"),
        ("tushare_adj_factor_backfill", "tushare_adj_factor"),
        ("tushare_daily_kline_backfill", "tushare_daily_kline"),
    ),
)
def test_backfill_handler_identity_is_shared_by_direct_module_facade_and_registry(
    name: str, scope: str
) -> None:
    direct = getattr(backfill_handlers, name)
    facade = getattr(handlers, name)

    assert facade is direct
    assert registry.NAMED_HANDLERS[name] is direct
    assert registry.TYPED_HANDLERS[("backfill", scope)] is direct
    assert registry.resolve_handler(
        {"type": "backfill", "scope": scope, "params": {}}
    ) is direct
    assert direct.__name__ == name
    assert tuple(inspect.signature(direct).parameters) == ("ctx",)


class _YieldingContext:
    def __init__(self) -> None:
        self.heartbeats = 0

    def heartbeat(self) -> None:
        self.heartbeats += 1

    def should_yield(self) -> str:
        return "paused"


@pytest.mark.parametrize(
    ("helper_name", "error_type"),
    (
        (
            "_financial_cooperative_sleep",
            backfill_handlers.financial_backfill.BackfillControlYield,
        ),
        (
            "_adj_factor_cooperative_sleep",
            backfill_handlers.adj_factor_backfill.BackfillControlYield,
        ),
        (
            "_daily_kline_cooperative_sleep",
            backfill_handlers.daily_kline_backfill.BackfillControlYield,
        ),
    ),
)
def test_backfill_sleep_facades_preserve_dataset_yield_type(
    monkeypatch, helper_name: str, error_type: type[Exception]
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(handler_utils.time, "sleep", sleeps.append)
    direct = getattr(backfill_handlers, helper_name)

    assert getattr(handlers, helper_name) is direct
    ctx = _YieldingContext()
    with pytest.raises(error_type) as exc_info:
        direct(ctx, 12)

    assert exc_info.value.status == "paused"
    assert sleeps == [5.0]
    assert ctx.heartbeats == 1


def test_retryable_report_helper_is_shared_and_preserves_scheduler_semantics() -> None:
    helper = handler_utils._raise_retryable_report_failures
    assert backfill_handlers._raise_retryable_report_failures is helper
    assert handlers._raise_retryable_report_failures is helper

    report = {
        "failures": [
            {"retryable": True, "kind": "rate_limit"},
            {"retryable": False, "kind": "unsupported"},
            {"retryable": True, "kind": "transport"},
        ]
    }
    with pytest.raises(RetryableJobError, match="2 retryable") as exc_info:
        helper(report, "financial shard test-00001")

    assert is_retryable_job_error(exc_info.value)
    assert [item["kind"] for item in report["failures"]] == [
        "rate_limit",
        "unsupported",
        "transport",
    ]
