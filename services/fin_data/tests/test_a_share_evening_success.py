"""21:00 混跑只把 A 股非 ok canonical 标成 A 股失败；港股申万照常。"""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from cron.scheduler import _INCREMENTAL_CRON_META, _INCREMENTAL_SLOTS
from data_mirror import _cron
from jobs import sync_runtime


def test_incremental_dow_includes_monday_and_keeps_saturday() -> None:
    assert len(_INCREMENTAL_SLOTS) == 3
    hours = []
    for _job_id, expr in _INCREMENTAL_SLOTS:
        minute, hour, day, month, dow = expr.split()
        assert dow == "0-5"
        assert day == "*" and month == "*"
        hours.append((hour, minute))
    assert hours == [("15", "10"), ("16", "40"), ("22", "10")]
    assert _INCREMENTAL_CRON_META == "10 15 * * 0-5 / 40 16 * * 0-5 / 10 22 * * 0-5"
    assert "1-5" not in _INCREMENTAL_CRON_META


def test_a_share_failures_ignore_hk_and_sw() -> None:
    pulls = [
        {"source": "a_daily", "canonical_status": "partial"},
        {"source": "hk_daily", "canonical_status": "partial"},
        {"source": "sw_sector_daily", "canonical_status": "failed"},
        {"source": "a_daily_basic", "canonical_status": "ok"},
        {"source": "us_daily", "canonical_status": "failed"},
    ]
    failed = _cron.a_share_canonical_failures(pulls)
    assert [item["source"] for item in failed] == ["a_daily"]


def _pull(source: str, trade_date: str, **_kwargs):
    canonical = "ok"
    if source == "a_daily":
        canonical = "partial"
    elif source == "hk_daily":
        canonical = "ok"
    elif source == "sw_sector_daily":
        canonical = "partial"
    status = "ok" if canonical == "ok" else f"mirror_ok:canonical_{canonical}"
    return {
        "source": source,
        "trade_date": trade_date,
        "rows_received": 10,
        "mirror_written": 10,
        "canonical_written": 9 if canonical != "ok" else 10,
        "canonical_status": canonical,
        "status": status,
        "ingest_run_id": "run-1",
    }


def test_daily_refresh_alerts_a_share_without_failing_hk_sw(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(_cron, "ensure_mirror_tables_inner", lambda: None)
    monkeypatch.setattr(_cron, "_recent_weekdays", lambda _n: ["20260929"])
    monkeypatch.setattr(_cron, "pull_one_day_detailed", _pull)
    caplog.set_level("ERROR")
    summary = _cron.run_daily_refresh(
        sources=["a_daily", "a_daily_basic", "adj_factor", "hk_daily", "sw_sector_daily"],
        backfill_days=1,
    )
    assert summary["a_share"]["ok"] is False
    assert summary["a_share"]["watermark_advanced"] is False
    assert summary["a_share"]["failures"][0]["source"] == "a_daily"
    assert summary["hk_daily"][0]["status"] == "ok"
    assert summary["sw_sector_daily"][0]["status"] == "mirror_ok:canonical_partial"
    assert "a_share_ok" not in summary["hk_daily"][0]
    assert summary["a_daily"][0]["a_share_ok"] is False
    assert summary["a_daily_basic"][0]["a_share_ok"] is True
    assert any("alert=a_share_canonical" in record.message for record in caplog.records)


def test_daily_refresh_hk_partial_does_not_fail_a_share(monkeypatch: pytest.MonkeyPatch) -> None:
    def pull(source: str, trade_date: str, **_kwargs):
        canonical = "partial" if source == "hk_daily" else "ok"
        status = "ok" if canonical == "ok" else f"mirror_ok:canonical_{canonical}"
        return {
            "source": source,
            "trade_date": trade_date,
            "mirror_written": 4,
            "canonical_status": canonical,
            "status": status,
        }

    monkeypatch.setattr(_cron, "ensure_mirror_tables_inner", lambda: None)
    monkeypatch.setattr(_cron, "_recent_weekdays", lambda _n: ["20260929"])
    monkeypatch.setattr(_cron, "pull_one_day_detailed", pull)
    summary = _cron.run_daily_refresh(sources=["a_daily", "hk_daily"], backfill_days=1)
    assert summary["a_share"]["ok"] is True
    assert summary["a_share"]["failures"] == []
    assert summary["hk_daily"][0]["status"] == "mirror_ok:canonical_partial"


def test_a_bundle_non_ok_canonical_does_not_advance_watermark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def pull(source: str, trade_date: str, **_kwargs):
        canonical = "partial" if source == "a_daily" else "ok"
        status = "ok" if canonical == "ok" else f"mirror_ok:canonical_{canonical}"
        return {
            "source": source,
            "trade_date": trade_date,
            "rows_received": 100,
            "canonical_status": canonical,
            "status": status,
        }

    monkeypatch.setattr(_cron, "pull_one_day_detailed", pull)
    monkeypatch.setattr(sync_runtime, "get_connection", Mock)
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        Mock(return_value={"status": "READY", "trade_date": "2026-09-29"}),
    )
    monkeypatch.setattr(
        sync_runtime,
        "check_many",
        Mock(return_value={"status": "PASS", "gap_count": 0, "checks": []}),
    )
    advance = Mock(return_value=["a_daily::A::ALL::tushare"])
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    definition = {
        "definition_key": "a_eod_bundle",
        "dataset": "a_daily+a_daily_basic+adj_factor",
        "market": "A",
        "params": {"sources": ["a_daily", "a_daily_basic", "adj_factor"]},
    }
    outcome = sync_runtime._legacy_mirror_refresh(definition)
    assert outcome.status == "partial"
    assert outcome.gap_count >= 1
    assert outcome.summary["a_share_canonical_ok"] is False
    assert "watermarks_advanced" not in outcome.summary
    advance.assert_not_called()


def test_a_bundle_canonical_fail_status_does_not_advance_watermark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def pull(source: str, trade_date: str, **_kwargs):
        return {
            "source": source,
            "trade_date": trade_date,
            "rows_received": 100,
            "mirror_written": 0,
            "canonical_written": 0,
            "canonical_status": "failed",
            "status": "fail:AShareCanonicalWriteError",
        }

    monkeypatch.setattr(_cron, "pull_one_day_detailed", pull)
    monkeypatch.setattr(sync_runtime, "get_connection", Mock)
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        Mock(return_value={"status": "READY", "trade_date": "2026-09-29"}),
    )
    advance = Mock(return_value=["a_daily::A::ALL::tushare"])
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    definition = {
        "definition_key": "a_eod_bundle",
        "dataset": "a_daily+a_daily_basic+adj_factor",
        "market": "A",
        "params": {"sources": ["a_daily", "a_daily_basic", "adj_factor"]},
    }
    with pytest.raises(RuntimeError, match="upstream failure"):
        sync_runtime._legacy_mirror_refresh(definition)
    advance.assert_not_called()


def test_a_daily_basic_column_gate_marks_canonical_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from quality.a_share_gates import apply_column_gate_to_pull

    def pull(source: str, trade_date: str, **_kwargs):
        item = {
            "source": source,
            "trade_date": trade_date,
            "rows_received": 100,
            "canonical_status": "ok",
            "status": "ok",
        }
        if source == "a_daily_basic":
            item = apply_column_gate_to_pull(
                item,
                {
                    "hard_fail": True,
                    "result": "fail",
                    "message": "daily_basic_columns: trade_date=2026-09-29 close=0.0",
                },
            )
        return item

    monkeypatch.setattr(_cron, "pull_one_day_detailed", pull)
    monkeypatch.setattr(sync_runtime, "get_connection", Mock)
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        Mock(return_value={"status": "READY", "trade_date": "2026-09-29"}),
    )
    advance = Mock(return_value=["a_daily::A::ALL::tushare"])
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    definition = {
        "definition_key": "a_eod_bundle",
        "dataset": "a_daily+a_daily_basic+adj_factor",
        "market": "A",
        "params": {"sources": ["a_daily", "a_daily_basic", "adj_factor"]},
    }
    with pytest.raises(RuntimeError, match="fail:daily_basic_columns"):
        sync_runtime._legacy_mirror_refresh(definition)
    advance.assert_not_called()


def test_a_share_only_refresh_is_not_http_success_when_canonical_fails() -> None:
    failed = {"a_share": {"attempted": True, "ok": False, "watermark_advanced": False}}
    assert _cron.a_share_refresh_status_code(failed, ["a_daily"]) == 503
    assert (
        _cron.a_share_refresh_status_code(
            failed, ["a_daily", "a_daily_basic", "adj_factor"]
        )
        == 503
    )
    assert _cron.a_share_refresh_status_code(failed, ["a_daily", "hk_daily"]) == 200
    assert (
        _cron.a_share_refresh_status_code(
            {"a_share": {"attempted": True, "ok": True}},
            ["a_daily_basic"],
        )
        == 200
    )


def test_a_bundle_ok_canonical_still_advances_when_integrity_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def pull(source: str, trade_date: str, **_kwargs):
        return {
            "source": source,
            "trade_date": trade_date,
            "rows_received": 100,
            "canonical_status": "ok",
            "status": "ok",
        }

    monkeypatch.setattr(_cron, "pull_one_day_detailed", pull)
    monkeypatch.setattr(sync_runtime, "get_connection", Mock)
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        Mock(return_value={"status": "READY", "trade_date": "2026-09-29"}),
    )
    monkeypatch.setattr(
        sync_runtime,
        "check_many",
        Mock(return_value={"status": "PASS", "gap_count": 0, "checks": []}),
    )
    advance = Mock(return_value=["a_daily::A::ALL::tushare"])
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    definition = {
        "definition_key": "a_eod_bundle",
        "dataset": "a_daily+a_daily_basic+adj_factor",
        "market": "A",
        "params": {"sources": ["a_daily", "a_daily_basic", "adj_factor"]},
    }
    outcome = sync_runtime._legacy_mirror_refresh(definition)
    assert outcome.status == "success"
    advance.assert_called_once_with(definition, "2026-09-29")
    assert outcome.summary["watermarks_advanced"] == advance.return_value
