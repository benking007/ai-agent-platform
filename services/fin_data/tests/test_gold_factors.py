from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import gold_factor_db as gdb
from gold_factors.factor_core import (
    C_MEDIAN,
    ENTRY_STATES,
    FACTOR_KEYS,
    compute_anchoring,
    compute_crowding,
    compute_etf_entry,
    compute_factor_history,
    compute_factors,
    compute_gsr,
    compute_sge_premium,
    compute_smart_money,
    entry_signals,
    load_inputs,
    rolling_percentile,
)

ROOT = Path(__file__).resolve().parents[1]
GF = ROOT / "gold_factors"


def _client(monkeypatch, rows=None, latest="2026-09-10"):
    monkeypatch.setattr(gdb, "latest_date", lambda: latest if rows else None)
    monkeypatch.setattr(
        gdb,
        "fetch_rows",
        lambda as_of=None, factor_key=None, conn=None: list(rows or []),
    )
    from composite_routes.gold_factors import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _cn():
    path = GF / "scripts" / "validate_cn_factors.py"
    spec = importlib.util.spec_from_file_location("validate_cn_factors", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_entry_value_maps_band_to_unit_interval():
    known = pd.Series([float(i) for i in range(1, 90)])
    _up, _down, value, _ma = entry_signals(known)
    ready = value.dropna()
    assert ready.between(-1.0, 1.0).all()
    assert ready.iloc[-1] == 1.0


def _synthetic_entry_panel():
    # 先给 60 日带宽度的振荡，避免区间 max=min 时 value 为 NaN，再做明确上穿/下穿。
    wave = [100.0 + 4.0 * np.sin(i / 4.0) for i in range(90)]
    up_leg = [wave[-1] + i * 5.0 for i in range(1, 28)]
    down_leg = [up_leg[-1] - i * 6.0 for i in range(1, 36)]
    share = pd.Series(wave + up_leg + down_leg)
    panel = pd.DataFrame(
        {
            "date": pd.date_range("2015-01-01", periods=len(share), freq="B"),
            "share": share,
            "price": 10.0,
            "unit_nav": 10.0,
        }
    )
    panel["known"] = panel.share.shift(1)
    return panel


def test_entry_cross_up_and_down_labels():
    panel = _synthetic_entry_panel()
    rows = compute_etf_entry(panel)
    states = {row["state"] for row in rows}
    assert "进场" in states
    assert "观望" in states
    assert "退场" not in states
    assert states <= set(ENTRY_STATES)
    assert all(row["percentile"] is None for row in rows)


def test_etf_entry_holding_state_machine():
    panel = _synthetic_entry_panel()
    up, down, _value, _ma = entry_signals(panel.known)
    rows = compute_etf_entry(panel)
    up_idx = [i for i, flag in enumerate(up) if bool(flag)]
    down_idx = [i for i, flag in enumerate(down) if bool(flag)]
    assert up_idx and down_idx
    first_up = up_idx[0]
    first_down = next(i for i in down_idx if i > first_up)
    assert first_up + 1 < first_down
    up_date = rows[first_up]["date"]
    down_date = rows[first_down]["date"]
    assert rows[first_up]["state"] == "进场"
    assert rows[first_up + 1]["state"] == "进场"
    assert f"上穿于 {up_date}" in rows[first_up]["note"]
    assert f"上穿于 {up_date}" in rows[first_up + 1]["note"]
    assert rows[first_down]["state"] == "观望"
    assert f"最近下穿于 {down_date}" in rows[first_down]["note"]
    if first_down + 1 < len(rows) and not bool(up.iloc[first_down + 1]):
        assert rows[first_down + 1]["state"] == "观望"
        assert f"最近下穿于 {down_date}" in rows[first_down + 1]["note"]


def _r1_holding_from_a_signals(cn, known):
    """R1/阶段 3 持仓标记：空仓遇上穿开、持仓遇下穿平、不叠仓。

    引用 `validate_cn_factors.a_signals`，不修改该脚本。样本末日强平只用于
    回测净值，不写入日频持仓态。
    """
    up, down = cn.a_signals(known)
    start = cn.a_ready_index(known)
    holding = np.zeros(len(known), dtype=bool)
    opened = None
    for i in range(start, len(known)):
        if opened is None and bool(up.iloc[i]):
            opened = i
        elif opened is not None and bool(down.iloc[i]):
            opened = None
        holding[i] = opened is not None
    return holding, up, down


def test_etf_entry_matches_cn_r1_positions():
    data = load_inputs()
    panel = data["panel"]
    cn = _cn()
    holding, _up, _down = _r1_holding_from_a_signals(cn, panel.known)
    rows = compute_etf_entry(panel)
    assert len(rows) == len(holding)
    mismatches = [
        (row["date"], row["state"], "进场" if on else "观望")
        for row, on in zip(rows, holding)
        if row["state"] != ("进场" if on else "观望")
    ]
    assert mismatches == []
    assert any(row["state"] == "进场" for row in rows)
    assert any(row["state"] == "观望" for row in rows)
    assert all(row["state"] in ENTRY_STATES for row in rows)


def test_smart_money_active_and_idle():
    price = pd.Series([100.0, 110.0, 98.0, 88.0, 95.0, 107.0, 105.0, 90.0])
    share = pd.Series([100.0, 100.0, 140.0, 160.0, 160.0, 160.0, 160.0, 80.0])
    panel = pd.DataFrame(
        {
            "date": pd.date_range("2020-01-01", periods=len(price), freq="B"),
            "price": price,
            "share": share,
            "unit_nav": 1.0,
        }
    )
    panel["known"] = panel.share.shift(1)
    rows = compute_smart_money(panel)
    active = [row for row in rows if row["state"] != "当前无活跃下跌段"]
    idle = [row for row in rows if row["state"] == "当前无活跃下跌段"]
    assert active
    assert idle
    strong = next(row for row in active if row["value"] is not None)
    assert strong["value"] < C_MEDIAN
    assert strong["state"] == "承接强"
    last_idle = idle[-1]
    assert last_idle["value"] is None
    assert "最近完成段" in last_idle["note"] or "尚无已完成" in last_idle["note"]


def test_crowding_states_and_tradeable_premium():
    n = 300
    close = pd.Series([10.0] * (n - 1) + [12.0])
    nav = pd.Series([10.0] * n)
    panel = pd.DataFrame(
        {
            "date": pd.date_range("2016-01-01", periods=n, freq="B"),
            "price": close,
            "unit_nav": nav,
            "share": 1.0,
        }
    )
    panel["known"] = 1.0
    rows = compute_crowding(panel)
    last = rows[-1]
    assert abs(last["value"] - 20.0) < 1e-6
    assert last["percentile"] is not None
    assert last["state"] == "极端拥挤"
    assert last["percentile"] > 90


def test_band_and_anchor_thresholds():
    series = pd.Series(list(range(300)), dtype=float)
    pct = rolling_percentile(series)
    assert pd.isna(pct.iloc[50])
    assert pct.iloc[-1] == 1.0
    dates = pd.date_range("2018-01-01", periods=400, freq="B")
    xau = pd.DataFrame({"date": dates, "price": np.linspace(1200, 1800, 400)})
    tips = pd.DataFrame({"date": dates, "y10": np.linspace(1.0, 0.2, 400)})
    panel = pd.DataFrame(
        {
            "date": dates[80:],
            "price": 2.0,
            "share": 1.0,
            "unit_nav": 2.0,
            "known": 1.0,
        }
    ).reset_index(drop=True)
    rows = compute_anchoring(panel, xau, tips)
    last = rows[-1]
    assert last["value"] == last["percentile"]
    assert last["state"] in {"利率模式", "混合", "央行模式", "未就绪"}


def test_sge_premium_and_gsr_formulas():
    dates = pd.date_range("2020-01-01", periods=300, freq="B")
    panel = pd.DataFrame(
        {
            "date": dates,
            "price": 3.0,
            "share": 1.0,
            "unit_nav": 3.0,
            "known": 1.0,
        }
    )
    au = pd.DataFrame({"date": dates, "price": 400.0})
    xau = pd.DataFrame({"date": dates, "price": 2000.0})
    usdcnh = pd.DataFrame({"date": dates, "fx": 7.0})
    xag = pd.DataFrame({"date": dates, "price": 25.0})
    prem = compute_sge_premium(panel, au, xau, usdcnh)[-1]
    expected = round((400.0 * 31.1034768 / (2000.0 * 7.0) - 1) * 100.0, 4)
    assert prem["value"] == expected
    assert prem["state"] in {"偏高", "正常", "偏低", "未就绪"}
    gsr = compute_gsr(panel, xau, xag)[-1]
    assert abs(gsr["value"] - 80.0) < 1e-6
    assert gsr["state"] in {"偏高", "正常", "偏低", "未就绪"}


def test_real_panel_matches_validate_signals_and_is_stable():
    data = load_inputs()
    as_of, first = compute_factors(data=data)
    as_of2, second = compute_factors(as_of, data=data)
    assert as_of == as_of2
    assert [row["factor_key"] for row in first] == list(FACTOR_KEYS)
    assert first == second
    cn = _cn()
    panel = data["panel"]
    up, down = cn.a_signals(panel.known)
    ours_up, ours_down, _value, _ma = entry_signals(panel.known)
    pd.testing.assert_series_equal(up, ours_up)
    pd.testing.assert_series_equal(down, ours_down)
    assert int(ours_up.sum()) >= 20
    holding, _up, _down = _r1_holding_from_a_signals(cn, panel.known)
    hist = [
        row
        for row in compute_factor_history(data=data)[1]
        if row["factor_key"] == "gold_etf_entry"
    ]
    assert [row["state"] == "进场" for row in hist] == list(holding)


def test_upsert_is_idempotent(tmp_path):
    from core.db_connection import get_connection

    db_path = tmp_path / "gold_factor.db"
    conn = get_connection(db_path=str(db_path))
    gdb.init_table(conn)
    rows = [
        {
            "date": "2026-09-10",
            "factor_key": "gold_gsr",
            "value": 80.1,
            "percentile": 55.0,
            "state": "正常",
            "note": "a",
        }
    ]
    assert gdb.upsert_rows(rows, conn=conn) == 1
    rows[0]["note"] = "b"
    rows[0]["value"] = 80.2
    assert gdb.upsert_rows(rows, conn=conn) == 1
    got = gdb.fetch_rows("2026-09-10", conn=conn)
    assert len(got) == 1
    assert got[0]["note"] == "b"
    assert got[0]["value"] == 80.2
    conn.close()


def test_mysql_adapt_quotes_date_column_not_date_type():
    """运行时 upsert/select 的 date 列要加反引号；不得把 DATE 类型误包成 `DATE`。"""
    from core.db_connection import _adapt_sql

    upsert = _adapt_sql(gdb.UPSERT_SQL, True)
    select = _adapt_sql(gdb.SELECT_SQL, True)
    assert "`date`" in upsert
    assert "`date`" in select
    assert "`DATE`" not in upsert
    assert "`DATE`" not in select
    assert "`date` DATE " in gdb.MYSQL_DDL
    assert "`DATE`" not in gdb.MYSQL_DDL


def test_endpoint_latest_and_filters(monkeypatch):
    rows = [
        {
            "date": "2026-09-10",
            "factor_key": key,
            "value": i + 1.0,
            "percentile": 50.0,
            "state": "正常",
            "note": f"{key} ok",
        }
        for i, key in enumerate(FACTOR_KEYS)
    ]
    c = _client(monkeypatch, rows)
    r = c.get("/gold-factors")
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["as_of"] == "2026-09-10"
    assert [item["key"] for item in body["items"]] == list(FACTOR_KEYS)
    assert body["items"][0]["name"] == "黄金ETF进场信号"

    monkeypatch.setattr(
        gdb,
        "fetch_rows",
        lambda as_of=None, factor_key=None, conn=None: [
            row for row in rows if factor_key is None or row["factor_key"] == factor_key
        ],
    )
    r = c.get("/gold-factors", params={"date": "20260910", "factor": "gold_gsr"})
    assert r.status_code == 200
    assert r.json()["items"][0]["key"] == "gold_gsr"


def test_endpoint_bad_params_and_404(monkeypatch):
    c = _client(monkeypatch, rows=[], latest=None)
    r = c.get("/gold-factors", params={"date": "2026-09-10"})
    assert r.status_code == 400
    assert r.json()["error"] == "bad_date"

    r = c.get("/gold-factors", params={"factor": "not_a_factor"})
    assert r.status_code == 400
    assert r.json()["error"] == "bad_factor"

    r = c.get("/gold-factors")
    assert r.status_code == 404
    assert r.json()["error"] == "not_found"


def test_history_as_of_truncates():
    data = load_inputs()
    as_of, rows = compute_factor_history("2014-01-02", data=data)
    assert as_of <= "2014-01-02"
    dates = {row["date"] for row in rows}
    assert max(dates) == as_of
    assert all(day <= as_of for day in dates)
    assert len(rows) == len(dates) * 6
