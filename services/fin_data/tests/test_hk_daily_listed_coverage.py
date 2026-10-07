"""hk_daily 完整性用 hk_basic 上市股票，不再用本次上游行数。"""

from __future__ import annotations

import sqlite3
from unittest.mock import Mock

import pytest

from core.db_connection import _SQLiteConnectionWrapper
from jobs import sync_integrity, sync_runtime
from jobs.sync_integrity import classify_hk_listed_coverage

TRADE_DATE = "2026-10-06"
# 2026-10-06 只读：上市 2793，当日 2211，覆盖 79.2%，高于 78% 的 PASS 线。
LISTED = 2793
PRESENT = 2211


def test_observed_book_passes_with_target_advisory() -> None:
    observed = classify_hk_listed_coverage(LISTED, PRESENT)
    assert observed["status"] == "PASS"
    assert observed["gap_count"] == 0
    assert observed["raw_gap_count"] == LISTED - PRESENT
    assert observed["advisory"]
    assert observed["expected_policy"] == "hk_basic list_status=L"

    assert classify_hk_listed_coverage(LISTED, 2179)["status"] == "PASS"
    just_under_pass = classify_hk_listed_coverage(LISTED, 2178)
    assert just_under_pass["status"] == "WARN"
    assert just_under_pass["gap_count"] == LISTED - 2178

    broken = classify_hk_listed_coverage(LISTED, 2000)
    assert broken["status"] == "FAIL"
    assert classify_hk_listed_coverage(None, PRESENT)["reason"] == "hk_basic_unavailable"
    assert classify_hk_listed_coverage(0, PRESENT)["reason"] == "hk_basic_listed_empty"


def _connection(*, listed: int, bars: int, with_table: bool = True) -> _SQLiteConnectionWrapper:
    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    raw.executescript(
        """
        CREATE TABLE core_trade_calendar (
          market TEXT NOT NULL, trade_date TEXT NOT NULL, is_trade_day INTEGER NOT NULL
        );
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, market TEXT NOT NULL,
          is_index INTEGER NOT NULL, asset_type TEXT, list_status TEXT,
          list_date TEXT, delist_date TEXT, instrument_type TEXT, governance_flag TEXT
        );
        CREATE TABLE market_daily_kline (
          id INTEGER PRIMARY KEY, instrument_id INTEGER NOT NULL, trade_date TEXT NOT NULL
        );
        INSERT INTO core_trade_calendar VALUES ('HK','2026-10-06',1);
        """
    )
    if with_table:
        raw.execute(
            "CREATE TABLE hk_basic (ts_code TEXT, list_status TEXT, name TEXT)"
        )
        raw.execute(
            "INSERT INTO hk_basic VALUES ('00001.HK','D','delisted')"
        )
        raw.execute("INSERT INTO hk_basic VALUES ('','L','blank')")
        for offset in range(listed):
            symbol = f"{offset + 1:05d}.HK"
            raw.execute(
                "INSERT INTO hk_basic VALUES (?, 'L', ?)",
                (symbol, symbol),
            )
            raw.execute(
                "INSERT INTO core_instruments VALUES "
                "(?, ?, 'HK', 0, 'EQUITY', 'L', NULL, NULL, 'equity', 'active')",
                (offset + 1, symbol),
            )
            if offset < bars:
                raw.execute(
                    "INSERT INTO market_daily_kline VALUES (?, ?, ?)",
                    (offset + 1, offset + 1, TRADE_DATE),
                )
        raw.execute(
            "INSERT INTO core_instruments VALUES "
            "(9000, '02800.HK', 'HK', 0, 'ETF', 'L', NULL, NULL, 'etf', 'active')"
        )
        raw.execute(
            "INSERT INTO market_daily_kline VALUES (9000, 9000, ?)",
            (TRADE_DATE,),
        )
    raw.commit()
    return _SQLiteConnectionWrapper(raw)


def _run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    listed: int,
    bars: int,
    upstream_rows: int,
    with_table: bool = True,
):
    from data_mirror import _cron

    def connect() -> _SQLiteConnectionWrapper:
        return _connection(listed=listed, bars=bars, with_table=with_table)

    monkeypatch.setattr(sync_runtime, "get_connection", connect)
    monkeypatch.setattr(sync_integrity, "get_connection", connect)
    pull = Mock(
        return_value={
            "rows_received": upstream_rows,
            "mirror_written": upstream_rows,
            "canonical_status": "ok",
            "status": "ok",
        }
    )
    monkeypatch.setattr(_cron, "pull_one_day_detailed", pull)
    advance = Mock(return_value=["hk_daily::HK::ALL::tushare"])
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    outcome = sync_runtime._legacy_mirror_refresh(
        {
            "definition_key": "hk_daily",
            "dataset": "hk_daily",
            "market": "HK",
            "params": {"sources": ["hk_daily"]},
        }
    )
    return outcome, pull, advance


def test_hk_daily_uses_listed_universe_not_upstream_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome, pull, advance = _run(
        monkeypatch, listed=LISTED, bars=PRESENT, upstream_rows=PRESENT
    )
    check = outcome.summary["integrity"]["checks"][0]
    assert outcome.status == "success"
    assert outcome.gap_count == 0
    assert check["status"] == "PASS"
    assert check["expected_rows"] == LISTED
    assert check["expected_rows"] != PRESENT
    assert check["actual_count"] == PRESENT
    assert check["upstream_rows_received"] == PRESENT
    assert check["advisory"]
    assert outcome.summary["listed_expected"] == LISTED
    assert outcome.summary["upstream_rows_received"] == PRESENT
    gap_fill = outcome.summary["hk_daily_gap_fill"]
    assert gap_fill["stopped_reason"] == "mirror_unavailable"
    assert gap_fill["recovered"] == 0
    assert gap_fill["attempted"] == 0
    assert gap_fill["still_missing"] is None
    assert outcome.summary["integrity"]["checks"][0]["gap_fill_recovered"] == 0
    assert "mirror_hk_daily" in outcome.summary["integrity"]["checks"][0]["gap_fill_note"]
    pull.assert_called_once_with("hk_daily", "20261006")
    assert "page_size" not in pull.call_args.kwargs
    advance.assert_called_once()


def test_hk_daily_warn_and_fail_block_watermark(monkeypatch: pytest.MonkeyPatch) -> None:
    warned, _pull, advance = _run(
        monkeypatch, listed=100, bars=76, upstream_rows=76
    )
    assert warned.summary["integrity"]["status"] == "WARN"
    assert warned.status == "partial"
    assert "watermarks_advanced" not in warned.summary
    advance.assert_not_called()

    failed, _pull, advance_fail = _run(
        monkeypatch, listed=100, bars=70, upstream_rows=70
    )
    assert failed.summary["integrity"]["status"] == "FAIL"
    assert failed.status == "partial"
    advance_fail.assert_not_called()


def test_hk_daily_missing_basic_does_not_pass_on_upstream_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty, _pull, advance = _run(
        monkeypatch, listed=0, bars=0, upstream_rows=50, with_table=True
    )
    assert empty.summary["integrity"]["checks"][0]["reason"] == "hk_basic_listed_empty"
    assert empty.status == "partial"
    advance.assert_not_called()

    missing, _pull, advance_missing = _run(
        monkeypatch, listed=0, bars=0, upstream_rows=50, with_table=False
    )
    assert missing.summary["integrity"]["checks"][0]["reason"] == "hk_basic_unavailable"
    advance_missing.assert_not_called()


def test_hk_daily_empty_upstream_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    monkeypatch.setattr(
        "jobs.hk_daily_gap_fill.fill_hk_daily_listed_gaps",
        lambda *_args, **_kwargs: called.append("fill"),
    )
    with pytest.raises(RuntimeError, match="upstream empty"):
        _run(monkeypatch, listed=LISTED, bars=PRESENT, upstream_rows=0)
    assert called == []


def test_hk_daily_stamps_gap_fill_without_changing_pass_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake(trade_date: str, **_kwargs: object) -> dict:
        assert trade_date == TRADE_DATE
        return {
            "recovered": 4,
            "upstream_empty": 2,
            "still_missing": 10,
            "not_attempted": 7,
            "attempted": 6,
            "stopped_reason": "budget",
            "dry_run": False,
            "note": "逐只补抓：拿到 4，上游确认无数据 2，仍缺 10",
        }

    monkeypatch.setattr("jobs.hk_daily_gap_fill.fill_hk_daily_listed_gaps", fake)
    outcome, _pull, advance = _run(
        monkeypatch, listed=LISTED, bars=PRESENT, upstream_rows=PRESENT
    )
    check = outcome.summary["integrity"]["checks"][0]
    assert outcome.status == "success"
    assert check["status"] == "PASS"
    assert check["actual_count"] == PRESENT
    assert check["gap_fill_recovered"] == 4
    assert check["gap_fill_upstream_empty"] == 2
    assert check["gap_fill_still_missing"] == 10
    assert check["gap_fill_not_attempted"] == 7
    assert check["gap_fill"]["stopped_reason"] == "budget"
    assert "拿到 4" in check["gap_fill_note"]
    assert outcome.summary["hk_daily_gap_fill"]["upstream_empty"] == 2
    advance.assert_called_once()


def test_gap_fill_precedes_integrity_under_nightly_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    seen: dict[str, object] = {}

    def fake(trade_date: str, **kwargs: object) -> dict:
        order.append("fill")
        seen["trade_date"] = trade_date
        seen["kwargs"] = kwargs
        return {
            "recovered": 0,
            "upstream_empty": 0,
            "still_missing": 1,
            "not_attempted": 1,
            "skipped_likely_inactive": 1,
            "attempted": 0,
            "stopped_reason": "complete",
            "dry_run": False,
            "note": "另有 1 只未调用",
        }

    def wrapped(*args: object, **kwargs: object):
        order.append("integrity")
        return sync_integrity.check_many(*args, **kwargs)

    monkeypatch.setattr("jobs.hk_daily_gap_fill.fill_hk_daily_listed_gaps", fake)
    monkeypatch.setattr(sync_runtime, "check_many", wrapped)
    outcome, _pull, _advance = _run(
        monkeypatch, listed=LISTED, bars=PRESENT, upstream_rows=PRESENT
    )
    assert order == ["fill", "integrity"]
    assert seen["trade_date"] == TRADE_DATE
    kwargs = seen["kwargs"]
    assert kwargs["nightly"] is True
    assert kwargs["include_inactive"] is False
    assert kwargs["connection_factory"] is sync_runtime.get_connection
    assert "budget_seconds" not in kwargs
    assert "max_codes" not in kwargs
    check = outcome.summary["integrity"]["checks"][0]
    assert check["gap_fill_skipped_likely_inactive"] == 1
    assert outcome.summary["integrity"]["status"] == "PASS"
