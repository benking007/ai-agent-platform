"""Paged market-day pulls: completeness, bounded retries, and one mirror write."""

from __future__ import annotations

import runpy
from unittest.mock import Mock, call

import pytest

from data_mirror import _cron
from data_mirror._cache import MirrorWriteResult
from data_mirror._schema import TUSHARE_API, US_DAILY_COLS
from jobs import rate_limit, sync_runtime


@pytest.fixture
def writer(monkeypatch: pytest.MonkeyPatch) -> Mock:
    result = MirrorWriteResult(4, 4, "ok", "paged-test", ())
    writer = Mock(return_value=result)
    monkeypatch.setattr(_cron, "_upsert_mirror_result", writer)
    return writer


@pytest.mark.parametrize("last_page", [[], [{"ts_code": "E"}]])
def test_three_pages_stop_on_empty_or_short_page_and_upsert_once(
    monkeypatch: pytest.MonkeyPatch, writer: Mock, last_page: list[dict]
) -> None:
    pages = [
        [{"ts_code": "A"}, {"ts_code": "B"}],
        [{"ts_code": "C"}, {"ts_code": "D"}],
        last_page,
    ]
    upstream = Mock(side_effect=pages)
    monkeypatch.setattr(_cron, "_tushare_call", upstream)
    result = _cron.pull_one_day_detailed("us_daily", "20260928", page_size=2)
    assert upstream.call_args_list == [
        call("us_daily", trade_date="20260928", offset=offset, limit=2)
        for offset in (0, 2, 4)
    ]
    assert result["rows_received"] == 4 + len(last_page)
    assert result["dropped_rows"] == 0
    assert result["page_rows"] == [2, 2, len(last_page)]
    assert result["mirror_written"] == result["canonical_written"] == 4
    assert result["canonical_status"] == result["status"] == "ok"
    rows = [{col: row.get(col) for col in US_DAILY_COLS} for p in pages for row in p]
    writer.assert_called_once_with("mirror_us_daily", US_DAILY_COLS, rows)


def test_max_pages_fails_without_writing_truncated_market(
    monkeypatch: pytest.MonkeyPatch, writer: Mock
) -> None:
    upstream = Mock(return_value=[{"ts_code": "A"}, {"ts_code": "B"}])
    monkeypatch.setattr(_cron, "_tushare_call", upstream)
    result = _cron.pull_one_day_detailed(
        "us_daily", "20260928", page_size=2, max_pages=3
    )
    assert upstream.call_count == 3
    assert result["status"] == "fail:RuntimeError"
    assert result["rows_received"] == 6
    assert result["page_rows"] == [2, 2, 2]
    assert result["mirror_written"] == 0
    assert result["canonical_status"] == "not_attempted"
    writer.assert_not_called()


def test_short_final_allowed_page_succeeds(
    monkeypatch: pytest.MonkeyPatch, writer: Mock
) -> None:
    monkeypatch.setattr(_cron, "_tushare_call", Mock(side_effect=[[{}], []]))
    result = _cron.pull_one_day_detailed(
        "us_daily", "20260928", page_size=1, max_pages=2
    )
    assert result["status"] == "ok"
    assert result["page_rows"] == [1, 0]
    writer.assert_called_once()


@pytest.mark.parametrize("first_page", [False, True])
def test_non_rate_limit_failure_does_not_retry_or_write(
    monkeypatch: pytest.MonkeyPatch, writer: Mock, first_page: bool
) -> None:
    responses = [OSError("upstream unavailable")]
    if not first_page:
        responses.insert(0, [{"ts_code": "A"}, {"ts_code": "B"}])
    upstream = Mock(side_effect=responses)
    monkeypatch.setattr(_cron, "_tushare_call", upstream)
    result = _cron.pull_one_day_detailed("us_daily", "20260928", page_size=2)
    assert upstream.call_count == len(responses)
    assert result["status"] == "fail:OSError"
    assert result["rows_received"] == (0 if first_page else 2)
    writer.assert_not_called()


def test_rate_limit_retries_current_page_without_duplicating_rows(
    monkeypatch: pytest.MonkeyPatch, writer: Mock
) -> None:
    upstream = Mock(side_effect=[[{"ts_code": "A"}], RuntimeError("rate limit"), []])
    sleeper = Mock()
    monkeypatch.setattr(_cron, "_tushare_call", upstream)
    monkeypatch.setattr(_cron.time, "sleep", sleeper)
    monkeypatch.setattr(_cron, "_RATE_LIMIT_RETRIES", 2)
    result = _cron.pull_one_day_detailed("us_daily", "20260928", page_size=1)
    assert [c.kwargs["offset"] for c in upstream.call_args_list] == [0, 1, 1]
    assert result["rows_received"] == 1
    assert result["page_rows"] == [1, 0]
    sleeper.assert_called_once()
    writer.assert_called_once()


def test_rate_limit_retry_budget_is_bounded(
    monkeypatch: pytest.MonkeyPatch, writer: Mock
) -> None:
    upstream = Mock(side_effect=RuntimeError("rate limit"))
    monkeypatch.setattr(_cron, "_tushare_call", upstream)
    monkeypatch.setattr(_cron.time, "sleep", Mock())
    monkeypatch.setattr(_cron, "_RATE_LIMIT_RETRIES", 2)
    result = _cron.pull_one_day_detailed("us_daily", "20260928", page_size=8000)
    assert upstream.call_count == 3
    assert result["status"] == "fail:RuntimeError"
    writer.assert_not_called()


@pytest.mark.parametrize("page_size,max_pages", [(0, 10), (-1, 10), (8000, 0)])
def test_invalid_paging_parameters_fail_before_upstream(
    monkeypatch: pytest.MonkeyPatch, writer: Mock, page_size: int, max_pages: int
) -> None:
    upstream = Mock()
    monkeypatch.setattr(_cron, "_tushare_call", upstream)
    with pytest.raises(ValueError, match="must be positive"):
        _cron.pull_one_day_detailed(
            "us_daily", "20260928", page_size=page_size, max_pages=max_pages
        )
    upstream.assert_not_called()
    writer.assert_not_called()


def test_hk_default_call_keeps_single_request_without_pagination(
    monkeypatch: pytest.MonkeyPatch, writer: Mock
) -> None:
    upstream = Mock(return_value=[{"ts_code": "00700.HK"}])
    monkeypatch.setattr(_cron, "_tushare_call", upstream)
    result = _cron.pull_one_day_detailed("hk_daily", "20260928")
    upstream.assert_called_once_with("hk_daily", trade_date="20260928")
    assert result["rows_received"] == 1
    assert "page_rows" not in result
    writer.assert_called_once()


@pytest.mark.parametrize("raw_nan", [False, True])
def test_dirty_pages_keep_raw_page_lengths_and_filter_before_upsert(
    monkeypatch: pytest.MonkeyPatch,
    writer: Mock,
    caplog: pytest.LogCaptureFixture,
    raw_nan: bool,
) -> None:
    pages = [
        [{"ts_code": "AAPL"}, {"ts_code": "NAN"}],
        [{"ts_code": float("nan")}, {"ts_code": "BRK.B"}],
        [{"ts_code": "^GSPC"}],
    ]
    upstream = Mock(side_effect=pages)
    monkeypatch.setattr(_cron, "_tushare_call", upstream)
    if raw_nan:
        # Exercise a real float NaN even if df_to_records normally scrubs it.
        monkeypatch.setattr(_cron, "_df_to_records", lambda rows: rows)
    result = _cron.pull_one_day_detailed("us_daily", "20260929", page_size=2)
    assert [c.kwargs["offset"] for c in upstream.call_args_list] == [0, 2, 4]
    assert result["page_rows"] == [2, 2, 1]
    assert result["rows_received"] == 3
    assert result["dropped_rows"] == 2
    writer.assert_called_once()
    assert [r["ts_code"] for r in writer.call_args.args[2]] == [
        "AAPL",
        "BRK.B",
        "^GSPC",
    ]
    assert caplog.messages == [
        "cron pull dropped dirty rows source=us_daily trade_date=20260929 count=2"
    ]


@pytest.mark.parametrize(
    "source,codes",
    [
        ("a_daily", ["600000.SH", "000001.SZ"]),
        ("hk_daily", ["00700.HK", "09988.HK"]),
        ("us_daily", ["AAPL", "BRK.B", "BRK-B", "^GSPC", "ABC_1", "a1"]),
    ],
)
def test_nonpaged_filters_dirty_codes_and_preserves_valid_codes(
    monkeypatch: pytest.MonkeyPatch, writer: Mock, source: str, codes: list[str]
) -> None:
    dirty = [float("nan"), None, "", " ", "nan", "NAN", "NaN", 123, "A/B", " A", "A\n"]
    upstream = Mock(return_value=[{"ts_code": code} for code in codes + dirty] + [{}])
    monkeypatch.setattr(_cron, "_tushare_call", upstream)
    monkeypatch.setattr(_cron, "_df_to_records", lambda rows: rows)
    result = _cron.pull_one_day_detailed(source, "20260929")
    upstream.assert_called_once_with(TUSHARE_API[source], trade_date="20260929")
    assert result["rows_received"] == len(codes)
    assert result["dropped_rows"] == len(dirty) + 1
    assert "page_rows" not in result
    writer.assert_called_once()
    assert [r["ts_code"] for r in writer.call_args.args[2]] == codes


def test_failed_pagination_reports_only_valid_received_rows(
    monkeypatch: pytest.MonkeyPatch, writer: Mock
) -> None:
    monkeypatch.setattr(
        _cron,
        "_tushare_call",
        Mock(return_value=[{"ts_code": "AAPL"}, {"ts_code": "NAN"}]),
    )
    result = _cron.pull_one_day_detailed(
        "us_daily", "20260929", page_size=2, max_pages=1
    )
    assert result["status"] == "fail:RuntimeError"
    assert result["rows_received"] == 1
    assert result["dropped_rows"] == 1
    assert result["page_rows"] == [2]
    writer.assert_not_called()


@pytest.mark.parametrize("all_dirty", [True, False])
def test_incremental_uses_filtered_count_and_preserves_dropped_summary(
    monkeypatch: pytest.MonkeyPatch, writer: Mock, all_dirty: bool
) -> None:
    rows = [{"ts_code": float("nan")}, {"ts_code": "NAN"}]
    if not all_dirty:
        rows.append({"ts_code": "AAPL"})
    monkeypatch.setattr(_cron, "_tushare_call", Mock(return_value=rows))
    writer.return_value = MirrorWriteResult(0, 0, "ok", "dirty-test", ())
    report = _cron.pull_one_day_detailed("us_daily", "20260929", page_size=8000)
    assert report["rows_received"] == (0 if all_dirty else 1)
    assert report["dropped_rows"] == 2
    pull = Mock(return_value=report)
    monkeypatch.setattr(_cron, "pull_one_day_detailed", pull)
    monkeypatch.setattr(sync_runtime, "get_connection", Mock(return_value=Mock()))
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        Mock(return_value={"status": "READY", "trade_date": "2026-09-29"}),
    )
    integrity = Mock(return_value={"status": "PASS", "gap_count": 0})
    advance = Mock(return_value=[])
    equity_expected = Mock(return_value=1)
    monkeypatch.setattr(sync_runtime, "check_many", integrity)
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    monkeypatch.setattr(
        sync_runtime, "count_us_daily_listed_equity_expected", equity_expected
    )
    monkeypatch.setattr(sync_runtime, "_repair_us_daily_lookback", lambda *_a, **_k: [])
    monkeypatch.setattr(
        sync_runtime,
        "assess_us_daily_coverage",
        lambda *_a, **_k: {"status": "PASS", "gap_count": 0, "upstream_short": False},
    )
    if all_dirty:
        with pytest.raises(RuntimeError, match="upstream empty"):
            sync_runtime._us_daily_incremental({"market": "US"})
        assert writer.call_args.args[2] == []
        integrity.assert_not_called()
        equity_expected.assert_not_called()
        advance.assert_not_called()
    else:
        outcome = sync_runtime._us_daily_incremental({"market": "US"})
        assert outcome.status == "success"
        assert outcome.summary["report"]["rows_received"] == 1
        assert outcome.summary["report"]["dropped_rows"] == 2
        equity_expected.assert_called_once()
        integrity.assert_called_once_with(
            ["us_daily"], "US", trade_date="2026-09-29", expected_rows=1, max_gap=50
        )
        advance.assert_called_once()
    writer.assert_called_once()
    pull.assert_called_once_with("us_daily", "20260929", page_size=8000)


@pytest.mark.parametrize("override", [False, True])
def test_daily_rate_limit_defaults_and_environment_override(
    monkeypatch: pytest.MonkeyPatch, override: bool
) -> None:
    for market in ("HK", "US"):
        key = f"FIN_DATA_RL_{market}_DAILY_INTERVAL"
        monkeypatch.delenv(key, raising=False)
        if override:
            monkeypatch.setenv(key, "2.5")
    limits = runpy.run_path(rate_limit.__file__)["RATE_LIMITS"]
    assert limits["hk_daily"] == {
        "per_min": 1,
        "min_interval": 2.5 if override else 3600.0,
    }
    assert limits["us_daily"] == {
        "per_min": 60,
        "min_interval": 2.5 if override else 1.2,
    }
