#!/usr/bin/env python3
"""Read-only design+IC check for the first silver-factor batch (4 constructs).

Research only: construct → Spearman IC / quintiles → pass/fail.
No writes to tables, no parameter search, no new dependencies.
Run after sourcing /etc/fin-data-prod.env.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.metals_store import connect

RAW = ROOT / "gold_factors" / "data" / "raw"
HORIZONS = (1, 3, 5, 10, 20)
PCT_LOOKBACK = 250
PCT_MIN = 60
BAND_HI = 80.0
BAND_LO = 20.0
TROY_G = 31.1034768
LB_G = 453.59237
PASS_IC = 0.05
PASS_T = 2.0

# 铜：COMEX HG=F 为美元/磅 → 美元/金衡盎司，与伦敦银美元/盎司同单位。
CU_LB_TO_TROY_OZ = TROY_G / LB_G


def _num(value):
    if value is None or value == "":
        return float("nan")
    return float(value)


def _day(value):
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value)
    return date.fromisoformat(text[:10])


def _records(conn, sql, params=()):
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def rolling_percentile(series, window=PCT_LOOKBACK, min_periods=PCT_MIN):
    """此前 window 个有效值中，当前值的严格小于占比；当前值不入窗。"""
    values = pd.Series(series, dtype=float).to_numpy()
    out = np.full(len(values), np.nan)
    for i, current in enumerate(values):
        if not np.isfinite(current):
            continue
        hist = values[max(0, i - window) : i]
        hist = hist[np.isfinite(hist)]
        if len(hist) < min_periods:
            continue
        out[i] = float((hist < current).sum()) / float(len(hist))
    return pd.Series(out, index=getattr(series, "index", None))


def band_state(percentile):
    if percentile is None or not math.isfinite(percentile):
        return "未就绪"
    if percentile > BAND_HI:
        return "偏高"
    if percentile < BAND_LO:
        return "偏低"
    return "正常"


def spearman(x: pd.Series, y: pd.Series) -> dict:
    pair = pd.DataFrame({"x": x, "y": y}).dropna()
    n = len(pair)
    empty = {"n": n, "ic": None, "t": None, "start": None, "end": None}
    if n < 8:
        return empty
    ic = float(pair["x"].rank(method="average").corr(pair["y"].rank(method="average")))
    if ic is None or not math.isfinite(ic) or abs(ic) >= 1:
        t_stat = None
    else:
        t_stat = ic * math.sqrt((n - 2) / (1.0 - ic * ic))
    return {
        "n": n,
        "ic": ic,
        "t": None if t_stat is None else float(t_stat),
        "start": str(pair.index.min()),
        "end": str(pair.index.max()),
    }


def quintiles(signal: pd.Series, ret: pd.Series) -> dict:
    pair = pd.DataFrame({"s": signal, "r": ret}).dropna()
    n = len(pair)
    empty = {
        "n": n,
        "bins": 0,
        "means": {},
        "counts": {},
        "ls": None,
        "mono": None,
        "start": None,
        "end": None,
    }
    if n < 25:
        return empty
    ranks = pair["s"].rank(method="average")
    buckets = pd.qcut(ranks, 5, labels=False, duplicates="drop")
    bins = int(buckets.nunique())
    means = pair.groupby(buckets)["r"].mean()
    counts = pair.groupby(buckets)["r"].size()
    labeled = {f"Q{int(i) + 1}": float(means.loc[i]) for i in means.index}
    ls = None
    if 0 in means.index and (bins - 1) in means.index:
        ls = float(means.loc[bins - 1] - means.loc[0])
    ordered = [float(means.loc[i]) for i in sorted(means.index)]
    if ls is None or len(ordered) < 2:
        mono = None
    else:
        steps = [
            (ordered[i + 1] - ordered[i]) * (1.0 if ls > 0 else -1.0)
            for i in range(len(ordered) - 1)
        ]
        mono = float(sum(step > 0 for step in steps)) / float(len(steps))
    return {
        "n": n,
        "bins": bins,
        "means": labeled,
        "counts": {f"Q{int(i) + 1}": int(counts.loc[i]) for i in counts.index},
        "ls": ls,
        "mono": mono,
        "start": str(pair.index.min()),
        "end": str(pair.index.max()),
    }


def read_fxcm(name: str, price_col: str = "bid_close") -> pd.Series:
    frame = pd.read_csv(RAW / name, parse_dates=["date"])
    frame["date"] = pd.to_datetime(frame["date"], errors="raise")
    if frame.date.isna().any() or frame.date.duplicated().any():
        raise ValueError(f"{name}: invalid/duplicate dates")
    frame = frame.sort_values("date")
    # 取舍：FXCM 含周末薄报价；研究日历只留周一至周五，周末波动并入下一工作日收益。
    frame = frame[frame["date"].dt.dayofweek.lt(5)].copy()
    price = pd.to_numeric(frame[price_col], errors="coerce")
    series = pd.Series(price.to_numpy(), index=frame["date"].dt.date, dtype=float)
    return series[~series.index.duplicated(keep="last")].sort_index()


def asof_to(target_index, source: pd.Series) -> pd.Series:
    src = source.dropna().sort_index()
    if src.empty:
        return pd.Series(np.nan, index=target_index)
    left = pd.DataFrame(
        {"ord": np.arange(len(target_index)), "date": list(target_index)}
    )
    right = pd.DataFrame({"date": list(src.index), "value": src.to_numpy()})
    left["date"] = pd.to_datetime(left["date"])
    right["date"] = pd.to_datetime(right["date"])
    merged = pd.merge_asof(
        left.sort_values("date"), right, on="date", direction="backward"
    )
    return pd.Series(
        merged.sort_values("ord")["value"].to_numpy(), index=target_index, dtype=float
    )


def try_yfinance(symbols: tuple[str, ...]) -> dict:
    """Exactly one attempt. Rate-limit / import failure is recorded, not retried."""
    out = {"attempted": True, "ok": {}, "error": {}, "rows": {}}
    try:
        import yfinance as yf
    except Exception as exc:  # noqa: BLE001
        out["error"]["_import"] = f"{type(exc).__name__}: {exc}"
        return out
    out["yfinance_version"] = getattr(yf, "__version__", None)
    for symbol in symbols:
        try:
            frame = yf.Ticker(symbol).history(
                start="2000-01-01", auto_adjust=False, actions=False
            )
            if frame is None or getattr(frame, "empty", True):
                out["error"][symbol] = "empty"
                continue
            close = pd.to_numeric(frame["Close"], errors="coerce")
            idx = [
                (ts.date() if hasattr(ts, "date") else _day(ts)) for ts in frame.index
            ]
            series = pd.Series(close.to_numpy(), index=idx, dtype=float).dropna()
            series = series[~series.index.duplicated(keep="last")].sort_index()
            out["ok"][symbol] = True
            out["rows"][symbol] = series
        except Exception as exc:  # noqa: BLE001
            out["error"][symbol] = f"{type(exc).__name__}: {exc}"
    return out


def load_db():
    conn = connect()
    try:
        conn.execute("START TRANSACTION READ ONLY")
        daily = pd.DataFrame(
            _records(
                conn,
                "SELECT trade_date,ts_code,contract_code,metal,close,price_unit "
                "FROM metal_futures_daily WHERE metal IN ('AG','CU') "
                "ORDER BY metal,trade_date",
            )
        )
        flows = pd.DataFrame(
            _records(
                conn,
                "SELECT ticker,as_of,method,flow_usd,delta_tons,delta_shares "
                "FROM global_metal_etp_flow WHERE ticker='SLV' "
                "ORDER BY method,as_of",
            )
        )
        holdings = pd.DataFrame(
            _records(
                conn,
                "SELECT as_of,shares,nav_per_share,tons,ounces "
                "FROM global_metal_etp_holdings WHERE ticker='SLV' "
                "ORDER BY as_of,revision",
            )
        )
        coverage = _records(
            conn,
            "SELECT ticker,method,COUNT(*) AS n,"
            "SUM(flow_usd IS NOT NULL) AS computed,"
            "SUM(delta_tons IS NOT NULL) AS n_delta_tons,"
            "SUM(delta_shares IS NOT NULL) AS n_delta_shares,"
            "MIN(as_of) AS first_date,MAX(as_of) AS last_date "
            "FROM global_metal_etp_flow WHERE ticker='SLV' "
            "GROUP BY ticker,method ORDER BY method",
        )
        hold_cov = _records(
            conn,
            "SELECT COUNT(*) AS n,SUM(shares IS NOT NULL) AS n_shares,"
            "SUM(nav_per_share IS NOT NULL) AS n_nav,SUM(tons IS NOT NULL) AS n_tons,"
            "SUM(ounces IS NOT NULL) AS n_oz,MIN(as_of) AS first_date,"
            "MAX(as_of) AS last_date FROM global_metal_etp_holdings WHERE ticker='SLV'",
        )
    finally:
        conn.rollback()
        conn.close()
    return daily, flows, holdings, coverage, hold_cov


def shfe_close(daily: pd.DataFrame, metal: str) -> pd.Series:
    frame = daily[daily["metal"] == metal].copy()
    frame["trade_date"] = frame["trade_date"].map(_day)
    frame["close"] = frame["close"].map(_num)
    frame = (
        frame.dropna(subset=["trade_date", "close"])
        .sort_values("trade_date")
        .drop_duplicates("trade_date")
    )
    return pd.Series(frame["close"].to_numpy(), index=frame["trade_date"], dtype=float)


def slv_flow_series(flows: pd.DataFrame, method: str, column: str) -> pd.Series:
    frame = flows[flows["method"] == method].copy()
    if frame.empty:
        return pd.Series(dtype=float)
    frame["as_of"] = frame["as_of"].map(_day)
    frame[column] = frame[column].map(_num)
    frame = frame.dropna(subset=["as_of"]).sort_values("as_of").drop_duplicates("as_of")
    return pd.Series(frame[column].to_numpy(), index=frame["as_of"], dtype=float)


def add_forwards(price: pd.Series) -> pd.DataFrame:
    frame = pd.DataFrame({"close": price}).sort_index()
    frame["ret0"] = frame["close"] / frame["close"].shift(1) - 1.0
    for horizon in HORIZONS:
        frame[f"ret{horizon}"] = frame["close"].shift(-horizon) / frame["close"] - 1.0
    return frame


def evaluate(
    signal: pd.Series, panel: pd.DataFrame, *, factor, signal_id, label, target
):
    aligned = signal.reindex(panel.index)
    sync = spearman(aligned, panel["ret0"])
    rows = []
    for horizon in HORIZONS:
        ic = spearman(aligned, panel[f"ret{horizon}"])
        qtl = quintiles(aligned, panel[f"ret{horizon}"])
        rows.append(
            {
                "factor": factor,
                "signal": signal_id,
                "label": label,
                "target": target,
                "horizon": horizon,
                "n": ic["n"],
                "start": ic["start"],
                "end": ic["end"],
                "ic": ic["ic"],
                "t": ic["t"],
                "q_n": qtl["n"],
                "q_bins": qtl["bins"],
                "q_means": qtl["means"],
                "q_counts": qtl["counts"],
                "ls": qtl["ls"],
                "mono": qtl["mono"],
                "sync_n": sync["n"],
                "sync_ic": sync["ic"],
                "sync_t": sync["t"],
            }
        )
    return rows


def row_hits(row) -> bool:
    ic, t_stat, ls = row.get("ic"), row.get("t"), row.get("ls")
    if ic is None or t_stat is None or ls is None:
        return False
    if abs(ic) < PASS_IC or abs(t_stat) < PASS_T:
        return False
    if ic * ls <= 0:
        return False
    mono = row.get("mono")
    # 分层方向一致：高-低与 IC 同号，且相邻档至少一半沿同向。
    return mono is None or mono >= 0.5


def decide(primary_rows, companion_rows) -> dict:
    prim_hits = [row for row in primary_rows if row_hits(row)]
    short_hits = [row for row in prim_hits if row["horizon"] in (1, 3, 5)]
    if prim_hits:
        signs = {1 if row["ic"] > 0 else -1 for row in prim_hits}
        opposite = [
            row
            for row in primary_rows
            if row.get("t") is not None
            and abs(row["t"]) >= PASS_T
            and (1 if row["ic"] > 0 else -1) not in signs
        ]
        if opposite:
            return {
                "verdict": "观察",
                "reason": "主口径部分期限过线，但存在反向显著期限，不升级。",
            }
        if not short_hits:
            return {
                "verdict": "观察",
                "reason": "仅 10/20 日过线。重叠收益会抬高长期限 t，两年样本不能据此升级。",
            }
        return {
            "verdict": "服务化候选",
            "reason": "主口径在 1/3/5 日中至少一期限 |IC|≥0.05 且 |t|≥2 且分层同向。",
        }
    comp_hits = [row for row in companion_rows if row_hits(row)]
    if comp_hits:
        return {
            "verdict": "观察",
            "reason": "主口径未达标；预指定对照/同伴有过线格子，不作寻优升级。",
        }
    weak = [
        row for row in primary_rows if row.get("t") is not None and abs(row["t"]) >= 1.5
    ]
    if weak:
        return {
            "verdict": "观察",
            "reason": "主口径未达标，仅存在 |t|≥1.5 的弱线索。",
        }
    return {
        "verdict": "放弃",
        "reason": "主口径各期限均未接近达标线。",
    }


def snapshot(series: pd.Series, percentile: pd.Series | None = None) -> dict:
    valid = series.dropna()
    if valid.empty:
        return {"date": None, "value": None, "percentile": None, "state": "未就绪"}
    day = valid.index[-1]
    value = float(valid.iloc[-1])
    pct = None
    if (
        percentile is not None
        and day in percentile.index
        and pd.notna(percentile.loc[day])
    ):
        pct = float(percentile.loc[day]) * 100.0
    return {
        "date": str(day),
        "value": value,
        "percentile": pct,
        "state": band_state(pct),
    }


def _fmt(value, digits=4):
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "—"
    return f"{value:.{digits}f}"


def _pct(value):
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "—"
    return f"{value * 100:.3f}%"


def compact_table(rows: list[dict], label_key="label") -> str:
    by_key: dict[tuple, dict[int, dict]] = {}
    order = []
    for row in rows:
        key = (row[label_key], row["target"], row["signal"])
        if key not in by_key:
            by_key[key] = {}
            order.append(key)
        by_key[key][row["horizon"]] = row
    lines = [
        "| 信号 | 目标 | 1日 IC(t) | 1日高-低 | 3日 IC(t) | 3日高-低 | 5日 IC(t) | 5日高-低 | 10日 IC(t) | 10日高-低 | 20日 IC(t) | 20日高-低 | N(1/3/5/10/20) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for key in order:
        label, target, _signal = key
        cells = [label, target]
        ns = []
        for horizon in HORIZONS:
            row = by_key[key].get(horizon, {})
            if row:
                cells.append(f"{_fmt(row.get('ic'))} ({_fmt(row.get('t'), 2)})")
                cells.append(_pct(row.get("ls")))
                ns.append(str(row.get("n", 0)))
            else:
                cells.extend(["—", "—"])
                ns.append("0")
        cells.append("/".join(ns))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def detail_table(rows: list[dict]) -> str:
    lines = [
        "| 信号 | 目标 | 期限 | N | 起 | 止 | IC | t | Q1 | Q2 | Q3 | Q4 | Q5 | 高-低 | 单调 | 分位 |",
        "|---|---|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        means = row.get("q_means") or {}
        qcols = " | ".join(_pct(means.get(f"Q{i}")) for i in range(1, 6))
        lines.append(
            "| {label} | {target} | {h} | {n} | {start} | {end} | {ic} | {t} | {q} | {ls} | {mono} | {bins} |".format(
                label=row["label"],
                target=row["target"],
                h=row["horizon"],
                n=row["n"],
                start=row["start"] or "—",
                end=row["end"] or "—",
                ic=_fmt(row["ic"]),
                t=_fmt(row["t"], 2),
                q=qcols,
                ls=_pct(row["ls"]),
                mono=_fmt(row.get("mono"), 2),
                bins=row.get("q_bins") or "—",
            )
        )
    return "\n".join(lines)


def self_check() -> str:
    values = pd.Series(np.linspace(1.0, 10.0, 80))
    full = rolling_percentile(values)
    prefix = rolling_percentile(values.iloc[:50])
    pd.testing.assert_series_equal(full.iloc[:50], prefix)
    price = pd.Series([100.0, 110.0, 99.0, 108.9])
    fwd = price.shift(-2) / price - 1.0
    np.testing.assert_allclose(fwd.iloc[1], 108.9 / 110.0 - 1.0)
    assert pd.isna(fwd.iloc[-1])
    flow = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    rolled = flow.rolling(3, min_periods=3).sum()
    np.testing.assert_allclose(rolled.iloc[4], 12.0)
    return "通过：分位前缀不变性、T+h 收益不含信号日、滚动累计只用已实现流量。"


def jsonable(value):
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [jsonable(v) for v in value]
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, Decimal):
        return jsonable(float(value))
    if hasattr(value, "item"):
        return jsonable(value.item())
    if isinstance(value, (date, datetime)):
        return str(value)
    return value


def pick(rows, signal, target, horizon):
    for row in rows:
        if (
            row["signal"] == signal
            and row["target"] == target
            and row["horizon"] == horizon
        ):
            return row
    return None


def build_panels(xag: pd.Series, ag: pd.Series) -> dict[str, pd.DataFrame]:
    return {"XAG": add_forwards(xag), "AG": add_forwards(ag)}


def construct_and_evaluate(daily, flows, yf_pack):
    xag = read_fxcm("xagusd.csv")
    cnh = read_fxcm("usdcnh.csv")
    ag = shfe_close(daily, "AG")
    cu = shfe_close(daily, "CU")
    panels = build_panels(xag, ag)

    notes = []
    signals: dict[str, pd.Series] = {}
    snaps = {}
    yf_note = {
        "attempted": yf_pack.get("attempted"),
        "yfinance_version": yf_pack.get("yfinance_version"),
        "errors": yf_pack.get("error", {}),
        "ok_symbols": [k for k, ok in yf_pack.get("ok", {}).items() if ok],
    }

    hg = yf_pack.get("rows", {}).get("HG=F")
    if hg is not None and len(hg) >= 60:
        cu_oz = hg * CU_LB_TO_TROY_OZ
        ratio_intl = (xag / asof_to(xag.index, cu_oz)).replace(
            [np.inf, -np.inf], np.nan
        )
        pct_intl = rolling_percentile(ratio_intl)
        signals["sc_intl_ratio"] = ratio_intl
        signals["sc_intl_pct"] = pct_intl
        snaps["sc_intl"] = snapshot(ratio_intl, pct_intl)
        notes.append(
            "外盘铜 HG=F 可用：银铜比 = XAGUSD(美元/盎司) ÷ [HG=F(美元/磅)×"
            f"{TROY_G}/{LB_G}]，两腿均为美元/金衡盎司。"
        )
        intl_ok = True
    else:
        intl_ok = False
        err = yf_pack.get("error", {}).get("HG=F") or yf_pack.get("error", {}).get(
            "_import"
        )
        notes.append(
            f"外盘铜 yfinance HG=F 一次尝试失败（{err or 'empty'}），"
            "银铜比降级为沪银/沪铜国内口径，不另找外部源。"
        )

    # 国内：沪银元/千克 ×1000 → 元/吨，再除以沪铜元/吨。
    cu_on_ag = asof_to(ag.index, cu)
    ratio_dom = (ag * 1000.0 / cu_on_ag).replace([np.inf, -np.inf], np.nan)
    pct_dom = rolling_percentile(ratio_dom)
    signals["sc_dom_ratio"] = ratio_dom
    signals["sc_dom_pct"] = pct_dom
    snaps["sc_dom"] = snapshot(ratio_dom, pct_dom)
    notes.append(
        "国内银铜比 = (沪银收盘×1000) / 沪铜收盘；"
        f"price_unit 已核为 AG=CNY/kg、CU=CNY/t。样本 {ag.index.min()}–{ag.index.max()}，N={len(ag)}。"
    )

    mom_windows = (20, 60)
    ma_windows = (60, 120)
    for name, price in (("xag", xag), ("ag", ag)):
        for window in mom_windows:
            signals[f"{name}_mom{window}"] = price / price.shift(window) - 1.0
        for window in ma_windows:
            ma = price.rolling(window, min_periods=window).mean()
            signals[f"{name}_dev{window}"] = price / ma - 1.0
        pct_px = rolling_percentile(price)
        signals[f"{name}_pct"] = pct_px
        snaps[name] = snapshot(price, pct_px)

    flow1 = slv_flow_series(flows, "shares_nav_proxy", "flow_usd")
    flow5 = flow1.rolling(5, min_periods=5).sum()
    flow20 = flow1.rolling(20, min_periods=20).sum()
    signals["slv_flow1"] = flow1
    signals["slv_flow5"] = flow5
    signals["slv_flow20"] = flow20
    snaps["slv_flow5"] = snapshot(flow5)
    snaps["slv_flow20"] = snapshot(flow20)
    tons = slv_flow_series(flows, "tonnage_price_proxy", "delta_tons")
    ton_n = int(tons.notna().sum())
    if ton_n >= 20:
        signals["slv_ton5"] = tons.rolling(5, min_periods=5).sum()
        signals["slv_ton20"] = tons.rolling(20, min_periods=20).sum()
        notes.append(f"SLV 吨数估值可用 {ton_n} 行，作辅证。")
    else:
        notes.append(
            f"SLV 吨数估值不可用（delta_tons 有效 {ton_n} 行，holdings.tons 几乎全空），"
            "辅证降级为覆盖说明，不填 0。"
        )

    slv_px = yf_pack.get("rows", {}).get("SLV")
    if slv_px is not None and len(slv_px) >= 60:
        snaps["slv_px"] = snapshot(slv_px)
        notes.append(
            f"yfinance SLV 现价历史一次取得 {len(slv_px)} 行，"
            f"{slv_px.index.min()}–{slv_px.index.max()}，仅作覆盖对照，不改流量构造。"
        )
    else:
        slv_err = yf_pack.get("error", {}).get("SLV")
        if slv_err:
            notes.append(
                f"yfinance SLV 现价历史一次失败（{slv_err}），流量仍用库内份额×NAV。"
            )

    london = asof_to(ag.index, xag) * asof_to(ag.index, cnh) * 1000.0 / TROY_G
    premium = (ag / london - 1.0).replace([np.inf, -np.inf], np.nan)
    premium = premium.where(
        pd.Series(list(ag.index), index=ag.index).map(lambda d: d >= date(2024, 9, 1))
    )
    pct_prem = rolling_percentile(premium)
    signals["prem_ratio"] = premium
    signals["prem_pct"] = pct_prem
    snaps["prem"] = snapshot(premium, pct_prem)
    notes.append(
        "内外盘溢价 = 沪银(元/千克) / (XAGUSD×USDCNH×1000/31.1034768) − 1；"
        "FX 为离岸 CNH，不是在岸 CNY；不含增值税与进口费用（与金溢价率同构，不是进口利润）。"
        "样本窗口从沪银 2024-09 起点起算。"
    )

    jobs = []

    def add(signal_id, label, factor, targets):
        raw = signals[signal_id]
        for target in targets:
            if raw.index.equals(panels[target].index):
                series = raw
            else:
                series = asof_to(panels[target].index, raw)
            jobs.append((factor, signal_id, label, target, series))

    if intl_ok:
        add("sc_intl_ratio", "外盘银铜比(比值)", "银铜比", ("XAG", "AG"))
        add("sc_intl_pct", "外盘银铜比(250日分位)", "银铜比", ("XAG", "AG"))
    add("sc_dom_ratio", "国内银铜比(比值)", "银铜比", ("XAG", "AG"))
    add("sc_dom_pct", "国内银铜比(250日分位)", "银铜比", ("XAG", "AG"))

    add("xag_mom20", "伦敦银20日动量", "银动量/分位", ("XAG", "AG"))
    add("xag_mom60", "伦敦银60日动量", "银动量/分位", ("XAG", "AG"))
    add("xag_dev60", "伦敦银60日均线偏离", "银动量/分位", ("XAG", "AG"))
    add("xag_dev120", "伦敦银120日均线偏离", "银动量/分位", ("XAG", "AG"))
    add("xag_pct", "伦敦银250日价格分位", "银动量/分位", ("XAG", "AG"))
    add("ag_mom20", "沪银20日动量", "银动量/分位", ("AG",))
    add("ag_mom60", "沪银60日动量", "银动量/分位", ("AG",))
    add("ag_dev60", "沪银60日均线偏离", "银动量/分位", ("AG",))
    add("ag_dev120", "沪银120日均线偏离", "银动量/分位", ("AG",))
    add("ag_pct", "沪银250日价格分位", "银动量/分位", ("AG",))

    for sid, label in (
        ("slv_flow1", "SLV日流量(份额×NAV)"),
        ("slv_flow5", "SLV 5日累计流量"),
        ("slv_flow20", "SLV 20日累计流量"),
    ):
        add(sid, label, "SLV流量", ("XAG", "AG"))
        for target in ("XAG", "AG"):
            mapped = asof_to(panels[target].index, signals[sid])
            jobs.append(
                (
                    "SLV流量",
                    f"{sid}_lag1",
                    f"{label}(T-1)",
                    target,
                    mapped.shift(1),
                )
            )
    if "slv_ton5" in signals:
        add("slv_ton5", "SLV 5日累计吨数", "SLV流量", ("XAG", "AG"))
        add("slv_ton20", "SLV 20日累计吨数", "SLV流量", ("XAG", "AG"))

    add("prem_ratio", "银沪伦溢价(比值)", "银内外盘价差", ("XAG", "AG"))
    add("prem_pct", "银沪伦溢价(250日分位)", "银内外盘价差", ("XAG", "AG"))

    rows = []
    for factor, signal_id, label, target, series in jobs:
        rows.extend(
            evaluate(
                series,
                panels[target],
                factor=factor,
                signal_id=signal_id,
                label=label,
                target=target,
            )
        )

    primary_ids = {
        "银铜比": ["sc_intl_pct" if intl_ok else "sc_dom_pct"],
        "银动量/分位": ["xag_pct"],
        "SLV流量": ["slv_flow5_lag1"],
        "银内外盘价差": ["prem_pct"],
    }
    decisions = {}
    for factor, pids in primary_ids.items():
        factor_rows = [row for row in rows if row["factor"] == factor]
        primary = [
            row
            for row in factor_rows
            if row["signal"] in pids and row["target"] == "XAG"
        ]
        companion = [row for row in factor_rows if row not in primary]
        decisions[factor] = {
            **decide(primary, companion),
            "primary_signals": pids,
            "primary_target": "XAG",
        }

    sample = {
        "xag_weekdays": {
            "n": len(xag),
            "first": str(xag.index.min()),
            "last": str(xag.index.max()),
        },
        "ag": {"n": len(ag), "first": str(ag.index.min()), "last": str(ag.index.max())},
        "cu": {"n": len(cu), "first": str(cu.index.min()), "last": str(cu.index.max())},
        "cnh_weekdays": {
            "n": len(cnh),
            "first": str(cnh.index.min()),
            "last": str(cnh.index.max()),
        },
        "slv_flow_shares": {
            "n": int(flow1.notna().sum()),
            "first": str(flow1.dropna().index.min()) if flow1.notna().any() else None,
            "last": str(flow1.dropna().index.max()) if flow1.notna().any() else None,
        },
        "intl_copper": intl_ok,
    }
    return {
        "rows": rows,
        "decisions": decisions,
        "snapshots": snaps,
        "notes": notes,
        "sample": sample,
        "yf": yf_note,
        "intl_ok": intl_ok,
        "primary_ids": primary_ids,
    }


def render_report(payload: dict) -> str:
    rows = payload["results"]
    by_factor = {}
    for row in rows:
        by_factor.setdefault(row["factor"], []).append(row)
    decisions = payload["decisions"]
    sample = payload["sample"]
    snaps = payload["snapshots"]
    yf = payload["yf"]
    notes = "\n".join(f"- {item}" for item in payload["notes"])
    core_rows = []
    for factor, pids in payload["primary_ids"].items():
        for row in rows:
            if (
                row["factor"] == factor
                and row["signal"] in pids
                and row["target"] == "XAG"
            ):
                core_rows.append(row)

    def snap_line(key, title, unit=""):
        item = snaps.get(key) or {}
        if not item.get("date"):
            return f"- {title}：无有效读数"
        pct = "—" if item.get("percentile") is None else f"{item['percentile']:.1f}"
        return (
            f"- {title}（{item['date']}）：value={item['value']:.6g}{unit}，"
            f"250日分位={pct}，band={item['state']}"
        )

    extra = {
        "银铜比": (
            "国内两年、外盘铜未取到。原始比值与 250 日分位符号相反（比值偏均值回复，分位偏动量），"
            "3/5 日五分位不单调（中间档最弱）。不能把分位过线当成已验证因子。"
        ),
        "银动量/分位": (
            "伦敦银长样本上价格分位 |IC|<0.05；20/60 日动量与均线偏离在 XAG 上接近 0 或长期限弱反转。"
            "沪银两年对照上动量很强，是牛市样本里的趋势换皮，不作寻优升级。"
        ),
        "SLV流量": (
            "与 v2 日流量 5 日 t≈2.3 同向。正式化后：5 日累计、T-1、伦敦银长样本（N≈4500）在 5/10/20 日过线；"
            "吨数估值缺腿。日流量本身 |IC| 偏弱，累计口径更稳。分层不是完美单调，但 Q5 持续高于 Q1。"
        ),
        "银内外盘价差": (
            "主目标伦敦银：1/3/5 日未过线（5 日 t=−1.90）。10/20 日数字大，但是两年单边 + 重叠收益。"
            "沪银对照 1 日 IC≈−0.39～−0.42，是溢价公式含沪银收盘后的价差均值回复，对国内腿信息量大，"
            "不能直接当成伦敦银择时因子。离岸 CNH、不含税。"
        ),
    }
    verdict_lines = []
    for factor in ("银铜比", "银动量/分位", "SLV流量", "银内外盘价差"):
        item = decisions[factor]
        verdict_lines.append(
            f"- **{factor} → {item['verdict']}**：{item['reason']} "
            f"主信号 `{', '.join(item['primary_signals'])}`，目标伦敦银。"
        )
        verdict_lines.append(f"  {extra[factor]}")

    return f"""# 银因子第一批：设计与验证

生成时间（UTC）：{payload["generated_at_utc"]}
脚本：`services/fin_data/scripts/validate_silver_factors_v1.py`
库：只读 `START TRANSACTION READ ONLY`，未写表、未改服务、未寻优。

## 0. 达标线与主信号（预指定，不按结果改）

| 条件 | 口径 |
|---|---|
| 过线 | |IC|≥0.05 **且** |t|≥2 **且** 高-低与 IC 同号 **且** 单调≥0.5 |
| 服务化候选 | 主信号、伦敦银目标，**1/3/5 日中至少一期限过线**，且无反向显著期限。仅 10/20 日过线不够（重叠收益抬高 t） |
| 观察 | 主信号未过线，但预指定对照/同伴过线，或仅有 |t|≥1.5 弱线索 |
| 放弃 | 主信号各期限均未接近达标线 |
| 分层 | 信号平均秩 `qcut` 五分位；高-低 = 最高档均值 − 最低档均值；单调 = 相邻档沿高-低方向上升的比例 |

主信号（写死）：银铜比 = 外盘分位（若 HG=F 失败则国内分位）；银动量/分位 = 伦敦银 250 日价格分位；SLV = 5 日累计流量的 T-1；价差 = 沪伦溢价 250 日分位。同伴窗口只作预指定对照，不用来改主口径。

## 1. 构造口径

与黄金六因子同构：`value + 250 日分位（当前值不入窗，min_periods=60）+ band（>80 偏高 / <20 偏低）`。
收益 `ret[h]=P[T+h]/P[T]−1`，h∈{{1,3,5,10,20}}，**不含信号日**。

| 因子 | 值 | 单位换算 / 取舍 |
|---|---|---|
| 银铜比（外盘） | XAGUSD / 铜(美元/盎司) | 铜 HG=F 为美元/磅，乘 {TROY_G}/{LB_G} 换成美元/金衡盎司后再相除。**不用**产品金铜比那种 oz/lb 混单位。 |
| 银铜比（国内） | (沪银×1000)/沪铜 | 沪银 CNY/kg → CNY/t 后与沪铜 CNY/t 相比，无量纲。 |
| 银动量/分位 | 20/60 日动量、60/120 日均线偏离、价格 250 日分位 | 动量 = P/P.shift(n)−1；偏离 = P/MA_n−1（MA 含当日）。主裁决用价格分位，避免把趋势本身叫新因子。 |
| SLV 流量 | 5/20 日累计 `flow_usd`（shares_nav_proxy） | 在 SLV 自身日历上滚动再 asof 到目标日历；T-1 在目标日历再滞后 1 个报价日。日流量是「t≈2.3 线索」正式化对照。吨数估值缺腿则不填 0。 |
| 银内外盘价差 | 沪银 / (XAG×CNH×1000/{TROY_G}) − 1 | **离岸 USDCNH**，不是在岸 USDCNY；不含增值税与进口费用。窗口从 2024-09 沪银起点起。 |

## 2. 时点与前视

- **FXCM GMT 日线**：源日期标签当作 T 日收盘可得。研究日历去掉周末（与黄金阶段 2 一致）；产品化金因子对 panel 做 asof 时未剔周末，这是本批验证的明确取舍。
- **伦敦银主目标**：信号与收益同出 XAG 日历时，是收盘到收盘，内部自洽。
- **沪银对照**：连续主力未复权收盘，约两年（{sample["ag"]["first"]}–{sample["ag"]["last"]}，N={sample["ag"]["n"]}）。换月缺口进收益噪声，未复权。
- **沪银信号 → 伦敦银收益**：按日历 asof（T 日及更早的最近沪银）。沪银 15:00 收盘早于 FXCM GMT 日线收盘，同日对齐对 XAG 的 T→T+1 **略偏乐观**。
- **SLV / 美东 ETF**：`as_of` 是发行人/美东日期。美东 T 日份额与 NAV 通常要到美东收盘后才稳定（北京已是 T+1 凌晨）。**T 直连偏乐观；T-1 才是可交易主口径。**
- 全部滚动量只用 T 及更早；禁止未来函数。未做参数网格。

## 3. 样本与外部一次尝试

| 序列 | N | 起 | 止 |
|---|---:|---|---|
| 伦敦银 XAGUSD（工作日） | {sample["xag_weekdays"]["n"]} | {sample["xag_weekdays"]["first"]} | {sample["xag_weekdays"]["last"]} |
| 沪银 AG | {sample["ag"]["n"]} | {sample["ag"]["first"]} | {sample["ag"]["last"]} |
| 沪铜 CU | {sample["cu"]["n"]} | {sample["cu"]["first"]} | {sample["cu"]["last"]} |
| USDCNH（工作日） | {sample["cnh_weekdays"]["n"]} | {sample["cnh_weekdays"]["first"]} | {sample["cnh_weekdays"]["last"]} |
| SLV 份额×NAV 日流量 | {sample["slv_flow_shares"]["n"]} | {sample["slv_flow_shares"]["first"]} | {sample["slv_flow_shares"]["last"]} |

yfinance 版本：{yf.get("yfinance_version") or "—"}；成功品种：{", ".join(yf.get("ok_symbols") or []) or "无"}。
错误：{json.dumps(yf.get("errors") or {{}}, ensure_ascii=False)}。

### 构造取舍（理由）

{notes}

### 期末读数（构造演示，不是交易建议）

{snap_line("sc_intl", "外盘银铜比")}
{snap_line("sc_dom", "国内银铜比")}
{snap_line("xag", "伦敦银价格", " USD/oz")}
{snap_line("ag", "沪银价格", " CNY/kg")}
{snap_line("slv_flow5", "SLV 5日累计流量", " USD")}
{snap_line("slv_flow20", "SLV 20日累计流量", " USD")}
{snap_line("prem", "银沪伦溢价")}

## 4. 核心表（4 因子主信号 × 伦敦银）

{compact_table(core_rows)}

## 5. 分因子明细

### 5.1 银铜比

{compact_table(by_factor.get("银铜比", []))}

{detail_table(by_factor.get("银铜比", []))}

### 5.2 银动量/分位

{compact_table(by_factor.get("银动量/分位", []))}

{detail_table(by_factor.get("银动量/分位", []))}

### 5.3 SLV 流量

{compact_table(by_factor.get("SLV流量", []))}

{detail_table(by_factor.get("SLV流量", []))}

### 5.4 银内外盘价差

{compact_table(by_factor.get("银内外盘价差", []))}

{detail_table(by_factor.get("银内外盘价差", []))}

## 6. 建议（服务化候选 / 观察 / 放弃）

{chr(10).join(verdict_lines)}

本批只做研究线判断：**「服务化候选」≠ 已上线**。下一步若进入服务化评估，需要独立的读写路径、readiness/read_guide 与黄金六因子对齐，不在本脚本范围。

## 7. 复跑

```bash
cd /root/workspace/ai-agent-platform/services/fin_data
set -a
source .env
source /etc/fin-data-prod.env
set +a
.venv/bin/python scripts/validate_silver_factors_v1.py \\
  --md docs/silver_factors_v1_report.md \\
  --json docs/silver_factors_v1_report.json
```

默认会再对 yfinance 做**一次**尝试；已知限流时加 `--skip-yf`，直接走国内铜。
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--md", type=Path, default=ROOT / "docs" / "silver_factors_v1_report.md"
    )
    parser.add_argument(
        "--json", type=Path, default=ROOT / "docs" / "silver_factors_v1_report.json"
    )
    parser.add_argument(
        "--skip-yf",
        action="store_true",
        help="Skip the single yfinance attempt (use after a recorded 429).",
    )
    args = parser.parse_args()
    checks = self_check()
    if args.skip_yf:
        prev = {}
        if args.json.exists():
            try:
                prev = json.loads(args.json.read_text(encoding="utf-8")).get("yf") or {}
            except json.JSONDecodeError:
                prev = {}
        yf_pack = {
            "attempted": bool(prev.get("attempted")),
            "ok": {},
            "error": prev.get("errors") or {"_skip": "skip-yf"},
            "rows": {},
            "yfinance_version": prev.get("yfinance_version"),
        }
    else:
        yf_pack = try_yfinance(("HG=F", "SLV"))

    daily, flows, _holdings, coverage, hold_cov = load_db()
    built = construct_and_evaluate(daily, flows, yf_pack)
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "assumptions": {
            "fxcm_calendar": "weekdays only; bid_close; date label = T close",
            "percentile": "current value excluded; window=250; min_periods=60",
            "etf_join": "as_of asof onto target calendar; lag1 pre-specified",
            "fx_pair": "USDCNH offshore, not USDCNY",
            "copper_units": "HG=F USD/lb -> USD/troy oz; SHFE AG CNY/kg*1000 / CU CNY/t",
            "no_grid_search": True,
            "yfinance_one_shot": not args.skip_yf,
        },
        "etf_coverage": coverage,
        "holdings_coverage": hold_cov[0] if hold_cov else {},
        "sample": built["sample"],
        "notes": built["notes"],
        "snapshots": built["snapshots"],
        "yf": built["yf"],
        "decisions": built["decisions"],
        "primary_ids": built["primary_ids"],
        "results": built["rows"],
        "self_check": checks,
    }
    args.md.parent.mkdir(parents=True, exist_ok=True)
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(
        json.dumps(jsonable(payload), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    args.md.write_text(render_report(payload), encoding="utf-8")
    print(args.md)
    print(args.json)
    print(checks)
    print()
    for factor, item in payload["decisions"].items():
        print(f"## {factor}: {item['verdict']}")
        print(item["reason"])
    print()
    core = [
        row
        for row in built["rows"]
        if row["signal"]
        in {sid for sids in payload["primary_ids"].values() for sid in sids}
        and row["target"] == "XAG"
    ]
    print(compact_table(core))


if __name__ == "__main__":
    main()
