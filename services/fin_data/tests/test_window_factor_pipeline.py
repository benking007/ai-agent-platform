"""窗口因子预热落盘、幂等、原子写与查询接线（小 lookback，不跑 320 日全量）。"""

from __future__ import annotations

import gzip
import json
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core._timeutil import BJ_TZ
from factors.pro_tech_factors import reset_dataset_cache_for_test
from factors.service import (
    FactorCacheStore,
    FactorCatalog,
    FactorError,
    TushareFactorService,
)
from factors.window_factor_store import (
    atomic_write_json_gz,
    bars_path,
    read_bars,
    read_values,
    values_exist,
    values_path,
    write_bars,
    write_values,
)
from factors.window_factors import WINDOW_FACTOR_KEYS, algo_version
from factors.window_pipeline import (
    WarmWindowError,
    backfill_window_factors,
    compute_values_for_date,
    compute_window_values,
    load_listed_a_share_codes,
    warm_window_factors,
)
from routes import tushare_factor_routes
from scripts.warm_window_factors import main as warm_main

NOW = datetime(2026, 9, 9, 15, 0, tzinfo=BJ_TZ)


@pytest.fixture(autouse=True)
def _low_bar_floor(monkeypatch):
    """生产阈值约 4000。这里的夹具市场只有两只股票。"""

    monkeypatch.setenv("FIN_DATA_WINDOW_MIN_BAR_ROWS", "1")
PRODUCTION_TUSHARE_CATALOG = (
    Path(__file__).resolve().parents[1] / "factors" / "tushare_factor_catalog.json"
)
SESSIONS = ["20260907", "20260908", "20260909"]


def _trade_cal_payload():
    return [{"cal_date": day, "is_open": 1} for day in SESSIONS]


def _pro_row(ts_code: str, trade_date: str, **fields):
    close = fields.get("close", fields.get("close_qfq", 10.0))
    high = fields.get("high", fields.get("high_qfq", 11.0))
    low = fields.get("low", fields.get("low_qfq", 9.0))
    return {
        "ts_code": ts_code,
        "trade_date": trade_date,
        "close": close,
        "high": high,
        "low": low,
        "close_qfq": fields.get("close_qfq", close),
        "high_qfq": fields.get("high_qfq", high),
        "low_qfq": fields.get("low_qfq", low),
        "vol": fields.get("vol", 1000.0),
        "rsi_qfq_12": fields.get("rsi_qfq_12", 50.0),
        "macd_qfq": fields.get("macd_qfq", 1.0),
        "macd_dif_qfq": fields.get("macd_dif_qfq", 2.0),
        "macd_dea_qfq": fields.get("macd_dea_qfq", 1.0),
        "obv_qfq": fields.get("obv_qfq", 100.0),
        "vr_qfq": fields.get("vr_qfq", 80.0),
        **fields,
    }


def _market_rows(session: str) -> list[dict]:
    return [
        _pro_row(
            "000001.SZ",
            session,
            close_qfq=10.0,
            macd_dif_qfq=1.0 if session == "20260907" else 3.0,
            macd_dea_qfq=2.0,
        ),
        _pro_row(
            "600519.SH",
            session,
            close_qfq=20.0,
            macd_dif_qfq=0.5 if session == "20260907" else 4.0,
            macd_dea_qfq=1.0,
        ),
    ]


def _call_fn_factory(calls: list):
    def call_fn(api_name, **kwargs):
        calls.append((api_name, dict(kwargs)))
        if api_name == "trade_cal":
            return _trade_cal_payload()
        if api_name == "stk_factor_pro":
            session = kwargs.get("trade_date")
            return _market_rows(session or "20260909")
        if api_name == "adj_factor":
            session = kwargs.get("trade_date") or "20260909"
            return [
                {"ts_code": "000001.SZ", "trade_date": session, "adj_factor": 1.0},
                {"ts_code": "600519.SH", "trade_date": session, "adj_factor": 1.0},
            ]
        raise AssertionError(f"unexpected api {api_name}")

    return call_fn


def _stamp_values(root: Path, trade_date: str, generated_at: str) -> None:
    payload = read_values(trade_date, root)
    assert payload is not None
    payload["generated_at"] = generated_at
    atomic_write_json_gz(values_path(trade_date, root), payload)


def _seed_values(root: Path, trade_date: str, by_code: dict[str, float]) -> None:
    items = {}
    for ts_code, value in by_code.items():
        items[ts_code] = {key: None for key in WINDOW_FACTOR_KEYS}
        items[ts_code]["dist_to_252d_high"] = value
    write_values(trade_date, items, root=root)


def _make_client(tmp_path: Path, call_fn, monkeypatch) -> TestClient:
    reset_dataset_cache_for_test()
    monkeypatch.setenv("FIN_DATA_WINDOW_DIR", str(tmp_path))
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_bytes(PRODUCTION_TUSHARE_CATALOG.read_bytes())
    service = TushareFactorService(
        FactorCatalog(catalog_path, call_fn=call_fn),
        FactorCacheStore(str(tmp_path / "factor-cache.db")),
        call_fn=call_fn,
        sleep_fn=lambda _seconds: None,
        now_fn=lambda: NOW,
    )
    tushare_factor_routes._service = service
    app = FastAPI()
    app.include_router(tushare_factor_routes.router)
    return TestClient(app)


def test_warm_small_lookback_writes_bars_and_values(tmp_path):
    calls: list = []
    payload = warm_window_factors(
        trade_date="20260909",
        lookback=3,
        bootstrap=True,
        root=tmp_path,
        call_fn=_call_fn_factory(calls),
    )
    assert payload["ok"] is True
    assert payload["date"] == "20260909"
    assert payload["algo_version"] == algo_version
    assert payload["row_count"] == 2
    assert payload["bar_days"] == 3
    assert payload["bars_fetched"] == 3
    assert payload["values_written"] is True
    assert payload["upstream_calls"] >= 4  # trade_cal + 3 stk_factor_pro
    for session in SESSIONS:
        assert bars_path(session, tmp_path).is_file()
    values = read_values("20260909", tmp_path)
    assert values is not None
    assert values["algo_version"] == "combo_tech_v1"
    assert values["date"] == "20260909"
    assert values["row_count"] == 2
    assert "generated_at" in values
    assert "missing_count" in values
    assert set(values["items"]) == {"000001.SZ", "600519.SH"}
    assert set(values["items"]["600519.SH"]) == set(WINDOW_FACTOR_KEYS)


def test_warm_idempotent_skips_existing(tmp_path):
    calls1: list = []
    first = warm_window_factors(
        trade_date="20260909",
        lookback=3,
        bootstrap=True,
        root=tmp_path,
        call_fn=_call_fn_factory(calls1),
    )
    stamp = read_values("20260909", tmp_path)["generated_at"]
    reset_dataset_cache_for_test()
    calls2: list = []
    second = warm_window_factors(
        trade_date="20260909",
        lookback=3,
        bootstrap=True,
        root=tmp_path,
        call_fn=_call_fn_factory(calls2),
    )
    assert second["ok"] is True
    assert second["idempotent"] is True
    assert second["values_written"] is False
    assert second["bars_fetched"] == 0
    assert second["bars_skipped"] == 3
    assert sum(1 for name, _ in calls2 if name == "stk_factor_pro") == 0
    assert read_values("20260909", tmp_path)["generated_at"] == stamp
    assert first["values_written"] is True


def test_warm_without_bootstrap_refuses_full_gap(tmp_path):
    with pytest.raises(WarmWindowError) as exc:
        warm_window_factors(
            trade_date="20260909",
            lookback=3,
            bootstrap=False,
            root=tmp_path,
            call_fn=_call_fn_factory([]),
        )
    assert exc.value.code == "bootstrap_required"


def test_force_recomputes_values_without_treating_bars_as_missing(tmp_path):
    first = warm_window_factors(
        trade_date="20260909",
        lookback=3,
        bootstrap=True,
        root=tmp_path,
        call_fn=_call_fn_factory([]),
    )
    _stamp_values(tmp_path, "20260909", "2000-01-01T00:00:00+08:00")
    reset_dataset_cache_for_test()
    calls: list = []
    second = warm_window_factors(
        trade_date="20260909",
        lookback=3,
        bootstrap=False,
        force=True,
        root=tmp_path,
        call_fn=_call_fn_factory(calls),
    )
    assert first["values_written"] is True
    assert second["ok"] is True
    assert second["values_written"] is True
    assert second["bars_fetched"] == 0
    assert second["bars_skipped"] == 3
    assert sum(1 for name, _ in calls if name == "stk_factor_pro") == 0
    assert (
        read_values("20260909", tmp_path)["generated_at"] != "2000-01-01T00:00:00+08:00"
    )
    for session in SESSIONS:
        assert bars_path(session, tmp_path).is_file()


def test_force_still_fetches_only_actually_missing_bars(tmp_path):
    warm_window_factors(
        trade_date="20260909",
        lookback=3,
        bootstrap=True,
        root=tmp_path,
        call_fn=_call_fn_factory([]),
    )
    bars_path(SESSIONS[0], tmp_path).unlink()
    reset_dataset_cache_for_test()
    calls: list = []
    payload = warm_window_factors(
        trade_date="20260909",
        lookback=3,
        bootstrap=False,
        force=True,
        root=tmp_path,
        call_fn=_call_fn_factory(calls),
    )
    assert payload["ok"] is True
    assert payload["bars_fetched"] == 1
    assert payload["bars_skipped"] == 2
    assert payload["values_written"] is True
    assert sum(1 for name, _ in calls if name == "stk_factor_pro") == 1
    assert bars_path(SESSIONS[0], tmp_path).is_file()


def test_backfill_range_writes_daily_values(tmp_path):
    reset_dataset_cache_for_test()
    calls: list = []
    payload = backfill_window_factors(
        start_date="20260908",
        end_date="20260909",
        lookback=2,
        bootstrap=True,
        root=tmp_path,
        call_fn=_call_fn_factory(calls),
    )
    assert payload["ok"] is True
    assert payload["mode"] == "backfill"
    assert payload["from"] == "20260908"
    assert payload["to"] == "20260909"
    assert payload["target_days"] == 2
    assert payload["days_written"] == 2
    assert payload["days_skipped"] == 0
    assert payload["bars_loaded"] == 3
    assert payload["bar_days"] == 3
    assert payload["bars_fetched"] == 3
    assert values_exist("20260908", tmp_path)
    assert values_exist("20260909", tmp_path)
    assert not values_exist("20260907", tmp_path)
    assert sum(1 for name, _ in calls if name == "stk_factor_pro") == 3
    assert sum(1 for name, _ in calls if name == "trade_cal") == 1
    day_08 = read_values("20260908", tmp_path)
    day_09 = read_values("20260909", tmp_path)
    assert day_08 is not None and day_09 is not None
    assert day_08["row_count"] == 2
    assert day_09["row_count"] == 2
    assert set(day_09["items"]["600519.SH"]) == set(WINDOW_FACTOR_KEYS)


def test_backfill_idempotent_skips_existing_days(tmp_path):
    first = backfill_window_factors(
        start_date="20260908",
        end_date="20260909",
        lookback=2,
        bootstrap=True,
        root=tmp_path,
        call_fn=_call_fn_factory([]),
    )
    stamp = read_values("20260909", tmp_path)["generated_at"]
    reset_dataset_cache_for_test()
    calls: list = []
    second = backfill_window_factors(
        start_date="20260908",
        end_date="20260909",
        lookback=2,
        bootstrap=True,
        root=tmp_path,
        call_fn=_call_fn_factory(calls),
    )
    assert first["days_written"] == 2
    assert second["ok"] is True
    assert second["idempotent"] is True
    assert second["days_written"] == 0
    assert second["days_skipped"] == 2
    assert second["bars_fetched"] == 0
    assert sum(1 for name, _ in calls if name == "stk_factor_pro") == 0
    assert read_values("20260909", tmp_path)["generated_at"] == stamp


def test_backfill_force_rewrites_values_not_bars(tmp_path):
    backfill_window_factors(
        start_date="20260908",
        end_date="20260909",
        lookback=2,
        bootstrap=True,
        root=tmp_path,
        call_fn=_call_fn_factory([]),
    )
    _stamp_values(tmp_path, "20260908", "2000-01-01T00:00:00+08:00")
    reset_dataset_cache_for_test()
    calls: list = []
    payload = backfill_window_factors(
        start_date="20260908",
        end_date="20260909",
        lookback=2,
        bootstrap=False,
        force=True,
        root=tmp_path,
        call_fn=_call_fn_factory(calls),
    )
    assert payload["days_written"] == 2
    assert payload["days_skipped"] == 0
    assert payload["bars_fetched"] == 0
    assert sum(1 for name, _ in calls if name == "stk_factor_pro") == 0
    assert (
        read_values("20260908", tmp_path)["generated_at"] != "2000-01-01T00:00:00+08:00"
    )


def test_backfill_without_bootstrap_refuses_full_gap(tmp_path):
    with pytest.raises(WarmWindowError) as exc:
        backfill_window_factors(
            start_date="20260908",
            end_date="20260909",
            lookback=2,
            bootstrap=False,
            root=tmp_path,
            call_fn=_call_fn_factory([]),
        )
    assert exc.value.code == "bootstrap_required"
    assert exc.value.payload["missing_bar_days"] == 3


def test_backfill_reads_each_bar_file_once_after_ensure(tmp_path, monkeypatch):
    backfill_window_factors(
        start_date="20260908",
        end_date="20260909",
        lookback=2,
        bootstrap=True,
        root=tmp_path,
        call_fn=_call_fn_factory([]),
    )
    import factors.window_pipeline as pipeline

    reads: list[str] = []
    real_read = pipeline.read_bars

    def wrapped(session, root=None):
        reads.append(session)
        return real_read(session, root)

    monkeypatch.setattr(pipeline, "read_bars", wrapped)
    reset_dataset_cache_for_test()
    backfill_window_factors(
        start_date="20260908",
        end_date="20260909",
        lookback=2,
        bootstrap=False,
        force=True,
        root=tmp_path,
        call_fn=_call_fn_factory([]),
    )
    # 完整性检查读一遍，矩阵装载再读一遍；不能按目标日把同一文件读多次。
    assert reads == [*SESSIONS, *SESSIONS]


def _lean(trade_date: str, close: float = 10.0) -> dict:
    return {
        "trade_date": trade_date,
        "close_qfq": close,
        "high_qfq": close + 1.0,
        "low_qfq": close - 1.0,
        "vol": 1000.0,
        "rsi_qfq_12": 50.0,
        "macd_qfq": 1.0,
        "dif": 2.0,
        "dea": 1.0,
        "obv_qfq": 100.0,
        "vr_qfq": 80.0,
    }


def test_values_omit_absent_target_day_and_legacy_bse(tmp_path):
    """目标日没有 bar 的股票不输出；北交所旧码即使在清单里也不输出。"""

    write_bars(
        "20260908",
        {
            "000001.SZ": _lean("20260908"),
            "600519.SH": _lean("20260908", 20.0),
            "830001.BJ": _lean("20260908", 8.0),
            "430047.BJ": _lean("20260908", 7.0),
            "870001.BJ": _lean("20260908", 6.0),
        },
        root=tmp_path,
    )
    write_bars(
        "20260909",
        {
            "000001.SZ": _lean("20260909"),
            "920118.BJ": _lean("20260909", 12.0),
            "830001.BJ": _lean("20260909", 8.0),
        },
        root=tmp_path,
    )
    listed = {"000001.SZ", "600519.SH", "920118.BJ", "830001.BJ"}
    payload = compute_values_for_date(
        ["20260908", "20260909"],
        "20260909",
        root=tmp_path,
        listed_codes=listed,
    )
    # write_values 返回的 items 会在落盘后清空以释放内存，以文件为准。
    stored = read_values("20260909", tmp_path)
    assert stored is not None
    assert payload["row_count"] == 2
    assert set(stored["items"]) == {"000001.SZ", "920118.BJ"}

    unlisted = compute_values_for_date(
        ["20260908", "20260909"],
        "20260909",
        root=tmp_path,
        listed_codes={"000001.SZ"},
    )
    stored_unlisted = read_values("20260909", tmp_path)
    assert stored_unlisted is not None
    assert unlisted["row_count"] == 1
    assert set(stored_unlisted["items"]) == {"000001.SZ"}


def test_warm_keeps_bse_92_in_fresh_bars(tmp_path):
    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        if api_name == "stk_factor_pro":
            session = kwargs.get("trade_date")
            return _market_rows(session or "20260909") + [
                _pro_row("920118.BJ", session or "20260909", close_qfq=12.0),
                _pro_row("830001.BJ", session or "20260909", close_qfq=8.0),
                _pro_row("430047.BJ", session or "20260909", close_qfq=7.0),
            ]
        if api_name == "adj_factor":
            session = kwargs.get("trade_date")
            return [
                {"ts_code": code, "trade_date": session, "adj_factor": 1.0}
                for code in (
                    "000001.SZ",
                    "600519.SH",
                    "920118.BJ",
                    "830001.BJ",
                    "430047.BJ",
                )
            ]
        raise AssertionError(api_name)

    payload = warm_window_factors(
        trade_date="20260909",
        lookback=3,
        bootstrap=True,
        root=tmp_path,
        call_fn=call_fn,
        listed_codes={"000001.SZ", "600519.SH", "920118.BJ", "830001.BJ"},
    )
    assert payload["listed_universe"] == 4
    values = read_values("20260909", tmp_path)
    assert values is not None
    assert set(values["items"]) == {"000001.SZ", "600519.SH", "920118.BJ"}


def test_listed_universe_rejects_short_basic_table(tmp_path):
    from core.db_connection import get_connection

    db_path = tmp_path / "basic.db"
    conn = get_connection(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE a_stock_basic (ts_code TEXT PRIMARY KEY, list_status TEXT)"
        )
        conn.execute(
            "INSERT INTO a_stock_basic (ts_code, list_status) VALUES (%s, %s)",
            ("920118.BJ", "L"),
        )
        conn.execute(
            "INSERT INTO a_stock_basic (ts_code, list_status) VALUES (%s, %s)",
            ("830001.BJ", "L"),
        )
        conn.commit()
    finally:
        conn.close()

    assert load_listed_a_share_codes(db_path=str(db_path), min_count=4000) is None
    loaded = load_listed_a_share_codes(db_path=str(db_path), min_count=1)
    assert loaded == {"920118.BJ"}


def test_short_bars_are_rejected_and_later_refetched(tmp_path, monkeypatch):
    monkeypatch.setenv("FIN_DATA_WINDOW_MIN_BAR_ROWS", "3")
    with pytest.raises(WarmWindowError) as exc:
        warm_window_factors(
            trade_date="20260909",
            lookback=3,
            bootstrap=True,
            root=tmp_path,
            call_fn=_call_fn_factory([]),
        )
    assert exc.value.code == "bars_incomplete"
    assert exc.value.payload["retry"] is True
    assert not bars_path("20260909", tmp_path).is_file()

    for session in SESSIONS:
        write_bars(
            session,
            {
                "000001.SZ": _lean(session),
                "600519.SH": _lean(session, 20.0),
            },
            root=tmp_path,
        )

    def call_fn(api_name, **kwargs):
        session = kwargs.get("trade_date") or "20260909"
        if api_name == "trade_cal":
            return _trade_cal_payload()
        if api_name == "stk_factor_pro":
            return _market_rows(session) + [
                _pro_row("920118.BJ", session, close=12.0, high=13.0, low=11.0)
            ]
        if api_name == "adj_factor":
            return [
                {"ts_code": code, "trade_date": session, "adj_factor": 1.0}
                for code in ("000001.SZ", "600519.SH", "920118.BJ")
            ]
        raise AssertionError(api_name)

    reset_dataset_cache_for_test()
    payload = warm_window_factors(
        trade_date="20260909",
        lookback=3,
        bootstrap=False,
        root=tmp_path,
        call_fn=call_fn,
    )
    assert payload["bars_fetched"] == 3
    stored = read_bars("20260909", tmp_path)
    assert stored is not None
    assert stored["row_count"] == 3
    assert stored["price_basis"] == "raw_x_adj"
    values = read_values("20260909", tmp_path)
    assert values is not None
    assert values["target_bar_count"] == 3
    assert values["coverage"] == 1.0
    assert values["price_basis"] == "raw_x_adj"
    assert payload["coverage"] == 1.0


def test_refresh_basis_refetches_legacy_qfq_files(tmp_path):
    for session in SESSIONS:
        write_bars(
            session,
            {
                "000001.SZ": _lean(session),
                "600519.SH": _lean(session, 20.0),
            },
            root=tmp_path,
        )
    skipped = warm_window_factors(
        trade_date="20260909",
        lookback=3,
        bootstrap=False,
        force=True,
        root=tmp_path,
        call_fn=_call_fn_factory([]),
    )
    assert skipped["bars_fetched"] == 0

    reset_dataset_cache_for_test()
    refreshed = warm_window_factors(
        trade_date="20260909",
        lookback=3,
        bootstrap=False,
        force=True,
        refresh_basis=True,
        root=tmp_path,
        call_fn=_call_fn_factory([]),
    )
    assert refreshed["bars_fetched"] == 3
    stored = read_bars("20260908", tmp_path)
    assert stored is not None
    assert stored["price_basis"] == "raw_x_adj"


def test_cli_backfill_rejects_date_combo():
    code = warm_main(
        [
            "--date",
            "20260909",
            "--backfill-from",
            "20260908",
            "--backfill-to",
            "20260909",
        ]
    )
    assert code == 1


def test_cli_requires_date_or_backfill_pair():
    assert warm_main([]) == 1
    assert warm_main(["--backfill-from", "20260908"]) == 1


def test_atomic_write_replaces_and_leaves_no_tmp(tmp_path):
    path = tmp_path / "values" / "20260909.json.gz"
    atomic_write_json_gz(path, {"date": "20260909", "row_count": 1})
    leftovers = list(path.parent.glob(".*.tmp"))
    assert leftovers == []
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        assert json.load(handle)["row_count"] == 1
    atomic_write_json_gz(path, {"date": "20260909", "row_count": 2})
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        assert json.load(handle)["row_count"] == 2
    assert list(path.parent.glob(".*.tmp")) == []


def test_cli_structured_failure_nonzero():
    code = warm_main(["--date", "2026", "--lookback", "2", "--bootstrap"])
    assert code == 1


def test_query_existing_value_and_percent_rank(tmp_path, monkeypatch):
    _seed_values(
        tmp_path,
        "20260909",
        {"000001.SZ": 0.1, "000002.SZ": 0.5, "600519.SH": 0.9},
    )
    client = _make_client(tmp_path, lambda *_a, **_k: [], monkeypatch)
    single = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "dist_to_252d_high",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
        },
    )
    assert single.status_code == 200
    body = single.json()
    assert body["count"] == 1
    assert body["items"][0]["factor_value"] == 0.9
    assert body["items"][0]["ts_code"] == "600519.SH"
    assert body["cached"] is False
    assert body["algo_version"] == algo_version
    assert body["price_basis"] is None
    assert body["generated_at"]
    assert "预计算落盘" in body["note"]
    assert f"algo_version={algo_version}" in body["note"]
    assert "price_basis=null" in body["note"]
    assert body["generated_at"] in body["note"]

    ranked = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "dist_to_252d_high",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
            "with_pct": "true",
        },
    )
    assert ranked.status_code == 200
    ranked_body = ranked.json()
    assert ranked_body["count"] == 1
    assert ranked_body["items"][0]["pct_rank"] == 1.0
    assert ranked_body["pct_scope"] == "market"
    assert ranked_body["cached"] is False
    assert ranked_body["algo_version"] == body["algo_version"]
    assert ranked_body["price_basis"] is None
    assert ranked_body["generated_at"] == body["generated_at"]


def _cache_snapshot(service) -> tuple[list[dict], list[dict]]:
    conn = service.cache._connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT trade_date, factor_name, ts_code, factor_value, fetched_at "
            "FROM factor_cache ORDER BY trade_date, factor_name, ts_code"
        )
        values = [dict(row) for row in cur.fetchall()]
        cur.execute(
            "SELECT query_key, params_json, as_of, row_count, fetched_at "
            "FROM factor_cache_requests ORDER BY query_key"
        )
        markers = [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()
    return values, markers


def _plant_stale_window_cache(service) -> None:
    """模拟旧 query_values 写入的 30 分钟缓存，数值与 gzip 故意不同。"""

    stale = [
        {
            "factor_name": "dist_to_252d_high",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
            "factor_value": 9.9,
        }
    ]
    service.cache.store(
        {
            "factor_name": "dist_to_252d_high",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
        },
        stale,
        as_of="20260909",
        fetched_at=NOW,
    )
    service.cache.store(
        {"factor_name": "dist_to_252d_high", "trade_date": "20260909"},
        stale,
        as_of="20260909",
        fetched_at=NOW,
    )


def _rewrite_gzip_version(
    root: Path,
    trade_date: str,
    *,
    by_code: dict[str, float],
    algo: str,
    basis: str,
    generated_at: str,
) -> None:
    payload = read_values(trade_date, root)
    assert payload is not None
    payload["algo_version"] = algo
    payload["price_basis"] = basis
    payload["generated_at"] = generated_at
    for ts_code, value in by_code.items():
        payload["items"][ts_code]["dist_to_252d_high"] = value
    atomic_write_json_gz(values_path(trade_date, root), payload)


def _assert_gzip_version(body: dict, *, algo: str, basis: str, generated_at: str, value: float) -> None:
    assert body["cached"] is False
    assert body["algo_version"] == algo
    assert body["price_basis"] == basis
    assert body["generated_at"] == generated_at
    assert body["items"][0]["factor_value"] == pytest.approx(value)
    assert body["items"][0]["factor_value"] != pytest.approx(9.9)
    assert "预计算落盘" in body["note"]
    assert f"algo_version={algo}" in body["note"]
    assert f"price_basis={basis}" in body["note"]
    assert f"generated_at={generated_at}" in body["note"]


def test_window_query_serves_gzip_not_stale_factor_cache(tmp_path, monkeypatch):
    _seed_values(tmp_path, "20260909", {"000001.SZ": 0.1, "600519.SH": 0.2})
    _rewrite_gzip_version(
        tmp_path,
        "20260909",
        by_code={"000001.SZ": 0.1, "600519.SH": 0.2},
        algo="combo_tech_v1",
        basis="raw_x_adj",
        generated_at="2026-09-09T18:00:00+08:00",
    )
    client = _make_client(tmp_path, lambda *_a, **_k: [], monkeypatch)
    service = tushare_factor_routes._service
    _plant_stale_window_cache(service)
    before = _cache_snapshot(service)

    params = {
        "factor_name": "dist_to_252d_high",
        "ts_code": "600519.SH",
        "trade_date": "20260909",
    }
    first = client.get("/api/v1/tushare/factor/value", params=params)
    assert first.status_code == 200
    _assert_gzip_version(
        first.json(),
        algo="combo_tech_v1",
        basis="raw_x_adj",
        generated_at="2026-09-09T18:00:00+08:00",
        value=0.2,
    )

    ranked = client.get(
        "/api/v1/tushare/factor/value",
        params={**params, "with_pct": "true"},
    )
    assert ranked.status_code == 200
    ranked_body = ranked.json()
    _assert_gzip_version(
        ranked_body,
        algo="combo_tech_v1",
        basis="raw_x_adj",
        generated_at="2026-09-09T18:00:00+08:00",
        value=0.2,
    )
    assert ranked_body["items"][0]["pct_rank"] == 1.0

    _rewrite_gzip_version(
        tmp_path,
        "20260909",
        by_code={"000001.SZ": 0.1, "600519.SH": 0.77},
        algo="combo_tech_v2",
        basis="raw_x_adj",
        generated_at="2026-09-09T21:30:00+08:00",
    )
    bumped = client.get("/api/v1/tushare/factor/value", params=params)
    assert bumped.status_code == 200
    _assert_gzip_version(
        bumped.json(),
        algo="combo_tech_v2",
        basis="raw_x_adj",
        generated_at="2026-09-09T21:30:00+08:00",
        value=0.77,
    )
    assert _cache_snapshot(service) == before


def test_missing_gzip_does_not_serve_factor_cache(tmp_path, monkeypatch):
    client = _make_client(tmp_path, lambda *_a, **_k: [], monkeypatch)
    service = tushare_factor_routes._service
    _plant_stale_window_cache(service)
    before = _cache_snapshot(service)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "dist_to_252d_high",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
        },
    )
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "window_factor_unavailable"
    assert body["error"] == "window_factor_unavailable"
    assert "尚未预热" in body["message"]
    assert "items" not in body
    assert _cache_snapshot(service) == before


def test_query_missing_file_is_503_without_items(tmp_path, monkeypatch):
    client = _make_client(tmp_path, lambda *_a, **_k: [], monkeypatch)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "dist_to_252d_high",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
        },
    )
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "window_factor_unavailable"
    assert body["error"] == "window_factor_unavailable"
    assert "尚未预热" in body["message"]
    assert "items" not in body


def test_whitelist_unpreheated_day_rejects_with_pct(tmp_path, monkeypatch):
    client = _make_client(tmp_path, lambda *_a, **_k: [], monkeypatch)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "vol_compress_21_252",
            "trade_date": "20260909",
            "with_pct": "true",
        },
    )
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "window_factor_unavailable"
    assert "with_pct" in body["message"]
    assert "items" not in body


def test_window_with_pct_without_date_still_400(tmp_path, monkeypatch):
    _seed_values(tmp_path, "20260909", {"600519.SH": 0.2})
    client = _make_client(tmp_path, lambda *_a, **_k: [], monkeypatch)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "dist_to_252d_high",
            "ts_code": "600519.SH",
            "with_pct": "true",
        },
    )
    assert response.status_code == 400
    assert response.json()["code"] == "pct_requires_market_snapshot"


def test_query_without_date_uses_latest_preheated(tmp_path, monkeypatch):
    _seed_values(tmp_path, "20260908", {"600519.SH": 0.33})

    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        return []

    rows = compute_window_values(
        "dist_to_252d_high",
        call_fn=call_fn,
        ts_codes=["600519.SH"],
        now=NOW,
        root=tmp_path,
    )
    assert len(rows) == 1
    assert rows[0]["trade_date"] == "20260908"
    assert rows[0]["factor_value"] == 0.33
    assert rows.algo_version == algo_version
    assert rows.price_basis is None
    assert rows.generated_at


def test_query_without_date_errors_when_no_preheat(tmp_path, monkeypatch):
    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        return []

    with pytest.raises(FactorError) as exc:
        compute_window_values(
            "dist_to_252d_high",
            call_fn=call_fn,
            ts_codes=["600519.SH"],
            now=NOW,
            root=tmp_path,
        )
    assert exc.value.code == "window_factor_unavailable"
    assert exc.value.status_code == 503


def test_legacy_local_and_derived_unaffected(tmp_path, monkeypatch):
    client = _make_client(tmp_path, lambda *_a, **_k: [], monkeypatch)
    rejected = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "moneyflow_net",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
            "with_pct": True,
        },
    )
    assert rejected.status_code == 400
    assert rejected.json()["code"] == "local_factor_pct_unsupported"

    def call_fn(api_name, **kwargs):
        if api_name == "trade_cal":
            return _trade_cal_payload()
        return [
            {
                "ts_code": "600519.SH",
                "trade_date": "20260909",
                "ma_qfq_5": 12.0,
                "ma_qfq_10": 10.0,
                "ma_qfq_20": 9.0,
                "ma_qfq_60": 8.0,
            }
        ]

    derived_client = _make_client(tmp_path, call_fn, monkeypatch)
    derived = derived_client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "ma_tightness",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
        },
    )
    assert derived.status_code == 200
    assert derived.json()["items"][0]["factor_value"] == pytest.approx(
        (12.0 - 8.0) / 9.75
    )


def test_market_factor_with_pct_still_rejected(tmp_path, monkeypatch):
    client = _make_client(tmp_path, lambda *_a, **_k: [], monkeypatch)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "mkt_adl", "with_pct": "true", "trade_date": "20260909"},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "market_factor_pct_unsupported"


def test_values_exist_helper(tmp_path):
    assert values_exist("20260909", tmp_path) is False
    _seed_values(tmp_path, "20260909", {"600519.SH": 0.1})
    assert values_exist("20260909", tmp_path) is True
    assert values_path("20260909", tmp_path).is_file()
