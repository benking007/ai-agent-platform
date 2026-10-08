"""港股日线备用源：mock HTTP，不打外网。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from clients.hk_daily_fallback import (
    USER_AGENT,
    FallbackFetch,
    HkDailyFallbackClient,
    fetch_hk_daily_fallback,
    select_fallback,
)
from core.db_connection import get_connection
from core.symbol_utils import listed_equity_sql
from jobs.hk_daily_gap_fill import (
    NIGHTLY_BUDGET_SECONDS,
    NIGHTLY_MAX_CODES,
    fill_hk_daily_listed_gaps,
    stamp_hk_gap_fill,
)
from jobs.sync_integrity import (
    HK_LISTED_PASS_BPS,
    HK_LISTED_TARGET_BPS,
    HK_LISTED_WARN_BPS,
)
from sync.hk_daily_fallback_store import write_hk_daily_if_absent
from sync.hk_etf_daily import supplement_hk_daily_etfs


class _Http:
    def __init__(self, handler) -> None:
        self.calls: list[tuple[str, dict[str, str], float]] = []
        self.handler = handler

    def __call__(self, url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
        self.calls.append((url, dict(headers), timeout))
        return self.handler(url, self.calls)


def _client(handler, **kwargs: Any) -> tuple[HkDailyFallbackClient, _Http]:
    http = _Http(handler)
    client = HkDailyFallbackClient(
        http_get=http,
        sleeper=lambda _seconds: None,
        clock=lambda: 1_000.0,
        min_interval=0,
        attempts=kwargs.pop("attempts", 2),
        timeout=kwargs.pop("timeout", 7),
        **kwargs,
    )
    return client, http


def _em(klines: list[str], rc: int = 0) -> bytes:
    return json.dumps(
        {"rc": rc, "data": None if rc else {"code": "02800", "klines": klines}},
        ensure_ascii=False,
    ).encode()


def _tx(code: str, rows: list[list[Any]]) -> bytes:
    return json.dumps({"code": 0, "data": {f"hk{code}": {"day": rows}}}).encode()


def test_eastmoney_unadjusted_bar_rounds_volume_and_keeps_amount() -> None:
    def handler(url: str, _calls: list) -> tuple[int, bytes]:
        assert "fqt=0" in url
        assert "klt=101" in url
        assert "secid=116.02800" in url
        assert "f51" in url and "f57" in url
        assert "20260921" in url
        assert "yahoo" not in url
        return 200, _em(
            [
                "2026-09-25,10.000,10.500,11.000,9.000,100,1000.000",
                "2026-10-06,24.900,24.920,25.000,24.800,436871615.6,10866616064.000",
                "2026-10-07,1,1,1,1,1,1",
            ]
        )

    client, http = _client(handler, attempts=1)
    fetched = client.fetch("2800.HK", "20261006", "20261006")
    assert http.calls[0][1]["User-Agent"] == USER_AGENT
    assert http.calls[0][2] == 7
    assert fetched.ok is True
    assert fetched.source == "eastmoney"
    assert len(fetched.rows) == 1
    row = fetched.rows[0]
    assert row["ts_code"] == "02800.HK"
    assert row["trade_date"] == "20261006"
    assert row["open"] == 24.9
    assert row["close"] == 24.92
    assert row["high"] == 25.0
    assert row["low"] == 24.8
    assert row["vol"] == 436871616
    assert row["amount"] == 10866616064.0
    assert row["pre_close"] == 10.5
    assert row["source"] == "eastmoney"
    assert all("eastmoney.com" in call[0] or "push2his" in call[0] for call in http.calls)
    assert not any("gtimg" in call[0] for call in http.calls)


def test_eastmoney_miss_is_no_trade_and_does_not_ask_tencent() -> None:
    def handler(url: str, _calls: list) -> tuple[int, bytes]:
        return 200, _em(
            ["2026-10-02,4.700,4.710,4.710,4.700,6000,28000.000"]
        )

    client, http = _client(handler, attempts=1)
    fetched = client.fetch("00025.HK", "20261006", "20261006")
    assert fetched.ok is True
    assert fetched.no_trade is True
    assert fetched.rows == ()
    assert fetched.source == "eastmoney"
    assert not any("gtimg" in call[0] for call in http.calls)


def test_tencent_fallback_drops_zero_volume_and_nulls_amount() -> None:
    def handler(url: str, calls: list) -> tuple[int, bytes]:
        if "eastmoney" in url or "push2his" in url:
            if len(calls) == 1:
                raise TimeoutError("timed out")
            return 200, _em([], rc=102)
        assert "hk00025,day," in url
        assert "qfq" not in url.split("param=", 1)[-1]
        return 200, _tx(
            "00025",
            [
                ["2026-10-02", "4.700", "4.710", "4.710", "4.700", "6000.000"],
                ["2026-10-06", "4.640", "4.640", "4.640", "4.640", "0.000"],
            ],
        )

    client, http = _client(handler, attempts=2, eastmoney_urls=("https://push2his.eastmoney.com/api/qt/stock/kline/get",))
    fetched = client.fetch("00025.HK", "20261006", "2026-10-06")
    assert fetched.ok is True
    assert fetched.source == "tencent"
    assert fetched.no_trade is True
    assert fetched.rows == ()
    assert any(call[1]["User-Agent"] == USER_AGENT for call in http.calls)
    assert sum(1 for call in http.calls if "eastmoney" in call[0]) == 2


def test_tencent_positive_volume_is_kept_with_null_amount() -> None:
    def handler(url: str, _calls: list) -> tuple[int, bytes]:
        if "gtimg" not in url:
            return 200, b""
        return 200, _tx(
            "00700",
            [["2026-10-06", "151.700", "152.800", "152.900", "150.300", "8138624.000"]],
        )

    client, _http = _client(
        handler,
        attempts=1,
        eastmoney_urls=("https://push2his.eastmoney.com/api/qt/stock/kline/get",),
    )
    fetched = client.fetch("00700.HK", "20261006", "20261006")
    assert fetched.ok is True
    assert fetched.source == "tencent"
    assert fetched.rows[0]["vol"] == 8138624
    assert fetched.rows[0]["amount"] is None
    assert fetched.rows[0]["close"] == 152.8
    assert fetched.rows[0]["source"] == "tencent"


def test_adjusted_only_tencent_payload_is_not_written() -> None:
    def handler(url: str, _calls: list) -> tuple[int, bytes]:
        if "gtimg" not in url:
            raise OSError("reset")
        return 200, json.dumps(
            {"data": {"hk00700": {"qfqday": [["2026-10-06", "1", "1", "1", "1", "9"]]}}}
        ).encode()

    client, _http = _client(
        handler,
        attempts=1,
        eastmoney_urls=("https://push2his.eastmoney.com/api/qt/stock/kline/get",),
    )
    fetched = client.fetch("00700.HK", "20261006", "20261006")
    assert fetched.ok is False
    assert fetched.rows == ()
    assert "adjusted" in (fetched.error or "")


def test_repeated_eastmoney_failures_open_the_circuit() -> None:
    def handler(url: str, _calls: list) -> tuple[int, bytes]:
        if "gtimg" not in url:
            raise OSError("closed")
        return 200, _tx(
            "00700",
            [["2026-10-06", "1", "1", "1", "1", "3"]],
        )

    client, http = _client(
        handler,
        attempts=1,
        failure_threshold=2,
        cooldown_s=50,
        eastmoney_urls=("https://push2his.eastmoney.com/api/qt/stock/kline/get",),
    )
    assert client.fetch("00700.HK", "20261006", "20261006").source == "tencent"
    assert client.fetch("00700.HK", "20261006", "20261006").source == "tencent"
    before = sum(1 for call in http.calls if "eastmoney" in call[0])
    assert before == 2
    third = client.fetch("00700.HK", "20261006", "20261006")
    assert third.source == "tencent"
    assert sum(1 for call in http.calls if "eastmoney" in call[0]) == before


def test_rate_limit_is_named_when_both_sources_fail() -> None:
    def handler(_url: str, _calls: list) -> tuple[int, bytes]:
        return 429, b""

    client, _http = _client(
        handler,
        attempts=1,
        eastmoney_urls=("https://push2his.eastmoney.com/api/qt/stock/kline/get",),
    )
    fetched = client.fetch("00700.HK", "20261006", "20261006")
    assert fetched.ok is False
    assert "rate limit" in (fetched.error or "").lower()


def test_select_fallback_respects_injection_and_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FIN_DATA_HK_DAILY_FALLBACK", "0")
    assert select_fallback(injected=False, override=None) is None
    sentinel = lambda *_args, **_kwargs: None  # noqa: E731
    assert select_fallback(injected=False, override=sentinel) is sentinel
    monkeypatch.setenv("FIN_DATA_HK_DAILY_FALLBACK", "1")
    assert select_fallback(injected=True, override=None) is None
    assert select_fallback(injected=False, override=None) is fetch_hk_daily_fallback


def _gap_db():
    import sqlite3

    from core.db_connection import _SQLiteConnectionWrapper

    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    raw.executescript(
        """
        CREATE TABLE hk_basic (ts_code TEXT, list_status TEXT);
        CREATE TABLE mirror_hk_daily (ts_code TEXT, trade_date TEXT, close REAL, vol REAL);
        INSERT INTO hk_basic VALUES ('00002.HK','L');
        INSERT INTO hk_basic VALUES ('00005.HK','L');
        INSERT INTO hk_basic VALUES ('00001.HK','L');
        INSERT INTO mirror_hk_daily VALUES ('00001.HK','20261006',1,10);
        """
    )
    raw.commit()
    return _SQLiteConnectionWrapper(raw)


def test_gap_fill_writes_only_positive_fallback_volume() -> None:
    written: list[list[dict[str, Any]]] = []

    def fetch(_code: str, _day: str) -> list[dict[str, Any]]:
        return []

    def fallback(code: str, start: str, _end: str) -> FallbackFetch:
        if code == "00002.HK":
            return FallbackFetch(
                True,
                "eastmoney",
                (
                    {
                        "ts_code": code,
                        "trade_date": start,
                        "close": 3,
                        "vol": 10,
                        "amount": 30,
                        "source": "eastmoney",
                    },
                ),
            )
        return FallbackFetch(
            True,
            "tencent",
            (
                {
                    "ts_code": code,
                    "trade_date": start,
                    "close": 4,
                    "vol": 0,
                    "amount": None,
                    "source": "tencent",
                },
            ),
        )

    def write(rows: list[dict[str, Any]]) -> dict[str, Any]:
        written.append(rows)
        return {"mirror_written": len(rows), "canonical_status": "ok"}

    report = fill_hk_daily_listed_gaps(
        "2026-10-06",
        connection=_gap_db(),
        fetcher=fetch,
        fallback_fetch=fallback,
        writer=write,
        sleeper=lambda _seconds: None,
        limiter_wait=lambda: 0.0,
        interval_seconds=0,
    )
    assert written == [
        [
            {
                "ts_code": "00002.HK",
                "trade_date": "20261006",
                "close": 3,
                "vol": 10,
                "amount": 30,
                "source": "eastmoney",
            }
        ]
    ]
    assert report["recovered"] == 1
    assert report["fallback_recovered"] == 1
    assert report["fallback_sources"]["eastmoney"] == 1
    assert report["no_trade"] == 1
    assert report["upstream_empty"] == 0
    assert report["no_trade_sample"] == ["00005.HK"]
    assert "确认无成交 1" in report["note"]
    assert report["still_missing"] == 1


def test_gap_fill_dry_run_does_not_call_fallback() -> None:
    def fetch(*_args: object) -> list[dict[str, Any]]:
        raise AssertionError("dry-run called tushare")

    def fallback(*_args: object) -> FallbackFetch:
        raise AssertionError("dry-run called fallback")

    report = fill_hk_daily_listed_gaps(
        "2026-10-06",
        dry_run=True,
        connection=_gap_db(),
        fetcher=fetch,
        fallback_fetch=fallback,
        writer=lambda _rows: (_ for _ in ()).throw(AssertionError("wrote")),
        interval_seconds=3,
    )
    assert report["stopped_reason"] == "dry_run"
    assert report["attempted"] == 0
    assert "不调用 Tushare" in report["note"]
    assert "不调用备用源" in report["note"]
    assert "no_trade" in report["note"]


def test_nightly_budget_and_coverage_bps_stay_put() -> None:
    assert (NIGHTLY_MAX_CODES, NIGHTLY_BUDGET_SECONDS) == (240, 720.0)
    assert (HK_LISTED_PASS_BPS, HK_LISTED_WARN_BPS, HK_LISTED_TARGET_BPS) == (
        7800,
        7400,
        9000,
    )


def test_confirmed_no_trade_leaves_the_threshold_and_shrinks_the_gap() -> None:
    integrity = {
        "status": "WARN",
        "gap_count": 24,
        "checks": [
            {
                "dataset": "hk_daily",
                "status": "WARN",
                "gap_count": 24,
                "raw_gap_count": 24,
                "expected_rows": 100,
                "actual_count": 76,
                "coverage": 0.76,
            }
        ],
    }
    stamped = stamp_hk_gap_fill(
        integrity,
        {"no_trade": 10, "recovered": 1, "fallback_recovered": 1, "note": "x"},
    )
    check = stamped["checks"][0]
    assert check["status"] == "WARN"
    assert check["coverage"] == 0.76
    assert check["actual_count"] == 76
    assert check["expected_rows"] == 100
    assert check["gap_no_trade"] == 10
    assert check["raw_gap_count"] == 14
    assert check["gap_count"] == 14
    assert stamped["gap_count"] == 14
    passed = stamp_hk_gap_fill(
        {
            "status": "PASS",
            "gap_count": 0,
            "checks": [
                {
                    "dataset": "hk_daily",
                    "status": "PASS",
                    "gap_count": 0,
                    "raw_gap_count": 582,
                    "coverage": 0.792,
                }
            ],
        },
        {"no_trade": 400, "note": "x"},
    )
    assert passed["checks"][0]["status"] == "PASS"
    assert passed["checks"][0]["coverage"] == 0.792
    assert passed["checks"][0]["gap_count"] == 0
    assert passed["checks"][0]["raw_gap_count"] == 182
    assert passed["gap_count"] == 0


def _store_db(path: str) -> None:
    conn = get_connection(path)
    conn.executescript(
        """
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY,
          symbol TEXT NOT NULL,
          code TEXT NOT NULL,
          market TEXT NOT NULL,
          instrument_type TEXT,
          asset_type TEXT,
          governance_flag TEXT,
          is_index INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO core_instruments VALUES
          (1, '00700.HK', '00700', 'HK', 'equity', 'EQUITY', 'active', 0),
          (2, '02800.HK', '02800', 'HK', 'etf', 'ETF', 'active', 0);
        CREATE TABLE market_daily_kline (
          id INTEGER PRIMARY KEY,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          open REAL, high REAL, low REAL, close REAL, pre_close REAL,
          change REAL, pct_chg REAL, vol REAL, amount REAL, vwap REAL,
          cached_at TEXT, source TEXT, fetched_at TEXT, ingest_run_id TEXT,
          raw_hash BLOB, quality_status TEXT,
          UNIQUE(instrument_id, trade_date)
        );
        INSERT INTO market_daily_kline
          (id, instrument_id, trade_date, close, vol, source)
        VALUES (1, 1, '2026-10-06', 600, 10, 'tushare');
        CREATE TABLE mirror_hk_daily (
          ts_code TEXT NOT NULL,
          trade_date TEXT NOT NULL,
          open REAL, high REAL, low REAL, close REAL, pre_close REAL,
          change REAL, pct_chg REAL, vol REAL, amount REAL,
          PRIMARY KEY (ts_code, trade_date)
        );
        INSERT INTO mirror_hk_daily
          (ts_code, trade_date, close, vol)
        VALUES ('00700.HK', '20261006', 600, 10);
        """
    )
    conn.commit()
    conn.close()


def _bar(symbol: str, day: str, close: float, source: str) -> dict[str, Any]:
    return {
        "ts_code": symbol,
        "trade_date": day,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "pre_close": None,
        "change": None,
        "pct_chg": None,
        "vol": 100,
        "amount": None if source == "tencent" else 1000,
        "source": source,
    }


def test_fallback_insert_does_not_replace_tushare_or_retype_etf(tmp_path) -> None:
    path = str(tmp_path / "bars.db")
    _store_db(path)
    factory = lambda: get_connection(path)  # noqa: E731
    skipped = write_hk_daily_if_absent(
        [_bar("00700.HK", "20261006", 1, "eastmoney")],
        connection_factory=factory,
    )
    assert skipped["mirror_written"] == 0
    assert skipped["skipped_existing"] == 1
    conn = get_connection(path)
    kept = conn.execute(
        "SELECT close, source FROM mirror_hk_daily WHERE ts_code='00700.HK'"
    ).fetchone()
    assert kept["close"] == 600
    assert kept["source"] is None
    canonical = conn.execute(
        "SELECT source FROM market_daily_kline WHERE instrument_id=1"
    ).fetchone()
    assert canonical["source"] == "tushare"
    conn.close()

    written = write_hk_daily_if_absent(
        [_bar("02800.HK", "20261006", 24.92, "eastmoney")],
        connection_factory=factory,
    )
    assert written["mirror_written"] == 1
    assert written["canonical_status"] == "ok"
    conn = get_connection(path)
    etf = conn.execute(
        "SELECT close, vol, amount, source FROM mirror_hk_daily WHERE ts_code='02800.HK'"
    ).fetchone()
    assert etf["close"] == 24.92
    assert etf["vol"] == 100
    assert etf["amount"] == 1000
    assert etf["source"] == "eastmoney"
    kinds = {
        row["symbol"]: row["instrument_type"]
        for row in conn.execute("SELECT symbol, instrument_type FROM core_instruments")
    }
    assert kinds["02800.HK"] == "etf"
    assert kinds["00700.HK"] == "equity"
    equity = conn.execute(
        "SELECT COUNT(DISTINCT t.instrument_id) AS c FROM market_daily_kline t "
        "JOIN core_instruments i ON i.id=t.instrument_id "
        f"WHERE {listed_equity_sql('i')}"
    ).fetchone()["c"]
    assert equity == 1
    line = conn.execute(
        "SELECT source FROM market_daily_kline WHERE instrument_id=2"
    ).fetchone()
    assert line["source"] == "eastmoney"
    conn.close()

    # 红K 只保留上市个股代码。这里不 import crawl（该模块依赖 pandas，CI 不装）。
    rows = [
        {"ts_code": "00700.HK", "trade_date": "20261006", "close": 11},
        {"ts_code": "02800.HK", "trade_date": "20261006", "close": 30},
    ]
    equity = {"00700.HK"}
    kept_rows = [
        row for row in rows if str(row.get("ts_code") or "").strip().upper() in equity
    ]
    assert {row["ts_code"] for row in kept_rows} == {"00700.HK"}


def test_etf_empty_tushare_uses_fallback_and_keeps_type(tmp_path) -> None:
    path = str(tmp_path / "etf.db")
    conn = get_connection(path)
    conn.executescript(
        """
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY,
          symbol TEXT NOT NULL,
          code TEXT NOT NULL,
          market TEXT NOT NULL,
          instrument_type TEXT,
          asset_type TEXT,
          governance_flag TEXT,
          is_index INTEGER NOT NULL DEFAULT 0,
          list_status TEXT
        );
        INSERT INTO core_instruments VALUES
          (1, '02800.HK', '02800', 'HK', 'etf', 'ETF', 'active', 0, 'L'),
          (2, '03010.HK', '03010', 'HK', 'etf', 'ETF', 'quarantine', 0, 'L');
        CREATE TABLE market_daily_kline (
          instrument_id INTEGER, trade_date TEXT, close REAL
        );
        """
    )
    conn.commit()
    conn.close()
    written: list[dict[str, Any]] = []

    def fetch(_api: str, **_kwargs: Any) -> list[dict[str, Any]]:
        return []

    def fallback(symbol: str, start: str, _end: str) -> FallbackFetch:
        assert symbol == "02800.HK"
        return FallbackFetch(
            True,
            "tencent",
            (
                {
                    "ts_code": symbol,
                    "trade_date": start,
                    "open": 24.9,
                    "high": 25,
                    "low": 24.8,
                    "close": 24.92,
                    "vol": 100,
                    "amount": None,
                    "source": "tencent",
                },
            ),
        )

    report = supplement_hk_daily_etfs(
        "20261006",
        connection_factory=lambda: get_connection(path),
        fetch_call=fetch,
        fallback_fetch=fallback,
        write_rows=lambda rows: written.extend(rows) or len(rows),
        sleeper=lambda _seconds: None,
        limiter_wait=lambda: 0.0,
    )
    assert report["instrument_type"] == "etf"
    assert report["tushare_empty"] == 1
    assert report["written"] == 1
    assert report["no_trade"] == 0
    assert written[0]["source"] == "tencent"
    assert written[0]["amount"] is None
    conn = get_connection(path)
    assert conn.execute(
        "SELECT instrument_type FROM core_instruments WHERE symbol='02800.HK'"
    ).fetchone()["instrument_type"] == "etf"
    conn.close()
