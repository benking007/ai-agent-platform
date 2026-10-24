"""同步任务的 fail-closed 语义测试；不触网、不写默认数据库。"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import db_config
from jobs.handlers import _records_issue

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "crawl"))


def test_require_mysql_production_rejects_sqlite(monkeypatch):
    monkeypatch.setattr(db_config, "DB_TYPE", "sqlite")
    with pytest.raises(RuntimeError, match="DB_TYPE"):
        db_config.require_mysql_production("test-sync")


def test_records_issue_rejects_empty_and_stale_data():
    assert "empty" in (_records_issue([], "2026-09-01", "2026-09-02", "US AAPL") or "")
    assert "stale" in (
        _records_issue(
            [{"trade_date": "2026-09-01"}],
            "2026-09-01",
            "2026-09-02",
            "US AAPL",
        )
        or ""
    )
    assert (
        _records_issue(
            [{"trade_date": "2026-09-02"}, {"trade_date": "2026-09-01"}],
            "2026-09-01",
            "2026-09-02",
            "US AAPL",
        )
        is None
    )


def test_financial_handler_marks_partial_result_failed():
    from jobs import handlers

    calls = []

    class _Context:
        def step(self, *args, **kwargs):
            calls.append((args, kwargs))

    with pytest.raises(RuntimeError, match="partial failure: failed=2"):
        handlers._finalize_financial_job(
            _Context(), run_id="test-run", succeeded=7, failed=2
        )

    assert calls == [
        (
            ("financial_backfill",),
            {
                "status": "failed",
                "progress": 100,
                "details": {"run_id": "test-run", "succeeded": 7, "failed": 2},
            },
        )
    ]


def test_a_day_batch_does_not_write_when_auxiliary_data_is_empty(monkeypatch):
    from jobs import handlers

    class _Context:
        max_retry = 0

        def log(self, *_args, **_kwargs):
            pass

    responses = {
        "daily": [{"ts_code": "600519.SH", "trade_date": "2026-09-01"}],
        "daily_basic": [],
    }
    writes = []
    monkeypatch.setattr(
        handlers,
        "_tushare_with_retry",
        lambda _ctx, api_name, **_kwargs: responses[api_name],
    )
    monkeypatch.setattr(
        handlers,
        "_upsert_market_daily",
        lambda rows: writes.append(("kline", rows)) or len(rows),
    )
    monkeypatch.setattr(
        handlers,
        "_upsert_daily_basic",
        lambda rows: writes.append(("basic", rows)) or len(rows),
    )
    monkeypatch.setattr(
        handlers,
        "evaluate_daily_basic_column_gate",
        lambda *_args, **_kwargs: {
            "hard_fail": False,
            "result": "pass",
            "message": "",
        },
    )

    failed = []
    stats = handlers._a_day_batch(
        _Context(),
        "2026-09-01",
        {"600519.SH": 1},
        want_basic=True,
        want_adj=False,
        failed=failed,
    )

    assert stats == {"kline": 0, "basic": 0, "adj": 0, "recs": 1}
    assert writes == []
    assert failed and "daily_basic" in failed[0]


class _KlineCtx:
    max_retry = 0

    def __init__(self, params=None, cursor=None):
        self.job = {"params": dict(params or {}), "max_retry": 0}
        self._cursor = cursor or {}
        self.logs = []
        self.progresses = []
        self.saved = []

    def params(self):
        return self.job["params"]

    def cursor(self):
        return self._cursor

    def log(self, message, level="INFO", **_kwargs):
        self.logs.append((level, message))

    def progress(self, **kwargs):
        self.progresses.append(kwargs)

    def save_cursor(self, cursor):
        self.saved.append(cursor)

    def step(self, *_args, **_kwargs):
        return 0

    def should_yield(self):
        return None

    def heartbeat(self):
        return None


def _bar(ts_code: str) -> dict:
    return {
        "ts_code": ts_code,
        "trade_date": "20260930",
        "open": 1.0,
        "high": 2.0,
        "low": 0.5,
        "close": 1.5,
        "pre_close": 1.0,
        "change": 0.5,
        "pct_chg": 50.0,
        "vol": 10.0,
        "amount": 20.0,
        "pe": 8.0,
        "pe_ttm": 9.0,
        "pb": 1.2,
        "ps": 3.0,
        "dv_ratio": 1.0,
        "total_mv": 100.0,
        "circ_mv": 80.0,
        "turnover_rate": 1.5,
        "volume_ratio": 1.1,
        "adj_factor": 1.23,
    }


def _install_a_day(monkeypatch, rows):
    from jobs import handlers

    writes = []
    audits = []

    def fetch(_ctx, api_name, **_kwargs):
        return rows

    monkeypatch.setattr(handlers, "_tushare_with_retry", fetch)
    monkeypatch.setattr(
        handlers,
        "_upsert_market_daily",
        lambda payload: writes.append(("kline", payload)) or len(payload),
    )
    monkeypatch.setattr(
        handlers,
        "_upsert_daily_basic",
        lambda payload: writes.append(("basic", payload)) or len(payload),
    )
    monkeypatch.setattr(
        handlers,
        "_upsert_adj_factor",
        lambda payload: writes.append(("adj", payload)) or len(payload),
    )
    monkeypatch.setattr(
        handlers,
        "_audit_mapping_gaps",
        lambda *_args, **kwargs: audits.append(kwargs),
    )
    monkeypatch.setattr(
        handlers,
        "evaluate_daily_basic_column_gate",
        lambda *_args, **_kwargs: {
            "hard_fail": False,
            "result": "pass",
            "message": "",
        },
    )
    return writes, audits


def test_a_day_batch_writes_mapped_rows_when_some_codes_are_unmapped(monkeypatch):
    from jobs import handlers

    writes, audits = _install_a_day(
        monkeypatch,
        [_bar("600519.SH"), _bar("001246.SZ")],
    )
    failed = []
    stats = handlers._a_day_batch(
        _KlineCtx(),
        "2026-09-30",
        {"600519.SH": 7},
        want_basic=True,
        want_adj=True,
        failed=failed,
    )

    assert stats["kline"] == 1
    assert stats["basic"] == 1
    assert stats["adj"] == 1
    assert [name for name, _rows in writes] == ["kline", "basic", "adj"]
    assert all(len(rows) == 1 and rows[0][0] == 7 for _name, rows in writes)
    assert failed == ["001246.SZ", "001246.SZ", "001246.SZ"]
    assert [item["source_key"] for item in audits] == [
        "a_daily",
        "a_daily_basic",
        "adj_factor",
    ]
    assert all(item["gaps"] == ["001246.SZ"] for item in audits)
    assert all(item["mapped_count"] == 1 and item["row_count"] == 2 for item in audits)


def test_a_day_batch_does_not_upsert_when_every_code_is_unmapped(monkeypatch):
    from jobs import handlers

    writes, audits = _install_a_day(monkeypatch, [_bar("001246.SZ")])
    failed = []
    stats = handlers._a_day_batch(
        _KlineCtx(),
        "2026-09-30",
        {},
        want_basic=True,
        want_adj=True,
        failed=failed,
    )

    assert stats == {"kline": 0, "basic": 0, "adj": 0, "recs": 1}
    assert writes == []
    assert failed == ["001246.SZ"]
    assert audits == [
        {
            "source_key": "a_daily",
            "canonical_table": "market_daily_kline",
            "trade_date": "2026-09-30",
            "row_count": 1,
            "mapped_count": 0,
            "gaps": ["001246.SZ"],
        }
    ]


def test_audit_mapping_gaps_uses_partial_sink_wording(monkeypatch):
    from jobs import handlers
    import sync.canonical_sink as sink

    class _Conn:
        def commit(self):
            return None

        def close(self):
            return None

    captured = {}

    def _record(_conn, **kwargs):
        captured.update(kwargs)
        return 1

    monkeypatch.setattr(sink, "ensure_canonical_sink_schema", lambda *_a, **_k: None)
    monkeypatch.setattr(sink, "_record_audit", _record)
    monkeypatch.setattr(handlers, "get_connection", lambda: _Conn())

    handlers._audit_mapping_gaps(
        _KlineCtx(),
        source_key="a_daily",
        canonical_table="market_daily_kline",
        trade_date="2026-09-30",
        row_count=2,
        mapped_count=1,
        gaps=["001246.SZ"],
    )

    assert captured["status"] == "PARTIAL"
    assert captured["error"] == "1 rows could not be mapped/normalized"
    assert captured["skipped_count"] == 1
    assert captured["mapped_count"] == 1
    assert captured["payload"]["rows"] == [
        {
            "ts_code": "001246.SZ",
            "error": "instrument is not mapped in core_instruments",
        }
    ]


def test_incremental_partial_map_is_not_clean_success(monkeypatch):
    from jobs import handlers

    writes, audits = _install_a_day(
        monkeypatch,
        [_bar("600519.SH"), _bar("001246.SZ")],
    )
    monkeypatch.setattr(handlers, "_list_trade_dates", lambda *_a, **_k: ["2026-09-30"])
    monkeypatch.setattr(handlers, "_load_instrument_cache", lambda *_a, **_k: {"600519.SH": 7})
    ctx = _KlineCtx(
        {
            "start_date": "2026-09-30",
            "end_date": "2026-09-30",
            "markets": ["A"],
        }
    )

    with pytest.raises(RuntimeError, match="partial_fail"):
        handlers._run_kline_job(ctx, mode="incremental")

    assert [name for name, _rows in writes] == ["kline", "basic", "adj"]
    assert audits and audits[0]["gaps"] == ["001246.SZ"]
    assert ctx.saved == []
    assert ctx.progresses[-1]["cursor"]["last_trade_date"] == "2026-09-30"
    assert ctx.progresses[-1]["cursor"]["upserted"] == 1
    assert "001246.SZ" in ctx.progresses[-1]["cursor"]["failed"]


def test_incremental_all_unmapped_does_not_advance_cursor(monkeypatch):
    from jobs import handlers

    writes, _audits = _install_a_day(monkeypatch, [_bar("001246.SZ")])
    monkeypatch.setattr(handlers, "_list_trade_dates", lambda *_a, **_k: ["2026-09-30"])
    monkeypatch.setattr(handlers, "_load_instrument_cache", lambda *_a, **_k: {})
    ctx = _KlineCtx(
        {
            "start_date": "2026-09-30",
            "end_date": "2026-09-30",
            "markets": ["A"],
        }
    )

    with pytest.raises(RuntimeError, match="001246.SZ"):
        handlers._run_kline_job(ctx, mode="incremental")

    assert writes == []
    assert ctx.saved
    assert ctx.saved[-1]["last_trade_date"] is None
    assert ctx.saved[-1]["upserted"] == 0
    assert "001246.SZ" in ctx.saved[-1]["failed"]
    assert all(
        item.get("cursor", {}).get("last_trade_date") != "2026-09-30"
        for item in ctx.progresses
    )


def test_a_share_empty_symbol_does_not_fail_the_batch(monkeypatch):
    from jobs import handlers

    def fetch(_ctx, symbol, _start, _end, failed):
        if symbol == "300096.SZ":
            failed.append(f"daily {symbol} empty")
            return []
        return [_bar("600519.SH")]

    monkeypatch.setattr(handlers, "_list_trade_dates", lambda *_a, **_k: ["2026-09-30"])
    monkeypatch.setattr(
        handlers,
        "_load_instrument_cache",
        lambda *_a, **_k: {"300096.SZ": 9, "600519.SH": 7},
    )
    monkeypatch.setattr(handlers, "_fetch_symbol_kline", fetch)
    monkeypatch.setattr(handlers, "_row_from_tushare", lambda _row, iid: (iid,))
    monkeypatch.setattr(handlers, "_upsert_market_daily", lambda rows: len(rows))
    ctx = _KlineCtx(
        {
            "start_date": "2026-09-30",
            "end_date": "2026-09-30",
            "markets": ["A"],
            "ts_codes": ["300096.SZ", "600519.SH"],
            "include_basic": False,
            "include_adj": False,
        }
    )

    assert handlers._run_kline_job(ctx, mode="backfill") == "done"
    assert any("300096.SZ" in message and "跳过" in message for _level, message in ctx.logs)
    assert ctx.progresses[-1]["cursor"]["failed"] == []
    assert ctx.progresses[-1]["cursor"]["upserted"] == 1


def test_a_share_only_empty_symbol_still_finishes(monkeypatch):
    from jobs import handlers

    def fetch(_ctx, symbol, _start, _end, failed):
        failed.append(f"daily {symbol} empty")
        return []

    monkeypatch.setattr(handlers, "_list_trade_dates", lambda *_a, **_k: ["2026-09-30"])
    monkeypatch.setattr(
        handlers, "_load_instrument_cache", lambda *_a, **_k: {"300096.SZ": 9}
    )
    monkeypatch.setattr(handlers, "_fetch_symbol_kline", fetch)
    ctx = _KlineCtx(
        {
            "start_date": "2026-09-30",
            "end_date": "2026-09-30",
            "markets": ["A"],
            "ts_code": "300096.SZ",
            "include_basic": False,
            "include_adj": False,
        }
    )

    assert handlers._run_kline_job(ctx, mode="backfill") == "done"
    assert ctx.saved == []


def test_incremental_column_completeness_fail_does_not_advance_cursor(monkeypatch):
    from jobs import handlers

    writes, _audits = _install_a_day(monkeypatch, [_bar("600519.SH")])
    monkeypatch.setattr(
        handlers,
        "evaluate_daily_basic_column_gate",
        lambda *_args, **_kwargs: {
            "hard_fail": True,
            "result": "fail",
            "message": "daily_basic_columns: trade_date=2026-09-30 close=0.0",
        },
    )
    monkeypatch.setattr(handlers, "_list_trade_dates", lambda *_a, **_k: ["2026-09-30"])
    monkeypatch.setattr(handlers, "_load_instrument_cache", lambda *_a, **_k: {"600519.SH": 7})
    ctx = _KlineCtx(
        {
            "start_date": "2026-09-30",
            "end_date": "2026-09-30",
            "markets": ["A"],
        }
    )

    with pytest.raises(RuntimeError, match="daily_basic_columns"):
        handlers._run_kline_job(ctx, mode="incremental")

    assert [name for name, _rows in writes] == ["kline", "basic", "adj"]
    assert ctx.saved
    assert ctx.saved[-1]["last_trade_date"] is None
    assert "daily_basic_columns" in ctx.saved[-1]["failed"][0]
    assert all(
        item.get("cursor", {}).get("last_trade_date") != "2026-09-30"
        for item in ctx.progresses
    )


def test_incremental_ps_ttm_warn_does_not_fail_the_job(monkeypatch):
    from jobs import handlers

    writes, _audits = _install_a_day(monkeypatch, [_bar("600519.SH")])
    monkeypatch.setattr(
        handlers,
        "evaluate_daily_basic_column_gate",
        lambda *_args, **_kwargs: {
            "hard_fail": False,
            "result": "warn",
            "message": "daily_basic_columns: trade_date=2026-09-30 ps_ttm=0.98",
        },
    )
    monkeypatch.setattr(handlers, "_list_trade_dates", lambda *_a, **_k: ["2026-09-30"])
    monkeypatch.setattr(handlers, "_load_instrument_cache", lambda *_a, **_k: {"600519.SH": 7})
    ctx = _KlineCtx(
        {
            "start_date": "2026-09-30",
            "end_date": "2026-09-30",
            "markets": ["A"],
        }
    )

    assert handlers._run_kline_job(ctx, mode="incremental") == "done"
    assert [name for name, _rows in writes] == ["kline", "basic", "adj"]
    assert ctx.progresses[-1]["cursor"]["last_trade_date"] == "2026-09-30"


def test_incremental_clean_map_returns_done(monkeypatch):
    from jobs import handlers

    writes, audits = _install_a_day(monkeypatch, [_bar("600519.SH")])
    monkeypatch.setattr(handlers, "_list_trade_dates", lambda *_a, **_k: ["2026-09-30"])
    monkeypatch.setattr(handlers, "_load_instrument_cache", lambda *_a, **_k: {"600519.SH": 7})
    ctx = _KlineCtx(
        {
            "start_date": "2026-09-30",
            "end_date": "2026-09-30",
            "markets": ["A"],
        }
    )

    assert handlers._run_kline_job(ctx, mode="incremental") == "done"
    assert [name for name, _rows in writes] == ["kline", "basic", "adj"]
    assert audits == []
    assert ctx.progresses[-1]["cursor"]["last_trade_date"] == "2026-09-30"
    assert ctx.progresses[-1]["cursor"]["failed"] == []


def test_google_backfill_returns_failure_for_empty_symbol(monkeypatch):
    import scripts.backfill_us_daily_google as mod

    monkeypatch.setattr(mod, "require_mysql_production", lambda _name: None)
    monkeypatch.setattr(mod, "ensure_mirror_tables_inner", lambda: None)
    monkeypatch.setattr(
        mod, "time", SimpleNamespace(time=lambda: 0, sleep=lambda _s: None)
    )
    monkeypatch.setattr(mod.random, "uniform", lambda *_args: 0)
    monkeypatch.setattr(
        mod,
        "fetch_daily",
        lambda sym, _session: (
            [] if sym == "AAPL" else [{"trade_date": "20260901", "close": 1}]
        ),
    )
    monkeypatch.setattr(mod, "_upsert_mirror", lambda *_args, **_kwargs: 1)
    monkeypatch.setattr(
        sys, "argv", ["backfill_us_daily_google.py", "--symbols", "AAPL,MSFT"]
    )

    assert mod.main() == 1


class _FakeFrame:
    def __init__(self, rows):
        self._rows = rows
        self.empty = not rows

    def iterrows(self):
        return iter(self._rows)


def test_yahoo_retry_returns_failure_for_partial_symbols(monkeypatch, tmp_path):
    import data_mirror._cache as cache
    import scripts.retry_us_daily_yahoo as mod

    good_row = {
        "Open": 1.0,
        "High": 1.1,
        "Low": 0.9,
        "Close": 1.05,
        "Volume": 100,
    }
    good = _FakeFrame([(datetime(2026, 9, 1, tzinfo=timezone.utc), good_row)])
    empty = _FakeFrame([])

    fake_yfinance = SimpleNamespace(
        download=lambda sym, **_kwargs: good if sym == "WMT" else empty,
    )
    monkeypatch.setitem(sys.modules, "yfinance", fake_yfinance)
    monkeypatch.setattr(mod, "require_mysql_production", lambda _name: None)
    monkeypatch.setattr(mod, "yahoo_ok", lambda: True)
    monkeypatch.setattr(mod, "SYMBOLS", ["WMT", "CRM"])
    monkeypatch.setattr(mod, "DONE_MARKER", str(tmp_path / "done"))
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(cache, "ensure_mirror_tables_inner", lambda: None)
    monkeypatch.setattr(cache, "_upsert_mirror", lambda *_args, **_kwargs: 1)

    assert mod.main() == 1


def test_sentiment_popular_returns_failure_for_empty_result(monkeypatch):
    import crawl.crawl_sentiment_popular as mod

    monkeypatch.setattr(
        mod,
        "_parse_args",
        lambda: SimpleNamespace(date="2026-09-01", top_n=100, timeout=1.0),
    )
    monkeypatch.setattr(mod, "fetch_sentiment_top", lambda *_args, **_kwargs: [])

    assert mod.main() == 1


def test_sentiment_popular_returns_failure_for_malformed_partial_result(monkeypatch):
    import crawl.crawl_sentiment_popular as mod

    monkeypatch.setattr(
        mod,
        "_parse_args",
        lambda: SimpleNamespace(date="2026-09-01", top_n=100, timeout=1.0),
    )
    monkeypatch.setattr(
        mod,
        "fetch_sentiment_top",
        lambda *_args, **_kwargs: [{"symbol_code": "AAPL"}, "malformed"],
    )

    assert mod.main() == 1


def test_yp_topic_rejects_stale_response_before_write(monkeypatch):
    import crawl.crawl_yp_topic as mod

    monkeypatch.setattr(
        mod,
        "_fetch_json",
        lambda *_args, **_kwargs: {
            "stRsp": {"vThemeData": [{"effectiveTime": 20260901, "sPlateCode": "OLD"}]}
        },
    )

    with pytest.raises(RuntimeError, match="拒绝按旧数据写入"):
        mod.fetch_topics_for_date("2026-09-02")


def test_yp_topic_stages_all_stock_fetches_before_write(monkeypatch):
    import crawl.crawl_yp_topic as mod

    topics = [
        {"effectiveTime": 20260902, "sPlateCode": "A", "sPlateName": "A"},
        {"effectiveTime": 20260902, "sPlateCode": "B", "sPlateName": "B"},
    ]
    monkeypatch.setattr(mod, "fetch_topics_for_date", lambda *_args, **_kwargs: topics)

    def fetch_stocks(code, *_args, **_kwargs):
        if code == "A":
            return [{"code": "000001", "name": "A"}]
        raise RuntimeError("upstream down")

    monkeypatch.setattr(mod, "fetch_stocks_for_topic", fetch_stocks)
    writes = []
    monkeypatch.setattr(
        mod, "upsert_yp_topic_daily", lambda *_args, **_kwargs: writes.append(1)
    )

    with pytest.raises(RuntimeError, match="upstream down"):
        mod.crawl_one_date("2026-09-02")
    assert writes == []
