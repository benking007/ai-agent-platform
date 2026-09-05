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
