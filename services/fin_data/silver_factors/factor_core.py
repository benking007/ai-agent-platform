"""SLV 流量因子纯计算核（无写库）。

口径对齐 `docs/silver_factors_v1_report.md` 主信号 `slv_flow5_lag1`：
SLV 自身日历上对 shares_nav_proxy 的 flow_usd 做 5 日累计，再 T-1；
250 日分位（当前值不入窗，min_periods=60）；band >80 偏高 / <20 偏低。
吨数代理缺腿不填 0。阈值写死，不调参。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

PCT_LOOKBACK = 250
PCT_MIN = 60
BAND_HI = 80.0
BAND_LO = 20.0
FLOW_WINDOW = 5
LAG_DAYS = 1
METHOD = "shares_nav_proxy"
TICKER = "SLV"

FACTOR_META: dict[str, str] = {
    "silver_etf_flow": "银ETF流量",
}
FACTOR_KEYS = tuple(FACTOR_META)
BAND_STATES = ("偏高", "正常", "偏低", "未就绪")

READINESS_ACTIVE = "active"
READINESS_DORMANT = "dormant"
READINESS_UNAVAILABLE = "unavailable"
READINESS_VALUES = (READINESS_ACTIVE, READINESS_DORMANT, READINESS_UNAVAILABLE)
READ_GUIDE_MAX_LEN = 60


def parse_date(value: str | None) -> pd.Timestamp | None:
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return pd.Timestamp(text)


def to_iso(value: Any) -> str | None:
    if value is None or pd.isna(value):
        return None
    ts = pd.Timestamp(value)
    return ts.strftime("%Y-%m-%d")


def _finite(value: Any) -> float | None:
    if value is None or pd.isna(value):
        return None
    number = float(value)
    if not np.isfinite(number):
        return None
    return number


def _round(value: float | None, digits: int = 4) -> float | None:
    number = _finite(value)
    if number is None:
        return None
    return round(number, digits)


def rolling_percentile(series, window: int = PCT_LOOKBACK, min_periods: int = PCT_MIN):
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


def band_state(percentile: float | None) -> str:
    if percentile is None:
        return "未就绪"
    if percentile > BAND_HI:
        return "偏高"
    if percentile < BAND_LO:
        return "偏低"
    return "正常"


def flow_frame_from_rows(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """只保留 shares_nav_proxy；flow_usd 缺测保持 NaN，禁止填 0。"""
    frame = pd.DataFrame(list(rows or []))
    if frame.empty:
        return pd.DataFrame(columns=["as_of", "flow_usd"])
    if "method" in frame.columns:
        frame = frame[frame["method"].astype(str) == METHOD]
    if frame.empty:
        return pd.DataFrame(columns=["as_of", "flow_usd"])
    frame = frame.copy()
    frame["as_of"] = pd.to_datetime(frame["as_of"], errors="coerce")
    frame["flow_usd"] = pd.to_numeric(frame.get("flow_usd"), errors="coerce")
    frame = (
        frame.dropna(subset=["as_of"])
        .sort_values("as_of")
        .drop_duplicates("as_of", keep="last")
        .reset_index(drop=True)
    )
    return frame[["as_of", "flow_usd"]]


def compute_silver_etf_flow(
    flows: pd.DataFrame | list[dict[str, Any]],
    *,
    tons_available: bool = False,
) -> list[dict[str, Any]]:
    """在 SLV 日历上算 5 日累计再 T-1，附 250 日分位与 band。"""
    frame = (
        flows
        if isinstance(flows, pd.DataFrame)
        else flow_frame_from_rows(list(flows or []))
    )
    if frame is None or frame.empty:
        return []
    if "as_of" not in frame.columns:
        raise ValueError("flows missing as_of")
    work = frame.copy()
    work["as_of"] = pd.to_datetime(work["as_of"], errors="coerce")
    work["flow_usd"] = pd.to_numeric(work.get("flow_usd"), errors="coerce")
    work = (
        work.dropna(subset=["as_of"])
        .sort_values("as_of")
        .drop_duplicates("as_of", keep="last")
        .reset_index(drop=True)
    )
    if work.empty:
        return []
    daily = pd.Series(work["flow_usd"].to_numpy(), dtype=float)
    flow5 = daily.rolling(FLOW_WINDOW, min_periods=FLOW_WINDOW).sum()
    lagged = flow5.shift(LAG_DAYS)
    pct = rolling_percentile(lagged, PCT_LOOKBACK, PCT_MIN)
    tons_note = (
        "吨数代理可用作辅证。"
        if tons_available
        else "吨数代理缺腿不填0。"
    )
    rows: list[dict[str, Any]] = []
    for i, day in enumerate(work["as_of"]):
        value = _finite(lagged.iloc[i])
        percentile = None if pd.isna(pct.iloc[i]) else float(pct.iloc[i]) * 100.0
        state = band_state(percentile)
        if value is None:
            note = f"SLV {FLOW_WINDOW}日累计(shares_nav_proxy,T-1)未就绪。{tons_note}"
        elif percentile is None:
            note = (
                f"SLV {FLOW_WINDOW}日累计(shares_nav_proxy,T-1) "
                f"{value:.4f} USD，{PCT_LOOKBACK}日分位未就绪。{tons_note}"
            )
        else:
            note = (
                f"SLV {FLOW_WINDOW}日累计(shares_nav_proxy,T-1) "
                f"{value:.4f} USD，{PCT_LOOKBACK}日分位{percentile:.1f}，{state}。"
                f"{tons_note}"
            )
        rows.append(
            {
                "date": to_iso(day),
                "factor_key": "silver_etf_flow",
                "name": FACTOR_META["silver_etf_flow"],
                "value": _round(value),
                "percentile": _round(percentile),
                "state": state,
                "note": note,
            }
        )
    return rows


def rows_as_of(
    history: list[dict[str, Any]],
    as_of: str | None,
    factor_key: str | None = None,
) -> list[dict[str, Any]]:
    """取 as_of 当日（含）最近一条；factor_key 过滤。"""
    wanted = [row for row in history if row.get("factor_key") in FACTOR_META]
    if factor_key:
        wanted = [row for row in wanted if row.get("factor_key") == factor_key]
    if as_of:
        cut = to_iso(parse_date(as_of))
        wanted = [row for row in wanted if (row.get("date") or "") <= (cut or "")]
    if not wanted:
        return []
    latest = max(row.get("date") or "" for row in wanted)
    return [row for row in wanted if row.get("date") == latest]


def _limit_guide_text(text: str) -> str:
    cleaned = str(text).strip()
    if len(cleaned) <= READ_GUIDE_MAX_LEN:
        return cleaned
    return cleaned[:READ_GUIDE_MAX_LEN]


def _fmt4(value: float) -> str:
    return f"{float(value):.4f}"


def _fmt_pct(value: float) -> str:
    return f"{float(value):.1f}"


def _pack_guide(readiness: str, rule: str, reading: str, caveat: str) -> dict[str, Any]:
    return {
        "readiness": readiness,
        "read_guide": {
            "rule": _limit_guide_text(rule),
            "reading": _limit_guide_text(reading),
            "caveat": _limit_guide_text(caveat),
        },
    }


def catalog_threshold_markers() -> dict[str, tuple[str, ...]]:
    return {
        "silver_etf_flow": (
            str(FLOW_WINDOW),
            "T-1",
            "shares_nav_proxy",
            f">{BAND_HI:g}",
            f"<{BAND_LO:g}",
            str(PCT_LOOKBACK),
        )
    }


def _flow_rule() -> str:
    return (
        f"SLV份额×NAV{FLOW_WINDOW}日累计T-1；"
        f"{PCT_LOOKBACK}日分位>{BAND_HI:g}偏高、<{BAND_LO:g}偏低。"
    )


def _flow_caveat() -> str:
    return "美东T日北京已T+1；吨数缺腿不填0。T直连偏乐观。"


def _guide_silver_etf_flow(row: dict[str, Any]) -> dict[str, Any]:
    value = _finite(row.get("value"))
    percentile = _finite(row.get("percentile"))
    caveat = _flow_caveat()
    rule = _flow_rule()
    if value is None:
        return _pack_guide(
            READINESS_UNAVAILABLE,
            rule,
            f"SLV {FLOW_WINDOW}日累计或T-1滞后尚未形成，读数未就绪。",
            caveat,
        )
    if percentile is None:
        reading = (
            f"当期流量{_fmt4(value)}美元，{PCT_LOOKBACK}日分位未就绪，暂不按分位分档。"
        )
        return _pack_guide(READINESS_ACTIVE, rule, reading, caveat)
    state = band_state(percentile)
    reading = (
        f"当期流量{_fmt4(value)}美元，{PCT_LOOKBACK}日分位{_fmt_pct(percentile)}，"
        f"按口径属{state}。"
    )
    return _pack_guide(READINESS_ACTIVE, rule, reading, caveat)


_READ_GUIDE_BUILDERS = {
    "silver_etf_flow": _guide_silver_etf_flow,
}


def build_read_guide(
    factor_key: str, row: dict[str, Any] | None = None
) -> dict[str, Any]:
    """读时现算 readiness + read_guide；不写库、不改计算核。"""
    payload = row or {}
    builder = _READ_GUIDE_BUILDERS.get(factor_key)
    if builder is None:
        return _pack_guide(
            READINESS_UNAVAILABLE,
            "未知因子，无判读口径。",
            "无法判读。",
            "勿引用未知因子读数。",
        )
    return builder(payload)
