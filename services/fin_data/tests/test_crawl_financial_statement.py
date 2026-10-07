"""三大表按股票采集：mock Tushare，不访问生产库。"""

from __future__ import annotations

import json
import logging

import pytest

from crawl import crawl_financial_statement as crawl

SCHEMA = """
CREATE TABLE core_instruments (
    id INTEGER PRIMARY KEY,
    symbol TEXT,
    code TEXT,
    market TEXT,
    list_status TEXT,
    is_index INTEGER,
    asset_type TEXT,
    instrument_type TEXT,
    governance_flag TEXT
);
CREATE TABLE fundamental_financial_statement (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_id INTEGER NOT NULL,
    report_type TEXT NOT NULL,
    end_date TEXT NOT NULL,
    ann_date TEXT,
    statement_type TEXT NOT NULL,
    comp_type TEXT,
    basic_eps REAL,
    diluted_eps REAL,
    revenue REAL,
    total_revenue REAL,
    operate_profit REAL,
    n_income REAL,
    net_income REAL,
    net_income_attr REAL,
    total_assets REAL,
    total_liab REAL,
    total_hldr_eqy_exc_min_int REAL,
    n_cashflow_act REAL,
    n_cashflow_inv_act REAL,
    n_cash_flows_fnc_act REAL,
    items_json TEXT,
    cached_at TEXT,
    UNIQUE (instrument_id, report_type, end_date, statement_type)
);
CREATE TABLE watermark (
    target TEXT NOT NULL,
    source TEXT NOT NULL,
    watermark_key TEXT NOT NULL,
    watermark_value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (target, source, watermark_key)
);
CREATE TABLE text_announcement (
    id INTEGER PRIMARY KEY,
    ann_id TEXT,
    title TEXT,
    publish_date TEXT,
    instrument_id INTEGER
);
CREATE TABLE a_stock_basic (
    ts_code TEXT PRIMARY KEY,
    list_status TEXT
);
"""


def _pacer() -> crawl.IntervalPacer:
    return crawl.IntervalPacer(10_000, sleep=lambda _seconds: None)


def _install(tmp_path) -> str:
    from core.db_connection import get_connection

    path = str(tmp_path / "statements.db")
    conn = get_connection(path)
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()
    return path


def _equity(
    instrument_id: int,
    symbol: str,
    *,
    list_status: str = "L",
    instrument_type: str | None = "equity",
    asset_type: str | None = "EQUITY",
    market: str | None = None,
    is_index: int = 0,
    governance_flag: str = "active",
) -> tuple:
    code, suffix = symbol.split(".", 1)
    return (
        instrument_id,
        symbol,
        code,
        market or suffix,
        list_status,
        is_index,
        asset_type,
        instrument_type,
        governance_flag,
    )


def _seed_instruments(path: str, rows: list[tuple]) -> None:
    from core.db_connection import get_connection

    conn = get_connection(path)
    conn.executemany(
        "INSERT INTO core_instruments ("
        "id, symbol, code, market, list_status, is_index, asset_type, "
        "instrument_type, governance_flag) VALUES (?,?,?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()


def _watermark(path: str) -> str | None:
    from core.db_connection import get_connection

    conn = get_connection(path)
    row = conn.execute(
        "SELECT watermark_value FROM watermark WHERE watermark_key=%s",
        (crawl.WATERMARK_KEY,),
    ).fetchone()
    conn.close()
    if not row:
        return None
    return row["watermark_value"] if hasattr(row, "keys") else row[0]


def _statement_rows(path: str) -> list:
    from core.db_connection import get_connection

    conn = get_connection(path)
    rows = conn.execute(
        "SELECT instrument_id, statement_type, ann_date, end_date "
        "FROM fundamental_financial_statement ORDER BY statement_type"
    ).fetchall()
    conn.close()
    return [dict(row) if hasattr(row, "keys") else row for row in rows]


def _noop_sleep(_seconds: float) -> None:
    return None


def _run(path: str, start: str, end: str, **kwargs):
    kwargs.setdefault("pacer", _pacer())
    kwargs.setdefault("sleep", _noop_sleep)
    return crawl.run_ann_date_window(start, end, db_path=path, **kwargs)


def _statement_payload(ts_code: str, ann_date: str = "20260903") -> dict:
    return {
        "ts_code": ts_code,
        "ann_date": ann_date,
        "f_ann_date": ann_date,
        "end_date": "20260630",
        "report_type": "1",
        "revenue": 10.0,
        "total_assets": 20.0,
        "n_cashflow_act": 3.0,
    }


def test_statement_fetch_requires_ts_code():
    with pytest.raises(ValueError, match="ts_code"):
        crawl.fetch_statement_page("income", ann_date="20260902")


def test_dry_run_does_not_call_tushare_or_open_watermark(monkeypatch):
    def explode(*_args, **_kwargs):
        raise AssertionError("dry-run must not call tushare")

    monkeypatch.setattr(crawl, "_tushare_call", explode)
    monkeypatch.setattr(
        crawl,
        "get_connection",
        lambda *_a, **_k: pytest.fail("dry-run must not open db"),
    )
    summary = crawl.run_ann_date_window("20260902", "20260904", dry_run=True)
    assert summary["dry_run"] is True
    assert summary["days"] == 3
    assert summary["apis"]["income"]["written"] == 0
    assert summary["watermark_advanced"] is False
    assert summary["statement_apis"] == ["income", "balancesheet", "cashflow"]


def test_pacer_spaces_calls_by_per_minute_quota():
    slept: list[float] = []
    clock = {"now": 0.0}

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        clock["now"] += seconds

    pacer = crawl.IntervalPacer(60, sleep=sleep, clock=lambda: clock["now"])
    assert pacer.wait() == 0
    assert pacer.wait() == 1
    assert slept == [1.0]


def test_disclosure_date_limits_fetch_to_codes_in_window(tmp_path):
    path = _install(tmp_path)
    _seed_instruments(
        path,
        [
            _equity(1, "600519.SH"),
            _equity(2, "000001.SZ"),
            _equity(3, "510300.SH", instrument_type="etf"),
        ],
    )
    calls: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        calls.append((api_name, dict(kwargs)))
        if api_name == "disclosure_date":
            return [
                {
                    "ts_code": "600519.SH",
                    "end_date": kwargs.get("end_date"),
                    "actual_date": "20260903",
                    "ann_date": "20260801",
                },
                {
                    "ts_code": "000001.SZ",
                    "end_date": kwargs.get("end_date"),
                    "actual_date": "20260820",
                    "ann_date": "20260701",
                },
                {
                    "ts_code": "300750.SZ",
                    "end_date": kwargs.get("end_date"),
                    "actual_date": "20260903",
                },
            ]
        if api_name in crawl.STATEMENT_APIS:
            assert kwargs["ts_code"] == "600519.SH"
            assert "ann_date" not in kwargs
            assert kwargs["start_date"] == "20260902"
            assert kwargs["end_date"] == "20260904"
            return [
                _statement_payload("600519.SH", "20200101"),
                _statement_payload("600519.SH", "20260903"),
            ]
        raise AssertionError(api_name)

    crawl_calls = fake_call
    original = crawl._tushare_call
    crawl._tushare_call = crawl_calls
    try:
        summary = _run(path, "20260902", "20260904")
    finally:
        crawl._tushare_call = original

    statement_calls = [item for item in calls if item[0] in crawl.STATEMENT_APIS]
    assert {item[1]["ts_code"] for item in statement_calls} == {"600519.SH"}
    assert summary["candidate_source"] == "disclosure_date"
    assert summary["candidate_count"] == 1
    assert summary["watermark_advanced"] is True
    assert summary["watermark_value"] == "2026-09-04"
    assert _watermark(path) == "2026-09-04"
    stored = _statement_rows(path)
    assert len(stored) == 3
    assert {row["ann_date"] for row in stored} == {"2026-09-03"}
    assert "fina_indicator" not in {item[0] for item in calls}


def test_local_announcement_used_when_disclosure_unavailable(tmp_path, monkeypatch):
    path = _install(tmp_path)
    _seed_instruments(
        path,
        [
            _equity(11, "600519.SH"),
            _equity(12, "000001.SZ"),
            _equity(13, "000002.SZ"),
        ],
    )
    from core.db_connection import get_connection

    conn = get_connection(path)
    conn.executemany(
        "INSERT INTO text_announcement (id, ann_id, title, publish_date, instrument_id) "
        "VALUES (?,?,?,?,?)",
        [
            (1, "a1", "贵州茅台2026年半年度报告", "2026-09-03", 11),
            (2, "a2", "平安银行停牌公告", "2026-09-03", 12),
            (3, "a3", "万科年度报告", "2026-08-01", 13),
        ],
    )
    conn.commit()
    conn.close()
    calls: list[str] = []

    def fake_call(api_name, **kwargs):
        calls.append(api_name)
        if api_name == "disclosure_date":
            raise RuntimeError("ts_code 必填")
        if api_name == "forecast":
            raise AssertionError("local hit must not call forecast")
        return [_statement_payload(kwargs["ts_code"])]

    monkeypatch.setattr(crawl, "_tushare_call", fake_call)
    summary = _run(path, "20260902", "20260904")
    assert summary["candidate_source"] == "local_announcement"
    assert summary["candidate_count"] == 1
    assert summary["watermark_advanced"] is True
    assert "forecast" not in calls
    assert [row["instrument_id"] for row in _statement_rows(path)] == [600519, 600519, 600519]


def test_fallback_full_universe_keeps_listed_equity_only(tmp_path, monkeypatch):
    path = _install(tmp_path)
    _seed_instruments(
        path,
        [
            _equity(1, "600519.SH"),
            _equity(2, "510300.SH", instrument_type="etf", asset_type="EQUITY"),
            _equity(3, "000002.SZ", list_status="D"),
            _equity(4, "000003.SZ", list_status="P"),
            _equity(5, "00700.HK", market="HK"),
            _equity(6, "000004.SZ", governance_flag="quarantine"),
            _equity(7, "399001.SZ", instrument_type=None, asset_type="EQUITY", is_index=1),
            _equity(8, "600010.SH", instrument_type="", asset_type="A_STOCK"),
            _equity(9, "830001.BJ"),
        ],
    )
    seen: list[str] = []

    def fake_call(api_name, **kwargs):
        if api_name in {"disclosure_date", "forecast"}:
            raise RuntimeError("ts_code 必填")
        seen.append(kwargs["ts_code"])
        return [_statement_payload(kwargs["ts_code"])]

    monkeypatch.setattr(crawl, "_tushare_call", fake_call)
    summary = _run(path, "20260903", "20260903")
    assert summary["candidate_source"] == "full_universe"
    assert set(seen) == {"600519.SH", "600010.SH", "830001.BJ"}
    assert summary["watermark_advanced"] is True
    assert summary["rate_per_min"] == 10_000


def test_a_stock_basic_fallback_when_core_has_no_equity(tmp_path, monkeypatch):
    path = _install(tmp_path)
    _seed_instruments(path, [_equity(1, "510300.SH", instrument_type="etf")])
    from core.db_connection import get_connection

    conn = get_connection(path)
    conn.executemany(
        "INSERT INTO a_stock_basic (ts_code, list_status) VALUES (?,?)",
        [("600519.SH", "L"), ("000001.SZ", "D"), ("000002.SZ", "L")],
    )
    conn.commit()
    conn.close()
    seen: set[str] = set()

    def fake_call(api_name, **kwargs):
        if api_name in {"disclosure_date", "forecast"}:
            raise RuntimeError("disclosure down")
        seen.add(kwargs["ts_code"])
        return []

    monkeypatch.setattr(crawl, "_tushare_call", fake_call)
    summary = _run(path, "20260903", "20260903")
    assert summary["candidate_source"] == "full_universe"
    assert seen == {"600519.SH", "000002.SZ"}


def test_stock_failure_retries_then_skips_and_holds_watermark(tmp_path, monkeypatch):
    path = _install(tmp_path)
    _seed_instruments(path, [_equity(1, "600519.SH"), _equity(2, "000001.SZ")])
    from core.db_connection import get_connection

    conn = get_connection(path)
    conn.execute(
        "INSERT INTO fundamental_financial_statement "
        "(instrument_id, report_type, end_date, ann_date, statement_type) "
        "VALUES (600519, '1', '2026-06-30', '2026-09-01', 'income')"
    )
    conn.commit()
    conn.close()
    income_calls: list[str] = []
    sleeps: list[float] = []

    def fake_call(api_name, **kwargs):
        if api_name == "disclosure_date":
            return [
                {"ts_code": "600519.SH", "actual_date": "20260903"},
                {"ts_code": "000001.SZ", "actual_date": "20260903"},
            ]
        if api_name == "income" and kwargs["ts_code"] == "000001.SZ":
            income_calls.append(kwargs["ts_code"])
            raise RuntimeError("boom")
        return [_statement_payload(kwargs["ts_code"])]

    monkeypatch.setattr(crawl, "_tushare_call", fake_call)
    summary = _run(path, "20260902", "20260903", sleep=sleeps.append)
    assert income_calls == ["000001.SZ", "000001.SZ", "000001.SZ"]
    assert sleeps
    assert summary["watermark_advanced"] is False
    assert summary["watermark_hold_reason"] == "failure_ratio_exceeded"
    assert summary["failure_ratio_ok"] is False
    assert _watermark(path) == "2026-09-01"
    assert crawl._exit_ok(summary) is False
    assert any(row["instrument_id"] == 600519 and row["ann_date"] == "2026-09-03" for row in _statement_rows(path))


def test_failure_within_threshold_advances_with_warning(tmp_path, monkeypatch, caplog):
    path = _install(tmp_path)
    codes = [f"{600000 + i:06d}.SH" for i in range(20)]
    _seed_instruments(
        path,
        [_equity(index + 1, code) for index, code in enumerate(codes)],
    )

    def fake_call(api_name, **kwargs):
        if api_name == "disclosure_date":
            return [{"ts_code": code, "actual_date": "20260903"} for code in codes]
        if kwargs.get("ts_code") == "600000.SH" and api_name == "income":
            raise RuntimeError("one failure")
        return [_statement_payload(kwargs["ts_code"])]

    monkeypatch.setattr(crawl, "_tushare_call", fake_call)
    with caplog.at_level(logging.WARNING, logger="crawl_financial_statement"):
        summary = _run(path, "20260902", "20260903")
    assert summary["stocks"]["failed"] == 1
    assert summary["failure_ratio"] == pytest.approx(0.05)
    assert summary["watermark_advanced"] is True
    assert _watermark(path) == "2026-09-03"
    assert "600000.SH" in caplog.text
    assert "阈值" in caplog.text


def test_gap_does_not_let_partial_write_skip_watermark(tmp_path, monkeypatch):
    path = _install(tmp_path)
    _seed_instruments(path, [_equity(1, "600519.SH")])
    from core.db_connection import get_connection

    conn = get_connection(path)
    conn.execute(
        "INSERT INTO fundamental_financial_statement "
        "(instrument_id, report_type, end_date, ann_date, statement_type) "
        "VALUES (1, '1', '2026-06-30', '2026-09-01', 'income')"
    )
    conn.commit()
    conn.close()

    def fake_call(api_name, **kwargs):
        if api_name == "disclosure_date":
            return [{"ts_code": "600519.SH", "actual_date": "20261007"}]
        return [_statement_payload("600519.SH", "20261007")]

    monkeypatch.setattr(crawl, "_tushare_call", fake_call)
    summary = _run(path, "20261007", "20261007")
    assert summary["watermark_advanced"] is False
    assert summary["watermark_hold_reason"] == "gap_before_window"
    assert summary["failure_ratio_ok"] is True
    assert _watermark(path) == "2026-09-01"
    assert any(row["ann_date"] == "2026-10-07" for row in _statement_rows(path))
    assert crawl._exit_ok(summary) is True


def test_ts_codes_point_repair_does_not_advance_watermark(tmp_path, monkeypatch):
    path = _install(tmp_path)
    _seed_instruments(path, [_equity(1, "600519.SH"), _equity(2, "000001.SZ")])
    calls: list[str] = []

    def fake_call(api_name, **kwargs):
        calls.append(api_name)
        if api_name == "disclosure_date":
            raise AssertionError("explicit codes must not discover")
        return [_statement_payload(kwargs["ts_code"])]

    monkeypatch.setattr(crawl, "_tushare_call", fake_call)
    summary = _run(path, "20260902", "20260903", ts_codes=["600519.SH"])
    assert summary["candidate_source"] == "ts_codes"
    assert summary["watermark_advanced"] is False
    assert summary["watermark_hold_reason"] == "ts_codes_point_repair"
    assert _watermark(path) is None
    assert "disclosure_date" not in calls
    assert summary["stocks"]["succeeded"] == 1


def test_empty_disclosure_advances_without_statement_calls(tmp_path, monkeypatch):
    path = _install(tmp_path)
    _seed_instruments(path, [_equity(1, "600519.SH")])
    calls: list[str] = []

    def fake_call(api_name, **kwargs):
        calls.append(api_name)
        if api_name == "disclosure_date":
            return [{"ts_code": "600519.SH", "actual_date": "20260801"}]
        raise AssertionError(api_name)

    monkeypatch.setattr(crawl, "_tushare_call", fake_call)
    summary = _run(path, "20260902", "20260903")
    assert summary["candidate_count"] == 0
    assert summary["watermark_advanced"] is True
    assert _watermark(path) == "2026-09-03"
    assert set(calls) == {"disclosure_date"}


def test_rate_limit_retries_then_succeeds(tmp_path, monkeypatch):
    path = _install(tmp_path)
    _seed_instruments(path, [_equity(1, "600519.SH")])
    state = {"hits": 0}
    sleeps: list[float] = []

    def fake_call(api_name, **kwargs):
        if api_name == "disclosure_date":
            return [{"ts_code": "600519.SH", "actual_date": "20260903"}]
        if api_name == "income" and state["hits"] == 0:
            state["hits"] += 1
            raise RuntimeError("每分钟最多访问 80 次")
        return [_statement_payload(kwargs["ts_code"])]

    monkeypatch.setattr(crawl, "_tushare_call", fake_call)
    summary = _run(path, "20260903", "20260903", sleep=sleeps.append)
    assert summary["stocks"]["failed"] == 0
    assert summary["watermark_advanced"] is True
    assert sleeps and sleeps[0] >= 15


def test_main_dry_run_accepts_ts_codes(monkeypatch, capsys):
    def explode(*_args, **_kwargs):
        raise AssertionError("dry-run must not call tushare")

    monkeypatch.setattr(crawl, "_tushare_call", explode)
    code = crawl.main(
        [
            "--since",
            "20260902",
            "--until",
            "20260904",
            "--dry-run",
            "--ts-codes",
            "600519.sh,000001.SZ",
        ]
    )
    assert code == 0
    body = json.loads(capsys.readouterr().out)
    assert body["ok"] is True
    assert body["candidate_count"] == 2
    assert body["estimated_statement_calls"] == 6
    assert body["ts_codes"] == ["600519.SH", "000001.SZ"]
    assert body["watermark_advanced"] is False


def test_main_returns_nonzero_when_failure_ratio_exceeded(tmp_path, monkeypatch, capsys):
    path = _install(tmp_path)
    _seed_instruments(path, [_equity(1, "600519.SH"), _equity(2, "000001.SZ")])
    monkeypatch.setattr(crawl.time, "sleep", lambda _seconds: None)

    def fake_call(api_name, **kwargs):
        if api_name == "disclosure_date":
            return [
                {"ts_code": "600519.SH", "actual_date": "20260903"},
                {"ts_code": "000001.SZ", "actual_date": "20260903"},
            ]
        if kwargs.get("ts_code") == "000001.SZ":
            raise RuntimeError("down")
        return [_statement_payload(kwargs["ts_code"])]

    monkeypatch.setattr(crawl, "_tushare_call", fake_call)
    code = crawl.main(
        ["--since", "20260902", "--until", "20260903", "--db-path", path, "--rate-per-min", "100000"]
    )
    assert code == 1
    body = json.loads(capsys.readouterr().out)
    assert body["ok"] is False
    assert body["watermark_advanced"] is False
