"""Mock-only tests for the A/HK/US Tushare financial backfill."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from core.db_connection import get_connection as open_connection
from sync import tushare_financial_backfill as backfill
from sync.canonical_sink import SHADOW_WRITE_AUDIT_DDL


def _install_db(tmp_path):
    path = str(tmp_path / "financial-backfill.db")
    conn = open_connection(path)
    conn.executescript(
        """
        CREATE TABLE mirror_hk_fina_indicator (
            ts_code TEXT NOT NULL,
            end_date TEXT NOT NULL,
            name TEXT,
            report_type TEXT,
            std_report_date TEXT,
            operate_income REAL,
            operate_income_yoy REAL,
            operate_income_qoq REAL,
            gross_profit REAL,
            gross_profit_yoy REAL,
            gross_profit_ratio REAL,
            holder_profit REAL,
            holder_profit_yoy REAL,
            basic_eps REAL,
            diluted_eps REAL,
            eps_ttm REAL,
            bps REAL,
            per_oi REAL,
            per_netcash_operate REAL,
            cached_at TEXT,
            PRIMARY KEY (ts_code, end_date)
        );
        CREATE TABLE mirror_us_fina_indicator (
            ts_code TEXT NOT NULL,
            end_date TEXT NOT NULL,
            security_name_abbr TEXT,
            report_type TEXT,
            ind_type TEXT,
            date_type TEXT,
            currency TEXT,
            notice_date TEXT,
            operate_income REAL,
            operate_income_yoy REAL,
            gross_profit REAL,
            gross_profit_yoy REAL,
            parent_holder_netprofit REAL,
            parent_holder_netprofit_yoy REAL,
            basic_eps REAL,
            diluted_eps REAL,
            gross_profit_ratio REAL,
            net_profit_ratio REAL,
            roe_avg REAL,
            roa REAL,
            cached_at TEXT,
            PRIMARY KEY (ts_code, end_date)
        );
        CREATE TABLE fundamental_fina_indicator (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            instrument_id INTEGER NOT NULL,
            end_date TEXT NOT NULL,
            ann_date TEXT,
            roe REAL,
            roa REAL,
            roe_dt REAL,
            roe_waa REAL,
            grossprofit_margin REAL,
            netprofit_margin REAL,
            ebit_of_gr REAL,
            npta REAL,
            debt_to_assets REAL,
            current_ratio REAL,
            quick_ratio REAL,
            debt_to_eqt REAL,
            inventory_turnover REAL,
            ar_turnover REAL,
            assets_turn REAL,
            ca_turn REAL,
            cashflow_ratio REAL,
            ocfps REAL,
            cfps REAL,
            fcff REAL,
            yoy_netprofit REAL,
            yoy_revenue REAL,
            netprofit_yoy REAL,
            or_yoy REAL,
            op_yoy REAL,
            equity_yoy REAL,
            basic_eps REAL,
            dt_eps REAL,
            bps REAL,
            q_roe REAL,
            cached_at TEXT,
            source TEXT,
            fetched_at TEXT,
            ingest_run_id TEXT,
            raw_hash BLOB,
            quality_status TEXT,
            UNIQUE (instrument_id, end_date)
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
            currency TEXT,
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
        """
    )
    conn.executescript(SHADOW_WRITE_AUDIT_DDL)
    conn.commit()
    conn.close()
    return path


def _factory(path):
    return lambda: open_connection(path)


def _hk_instrument():
    return backfill.Instrument(700, "00700.HK", "00700", "HK", "HKD")


def _us_instrument():
    return backfill.Instrument(701, "AAPL.US", "AAPL", "US", "USD")


def _a_instrument():
    return backfill.Instrument(702, "001232.SZ", "001232", "A", "CNY", "2026-08-04")


def _hk_indicator_raw():
    return [
        {
            "ts_code": "00700.HK",
            "end_date": "20260630",
            "report_type": "2026年中报",
            "std_report_date": "20260630",
            "currency": "HKD",
            "name": "腾讯控股",
            "roe_avg": 13.5,
            "roa": 7.1,
            "gross_profit_ratio": 52.0,
            "net_profit_ratio": 28.0,
            "debt_asset_ratio": 41.0,
            "holder_profit_yoy": 12.3,
            "operate_income_yoy": 9.8,
            "basic_eps": 6.1,
            "diluted_eps": 6.0,
            "bps": 55.5,
            "per_netcash_operate": 7.2,
        }
    ]


def _us_indicator_raw():
    return [
        {
            "ts_code": "AAPL",
            "end_date": "20260627",
            "ind_type": "Q3",
            "report_type": "2026/Q9",
            "date_type": "累计季报",
            "notice_date": "20260731",
            "currency": "美元",
            "security_name_abbr": "苹果",
            "roe_avg": 120.0,
            "roa": 25.0,
            "gross_profit_ratio": 46.0,
            "net_profit_ratio": 26.0,
            "debt_asset_ratio": 75.0,
            "speed_ratio": 0.85,
            "inventory_tr": 28.0,
            "accounts_rece_tr": 15.0,
            "total_assets_tr": 1.2,
            "parent_holder_netprofit_yoy": 11.0,
            "operate_income_yoy": 10.0,
            "basic_eps": 5.0,
            "diluted_eps": 4.9,
        }
    ]


def test_indicator_mapping_for_hk_and_us():
    hk = backfill.normalize_indicators(
        _hk_indicator_raw(),
        instrument=_hk_instrument(),
        start_date="2025-09-02",
        end_date="2026-09-02",
    )[0]
    us = backfill.normalize_indicators(
        _us_indicator_raw(),
        instrument=_us_instrument(),
        start_date="2025-09-02",
        end_date="2026-09-02",
    )[0]

    assert hk.report_type == "H1"
    assert hk.mirror["end_date"] == "20260630"
    assert hk.canonical["grossprofit_margin"] == 52.0
    assert hk.canonical["yoy_netprofit"] == hk.canonical["netprofit_yoy"] == 12.3
    assert hk.canonical["ocfps"] == 7.2
    assert us.report_type == "Q3"
    assert us.ann_date == "2026-07-31"
    assert us.canonical["quick_ratio"] == 0.85
    assert us.canonical["inventory_turnover"] == 28.0
    assert us.canonical["ar_turnover"] == 15.0


def test_statement_aggregation_maps_aliases_and_records_conflicts():
    instrument = _us_instrument()
    indicator = backfill.normalize_indicators(
        _us_indicator_raw(),
        instrument=instrument,
        start_date="2025-09-02",
        end_date="2026-09-02",
    )[0]
    raw = [
        {
            "ts_code": "AAPL",
            "end_date": "20260627",
            "ind_type": "Q3",
            "ind_name": "营业收入",
            "ind_value": 100.0,
        },
        {
            "ts_code": "AAPL",
            "end_date": "20260627",
            "ind_type": "Q3",
            "ind_name": "净利润",
            "ind_value": 21.0,
        },
        {
            "ts_code": "AAPL",
            "end_date": "20260627",
            "ind_type": "Q3",
            "ind_name": "净利润",
            "ind_value": 20.0,
        },
    ]

    row = backfill.normalize_statements(
        raw,
        endpoint="us_income",
        instrument=instrument,
        start_date="2025-09-02",
        end_date="2026-09-02",
        indicator_context={indicator.end_date: indicator},
    )[0]
    payload = json.loads(row.values["items_json"])

    assert row.report_type == "Q3"
    assert row.values["revenue"] == 100.0
    assert row.values["n_income"] == 20.0
    assert payload["conflicts"]["净利润"] == [20.0, 21.0]
    assert payload["raw_count"] == 3


def test_a_share_normalization_selects_latest_indicator_and_final_statement():
    instrument = _a_instrument()
    indicators = backfill.normalize_indicators(
        [
            {
                "ts_code": "001232.SZ",
                "ann_date": "20260716",
                "end_date": "20260630",
                "roe": 10.0,
                "eps": 0.4,
            },
            {
                "ts_code": "001232.SZ",
                "ann_date": "20260827",
                "end_date": "20260630",
                "roe": 12.0,
                "eps": 0.5,
                "eqt_yoy": 8.0,
            },
        ],
        instrument=instrument,
        start_date="1990-01-01",
        end_date="2026-09-03",
    )
    assert len(indicators) == 1
    assert indicators[0].ann_date == "2026-08-27"
    assert indicators[0].canonical["roe"] == 12.0
    assert indicators[0].canonical["basic_eps"] == 0.5
    assert indicators[0].canonical["equity_yoy"] == 8.0
    assert indicators[0].mirror == {}

    statements = backfill.normalize_statements(
        [
            {
                "ts_code": "001232.SZ",
                "ann_date": "20260827",
                "f_ann_date": "20260827",
                "end_date": "20260630",
                "report_type": "1",
                "comp_type": "1",
                "update_flag": "0",
                "revenue": 90.0,
            },
            {
                "ts_code": "001232.SZ",
                "ann_date": "20260827",
                "f_ann_date": "20260827",
                "end_date": "20260630",
                "report_type": "1",
                "comp_type": "1",
                "update_flag": "1",
                "revenue": 100.0,
                "n_income": 20.0,
                "optional_metric": float("nan"),
            },
            {
                "ts_code": "001232.SZ",
                "ann_date": "20260827",
                "end_date": "20260630",
                "report_type": "2",
                "comp_type": "1",
                "update_flag": "1",
                "revenue": 80.0,
            },
        ],
        endpoint="a_income",
        instrument=instrument,
        start_date="1990-01-01",
        end_date="2026-09-03",
        indicator_context={},
    )
    assert [(row.report_type, row.values["revenue"]) for row in statements] == [
        ("1", 100.0),
        ("2", 80.0),
    ]
    payload = json.loads(statements[0].values["items_json"])
    assert payload["source"] == "tushare"
    assert payload["raw_count"] == 2
    assert payload["selected"]["update_flag"] == "1"
    assert payload["selected"]["optional_metric"] is None
    assert backfill._json_value(b"\x00\xff") == "00ff"
    assert backfill._json_value(Decimal("12.3400")) == "12.3400"


def test_a_share_canonical_only_upserts_and_watermarks_are_idempotent(tmp_path):
    path = _install_db(tmp_path)
    instrument = _a_instrument()
    indicator_rows = backfill.normalize_indicators(
        [
            {
                "ts_code": instrument.symbol,
                "ann_date": "20260827",
                "end_date": "20260630",
                "roe": 12.0,
            }
        ],
        instrument=instrument,
        start_date="1990-01-01",
        end_date="2026-09-03",
    )
    statement_rows = backfill.normalize_statements(
        [
            {
                "ts_code": instrument.symbol,
                "ann_date": "20260827",
                "end_date": "20260630",
                "report_type": "1",
                "comp_type": "1",
                "update_flag": "1",
                "revenue": 100.0,
            }
        ],
        endpoint="a_income",
        instrument=instrument,
        start_date="1990-01-01",
        end_date="2026-09-03",
        indicator_context={},
    )
    first_indicator = backfill.write_indicator_rows(
        instrument=instrument,
        endpoint="a_fina_indicator",
        rows=indicator_rows,
        covered_through="2026-09-03",
        connection_factory=_factory(path),
        replay=True,
    )
    first_statement = backfill.write_statement_rows(
        instrument=instrument,
        endpoint="a_income",
        rows=statement_rows,
        covered_through="2026-09-03",
        connection_factory=_factory(path),
        replay=True,
    )
    assert first_indicator.mirror_upserts == first_indicator.mirror_new_keys == 0
    assert first_indicator.canonical_new_keys == 1
    assert first_statement.canonical_new_keys == 1
    assert first_indicator.replay_new_keys == first_statement.replay_new_keys == 0

    conn = open_connection(path)
    try:
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM fundamental_fina_indicator"
            ).fetchone()["n"]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM fundamental_financial_statement"
            ).fetchone()["n"]
            == 1
        )
        keys = conn.execute(
            "SELECT watermark_key FROM watermark ORDER BY watermark_key"
        ).fetchall()
        assert [row["watermark_key"] for row in keys] == [
            "a_fina_indicator::A::001232.SZ::tushare",
            "a_income::A::001232.SZ::tushare",
        ]
    finally:
        conn.close()


def test_a_share_history_fetch_splits_capped_windows():
    calls = []

    def fetch(api_name, **kwargs):
        calls.append((api_name, kwargs["start_date"], kwargs["end_date"]))
        if kwargs["start_date"] == "19900101" and kwargs["end_date"] == "19971231":
            return [{"row": i} for i in range(100)]
        return [{"row": 1}]

    instrument = backfill.Instrument(1, "000001.SZ", "000001", "A", "CNY", "2023-01-01")
    rows, _, windows = backfill.fetch_endpoint_complete(
        "a_fina_indicator",
        instrument,
        start_date="1990-01-01",
        end_date="2026-09-03",
        limiter=backfill.FixedIntervalLimiter(1_000_000),
        fetch_call=fetch,
        window_years=8,
    )
    assert calls[0] == ("fina_indicator", "19900101", "19971231")
    assert calls[1:3] == [
        ("fina_indicator", "19900101", "19931231"),
        ("fina_indicator", "19940101", "19971231"),
    ]
    assert len(calls) == 7
    assert len(rows) == len(windows) == 6


def test_indicator_and_statement_upserts_are_idempotent(tmp_path):
    path = _install_db(tmp_path)
    instrument = _hk_instrument()
    indicator_rows = backfill.normalize_indicators(
        _hk_indicator_raw(),
        instrument=instrument,
        start_date="2025-09-02",
        end_date="2026-09-02",
    )
    indicator = indicator_rows[0]
    statement_rows = backfill.normalize_statements(
        [
            {
                "ts_code": "00700.HK",
                "end_date": "20260630",
                "ind_name": "营业额",
                "ind_value": 100.0,
            },
            {
                "ts_code": "00700.HK",
                "end_date": "20260630",
                "ind_name": "净利润",
                "ind_value": 20.0,
            },
        ],
        endpoint="hk_income",
        instrument=instrument,
        start_date="2025-09-02",
        end_date="2026-09-02",
        indicator_context={indicator.end_date: indicator},
    )

    first_indicator = backfill.write_indicator_rows(
        instrument=instrument,
        endpoint="hk_fina_indicator",
        rows=indicator_rows,
        covered_through="2026-09-02",
        connection_factory=_factory(path),
        replay=True,
    )
    first_statement = backfill.write_statement_rows(
        instrument=instrument,
        endpoint="hk_income",
        rows=statement_rows,
        covered_through="2026-09-02",
        connection_factory=_factory(path),
        replay=True,
    )
    second_indicator = backfill.write_indicator_rows(
        instrument=instrument,
        endpoint="hk_fina_indicator",
        rows=indicator_rows,
        covered_through="2026-09-02",
        connection_factory=_factory(path),
    )
    second_statement = backfill.write_statement_rows(
        instrument=instrument,
        endpoint="hk_income",
        rows=statement_rows,
        covered_through="2026-09-02",
        connection_factory=_factory(path),
    )

    assert first_indicator.mirror_new_keys == first_indicator.canonical_new_keys == 1
    assert first_statement.canonical_new_keys == 1
    assert first_indicator.replay_new_keys == first_statement.replay_new_keys == 0
    assert second_indicator.mirror_new_keys == second_indicator.canonical_new_keys == 0
    assert second_statement.canonical_new_keys == 0
    conn = open_connection(path)
    try:
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM mirror_hk_fina_indicator"
            ).fetchone()["n"]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM fundamental_fina_indicator"
            ).fetchone()["n"]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM fundamental_financial_statement"
            ).fetchone()["n"]
            == 1
        )
        assert conn.execute("SELECT COUNT(*) AS n FROM watermark").fetchone()["n"] == 2
    finally:
        conn.close()


def test_watermark_failure_rolls_back_all_rows(monkeypatch, tmp_path):
    path = _install_db(tmp_path)
    instrument = _hk_instrument()
    rows = backfill.normalize_indicators(
        _hk_indicator_raw(),
        instrument=instrument,
        start_date="2025-09-02",
        end_date="2026-09-02",
    )
    monkeypatch.setattr(
        backfill,
        "advance_watermark",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("watermark failed")
        ),
    )

    with pytest.raises(RuntimeError, match="watermark failed"):
        backfill.write_indicator_rows(
            instrument=instrument,
            endpoint="hk_fina_indicator",
            rows=rows,
            covered_through="2026-09-02",
            connection_factory=_factory(path),
        )

    conn = open_connection(path)
    try:
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM mirror_hk_fina_indicator"
            ).fetchone()["n"]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM fundamental_fina_indicator"
            ).fetchone()["n"]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) AS n FROM watermark").fetchone()["n"] == 0
    finally:
        conn.close()


def test_rate_control_parameter_enforces_strict_interval():
    now = [100.0]
    sleeps = []

    def monotonic():
        return now[0]

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    limiter = backfill.FixedIntervalLimiter(30, monotonic=monotonic, sleep=sleep)
    assert limiter.interval_s == 2.0
    assert limiter.wait() == 0.0
    assert limiter.wait() == 2.0
    assert limiter.wait() == 2.0
    assert sleeps == [2.0, 2.0]


def test_rate_limit_downshifts_and_continues_without_opening_sink(tmp_path):
    calls = []
    now = [100.0]

    def clock():
        return now[0]

    def sleep(seconds):
        now[0] += seconds

    def fetch(api_name, **_kwargs):
        calls.append(api_name)
        raise RuntimeError("429 rate limit")

    limiter = backfill.GlobalAdaptiveLimiter(
        100,
        state_path=tmp_path / "limiter.json",
        clock=clock,
        sleep=sleep,
        backoff_base_s=1,
        backoff_max_s=2,
    )

    report = backfill.run_backfill(
        [_hk_instrument()],
        start_date="2025-09-02",
        end_date="2026-09-02",
        dry_run=False,
        rate_per_min=100,
        fetch_call=fetch,
        connection_factory=lambda: (_ for _ in ()).throw(AssertionError("sink opened")),
        log=None,
        limiter=limiter,
        rate_limit_retries=2,
    )

    assert calls == [
        endpoint for endpoint in backfill.ENDPOINTS["HK"] for _ in range(3)
    ]
    assert report["aborted_rate_limit"] is False
    assert report["failure_count"] == 4
    assert [event["new_rate_per_min"] for event in report["rate_limit_events"][:2]] == [
        50.0,
        20.0,
    ]
    assert all(not failure["watermark_advanced"] for failure in report["failures"])


def test_empty_responses_are_recorded_without_opening_sink_or_advancing_watermark():
    calls = []

    def fetch(api_name, **_kwargs):
        calls.append(api_name)
        return []

    report = backfill.run_backfill(
        [_hk_instrument()],
        start_date="2025-09-02",
        end_date="2026-09-02",
        dry_run=False,
        rate_per_min=1_000_000,
        fetch_call=fetch,
        connection_factory=lambda: (_ for _ in ()).throw(AssertionError("sink opened")),
        log=None,
        limiter=backfill.FixedIntervalLimiter(1_000_000),
    )

    assert calls == list(backfill.ENDPOINTS["HK"])
    assert report["failure_count"] == 4
    assert report["watermarks_advanced"] == 0
    assert all(not failure["watermark_advanced"] for failure in report["failures"])


def test_default_rate_is_100_per_minute():
    args = backfill._parse_args(["--mode", "dry-run"])
    assert backfill.DEFAULT_FINANCE_RATE_PER_MIN == 100.0
    assert args.rate_per_min == 100.0


@pytest.mark.parametrize(
    ("totals", "expected"),
    [
        ({"aborted_rate_limit": False, "failure_count": 0}, 0),
        ({"aborted_rate_limit": False, "failure_count": 1}, 1),
        ({"aborted_rate_limit": True, "failure_count": 0}, 2),
    ],
)
def test_report_exit_code_fails_closed_for_partial_results(totals, expected):
    assert backfill._report_exit_code({"totals": totals}) == expected


def test_global_limiter_recovers_one_tier_after_cooldown(tmp_path):
    now = [100.0]

    def clock():
        return now[0]

    limiter = backfill.GlobalAdaptiveLimiter(
        100,
        state_path=tmp_path / "limiter.json",
        clock=clock,
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        recovery_after_s=10,
        backoff_base_s=1,
    )
    first = limiter.on_rate_limit(
        endpoint="us_fina_indicator", attempt=0, error=RuntimeError("429")
    )
    second = limiter.on_rate_limit(
        endpoint="us_fina_indicator", attempt=1, error=RuntimeError("429")
    )
    assert (first["new_rate_per_min"], second["new_rate_per_min"]) == (50.0, 20.0)

    now[0] = 111.0
    limiter.wait()
    recovery = limiter.drain_events()
    assert recovery[-1]["kind"] == "rate_recovery"
    assert recovery[-1]["new_rate_per_min"] == 50.0


def test_phase_micro_shards_preserve_parent_order_and_size():
    hk = [backfill.Instrument(i, f"{i:05d}.HK", str(i), "HK") for i in range(1, 102)]
    us = [
        backfill.Instrument(1_000 + i, f"US{i}.US", f"US{i}", "US")
        for i in range(1, 102)
    ]
    shards = list(
        backfill.iter_phase_micro_shards({"HK": hk, "US": us}, micro_shard_size=100)
    )
    assert [shard.phase for shard in shards] == [
        "hk_indicator",
        "hk_indicator",
        "hk_statements",
        "hk_statements",
        "us_indicator",
        "us_indicator",
        "us_statements",
        "us_statements",
    ]
    assert [len(shard.instruments) for shard in shards] == [100, 1] * 4


def test_brk_b_is_verified_unsupported_and_never_advances_watermark():
    brk = backfill.Instrument(3, "BRK.B.US", "BRK.B", "US", "USD")
    report = backfill.run_backfill(
        [brk],
        start_date="2025-09-02",
        end_date="2026-09-02",
        dry_run=False,
        fetch_call=lambda *_args, **_kwargs: [],
        connection_factory=lambda: (_ for _ in ()).throw(AssertionError("sink opened")),
        log=None,
        limiter=backfill.FixedIntervalLimiter(1_000_000),
    )
    assert report["failure_count"] == 4
    assert {failure["kind"] for failure in report["failures"]} == {
        "permanent_unsupported"
    }
    assert report["watermarks_advanced"] == 0


def test_manifest_records_before_images_and_new_keys(tmp_path):
    db_path = _install_db(tmp_path)
    factory = _factory(db_path)
    rows = backfill.normalize_indicators(
        _hk_indicator_raw(),
        instrument=_hk_instrument(),
        start_date="2025-09-02",
        end_date="2026-09-02",
    )
    manifest_path = tmp_path / "repair.jsonl"
    writer = backfill.RepairManifestWriter(manifest_path, run_id="test-run")
    result = backfill.write_indicator_rows(
        instrument=_hk_instrument(),
        endpoint="hk_fina_indicator",
        rows=rows,
        covered_through="2026-09-02",
        connection_factory=factory,
        manifest_writer=writer,
        shard_id="hk_indicator-00000",
    )
    records = [json.loads(line) for line in manifest_path.read_text().splitlines()]
    prepared = next(record for record in records if record["kind"] == "prepared")
    assert result.manifest_record_id == prepared["record_id"]
    assert prepared["shard_id"] == "hk_indicator-00000"
    assert all(table["new_keys"] for table in prepared["tables"])
    assert prepared["watermark"]["before"] is None
    assert prepared["watermark"]["after_hash"]
    repair = backfill.repair_from_manifest(
        manifest_path,
        run_id="test-run",
        shard_ids=["hk_indicator-00000"],
        connection_factory=factory,
    )
    assert repair["safe_to_apply"] is True
    assert repair["new_keys_delete"] == 2
    assert repair["watermarks_delete"] == 1
    applied = backfill.repair_from_manifest(
        manifest_path,
        run_id="test-run",
        shard_ids=["hk_indicator-00000"],
        apply=True,
        confirm="REPAIR",
        connection_factory=factory,
    )
    assert applied["safe_to_apply"] is True
    conn = factory()
    try:
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM mirror_hk_fina_indicator"
            ).fetchone()["n"]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM fundamental_fina_indicator"
            ).fetchone()["n"]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) AS n FROM watermark").fetchone()["n"] == 0
    finally:
        conn.close()
