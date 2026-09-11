from __future__ import annotations

import importlib.util
import json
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
    READ_GUIDE_MAX_LEN,
    READINESS_VALUES,
    build_read_guide,
    catalog_threshold_markers,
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


def _assert_guide(bundle, readiness, reading_part, caveat_part=None):
    assert bundle["readiness"] == readiness
    guide = bundle["read_guide"]
    assert set(guide) == {"rule", "reading", "caveat"}
    for field in guide.values():
        assert isinstance(field, str) and field
        assert len(field) <= READ_GUIDE_MAX_LEN
    assert reading_part in guide["reading"]
    if caveat_part:
        assert caveat_part in guide["caveat"]
    return guide


def test_read_guide_etf_entry_states():
    enter = _assert_guide(
        build_read_guide(
            "gold_etf_entry",
            {"value": 0.42, "percentile": None, "state": "进场", "note": ""},
        ),
        "active",
        "处于进场状态",
    )
    assert "上穿" in enter["rule"]
    watch = _assert_guide(
        build_read_guide(
            "gold_etf_entry",
            {"value": -0.31, "percentile": None, "state": "观望", "note": ""},
        ),
        "active",
        "处于观望状态",
    )
    assert "下穿" in watch["rule"]
    unread = _assert_guide(
        build_read_guide(
            "gold_etf_entry",
            {"value": None, "percentile": None, "state": "观望", "note": "尚未形成"},
        ),
        "unavailable",
        "尚未形成，读数未就绪",
    )
    assert "不可解读为观望信号" in unread["caveat"]


def test_read_guide_smart_money_active_and_dormant():
    strong = _assert_guide(
        build_read_guide(
            "gold_smart_money",
            {"value": -2.10, "percentile": None, "state": "承接强", "note": ""},
        ),
        "active",
        "按口径属承接强档",
    )
    assert "-1.49" in strong["rule"]
    weak = _assert_guide(
        build_read_guide(
            "gold_smart_money",
            {"value": 0.3272, "percentile": None, "state": "承接偏弱", "note": ""},
        ),
        "active",
        "按口径属承接偏弱档",
    )
    assert "0.3272" in weak["reading"]
    dormant = _assert_guide(
        build_read_guide(
            "gold_smart_money",
            {
                "value": None,
                "percentile": None,
                "state": "当前无活跃下跌段",
                "note": (
                    "当前无活跃下跌段；最近完成段留存率0.3272"
                    "（前高2025-01-01至谷底2025-03-01，确认2025-04-01）。"
                ),
            },
        ),
        "dormant",
        "当前无当期读数（静默期）；最近完成段 0.3272 → 按口径属承接偏弱档",
        "历史段不代表当前，静默期不构成方向信号",
    )
    assert "天" not in dormant["reading"]
    assert "回撤" not in dormant["reading"]
    _assert_guide(
        build_read_guide(
            "gold_smart_money",
            {
                "value": None,
                "percentile": None,
                "state": "当前无活跃下跌段",
                "note": "当前无活跃下跌段，尚无已完成下跌段可作参考。",
            },
        ),
        "dormant",
        "尚无已完成下跌段可作参考",
    )


def test_read_guide_smart_money_parses_compute_note():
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
    idle = next(row for row in reversed(rows) if row["state"] == "当前无活跃下跌段")
    bundle = build_read_guide("gold_smart_money", idle)
    assert bundle["readiness"] == "dormant"
    assert "当前无当期读数（静默期）" in bundle["read_guide"]["reading"]
    assert "方向信号" in bundle["read_guide"]["caveat"]
    active = next(row for row in rows if row["value"] is not None)
    live = build_read_guide("gold_smart_money", active)
    assert live["readiness"] == "active"
    assert active["state"] in live["read_guide"]["reading"]


def test_read_guide_crowding_and_anchor():
    extreme = _assert_guide(
        build_read_guide(
            "gold_crowding",
            {"value": 20.0, "percentile": 95.0, "state": "极端拥挤", "note": ""},
        ),
        "active",
        "按口径属极端拥挤",
    )
    assert ">90" in extreme["rule"]
    _assert_guide(
        build_read_guide(
            "gold_crowding",
            {"value": 0.4, "percentile": 45.0, "state": "正常", "note": ""},
        ),
        "active",
        "按口径属正常",
    )
    _assert_guide(
        build_read_guide(
            "gold_anchoring",
            {"value": 18.0, "percentile": 18.0, "state": "利率模式", "note": ""},
        ),
        "active",
        "按口径属利率模式",
    )
    _assert_guide(
        build_read_guide(
            "gold_anchoring",
            {"value": 82.0, "percentile": 82.0, "state": "央行模式", "note": ""},
        ),
        "active",
        "按口径属央行模式",
    )
    _assert_guide(
        build_read_guide(
            "gold_anchoring",
            {"value": None, "percentile": None, "state": "未就绪", "note": ""},
        ),
        "unavailable",
        "尚未就绪",
    )


def test_read_guide_premium_and_gsr():
    high = _assert_guide(
        build_read_guide(
            "gold_sge_premium",
            {"value": 1.25, "percentile": 88.0, "state": "偏高", "note": ""},
        ),
        "active",
        "按口径属偏高",
    )
    assert ">80" in high["rule"]
    _assert_guide(
        build_read_guide(
            "gold_sge_premium",
            {"value": 0.10, "percentile": 50.0, "state": "正常", "note": ""},
        ),
        "active",
        "按口径属正常",
    )
    _assert_guide(
        build_read_guide(
            "gold_gsr",
            {"value": 92.0, "percentile": 86.0, "state": "偏高", "note": ""},
        ),
        "active",
        "按口径属偏高",
    )
    _assert_guide(
        build_read_guide(
            "gold_gsr",
            {"value": 60.0, "percentile": 12.0, "state": "偏低", "note": ""},
        ),
        "active",
        "按口径属偏低",
    )


def test_catalog_desc_contains_core_thresholds():
    catalog_path = ROOT / "factors" / "gold_factor_catalog.json"
    items = json.loads(catalog_path.read_text(encoding="utf-8"))
    by_name = {item["factor_name"]: item["factor_desc"] for item in items}
    markers = catalog_threshold_markers()
    assert set(markers) == set(FACTOR_KEYS)
    for key, tokens in markers.items():
        desc = by_name[key].replace("\u2212", "-").replace("\uff0d", "-")
        missing = [token for token in tokens if token not in desc]
        assert missing == [], f"{key}: catalog 缺少 {missing}"


def test_endpoint_read_guide_fields(monkeypatch):
    rows = [
        {
            "date": "2026-09-10",
            "factor_key": key,
            "value": None if key == "gold_smart_money" else i + 1.0,
            "percentile": None
            if key in {"gold_etf_entry", "gold_smart_money"}
            else 50.0,
            "state": "当前无活跃下跌段" if key == "gold_smart_money" else "观望",
            "note": (
                "当前无活跃下跌段；最近完成段留存率0.3272（前高2025-01-01至谷底2025-03-01，确认2025-04-01）。"
                if key == "gold_smart_money"
                else f"{key} ok"
            ),
        }
        for i, key in enumerate(FACTOR_KEYS)
    ]
    rows[0]["state"] = "进场"
    c = _client(monkeypatch, rows)
    r = c.get("/gold-factors")
    assert r.status_code == 200
    items = r.json()["items"]
    assert [item["key"] for item in items] == list(FACTOR_KEYS)
    for item in items:
        assert item["readiness"] in READINESS_VALUES
        assert set(item["read_guide"]) == {"rule", "reading", "caveat"}
        for field in item["read_guide"].values():
            assert isinstance(field, str) and 0 < len(field) <= READ_GUIDE_MAX_LEN
        assert "value" in item and "percentile" in item and "state" in item
        assert "note" in item
    smart = next(item for item in items if item["key"] == "gold_smart_money")
    assert smart["readiness"] == "dormant"
    assert "承接偏弱档" in smart["read_guide"]["reading"]
    entry = next(item for item in items if item["key"] == "gold_etf_entry")
    assert entry["readiness"] == "active"
    assert "进场" in entry["read_guide"]["reading"]
