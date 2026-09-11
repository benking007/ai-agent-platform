"""黄金六因子纯计算核（无 I/O 副作用以外的读 CSV）。

口径从 `scripts/validate_cn_factors.py` / `scripts/validate_macro.py` 抽取复制，
阈值写死，不调参。本模块不导入、不修改那两份校验脚本。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
PANEL_PATH = ROOT / "data" / "clean" / "panel.csv"
RAW_DIR = ROOT / "data" / "raw"

TROY_G = 31.1034768
A_MA = 20
A_BAND = 60
C_DRAWDOWN = -0.10
C_RECOVER = 0.97
C_MEDIAN = -1.49
C_WEAK = 0.0
BETA_W120 = 120
REGIME_LOOKBACK = 250
REGIME_MIN = 120
REGIME_LO = 0.30
REGIME_HI = 0.70
PCT_LOOKBACK = 250
PCT_MIN = 60
CROWD_EXTREME_HI = 90.0
CROWD_HI = 80.0
CROWD_LO = 20.0
CROWD_EXTREME_LO = 10.0
BAND_HI = 80.0
BAND_LO = 20.0

FACTOR_META: dict[str, str] = {
    "gold_etf_entry": "黄金ETF进场信号",
    "gold_smart_money": "黄金聪明钱",
    "gold_crowding": "黄金拥挤度",
    "gold_anchoring": "黄金定价锚",
    "gold_sge_premium": "黄金溢价率",
    "gold_gsr": "金银比",
}
FACTOR_KEYS = tuple(FACTOR_META)

ENTRY_STATES = ("进场", "观望")
SMART_STATES = ("承接强", "承接一般", "承接偏弱", "当前无活跃下跌段")
CROWD_STATES = ("极端拥挤", "偏拥挤", "正常", "偏折价", "极端折价", "未就绪")
ANCHOR_STATES = ("利率模式", "混合", "央行模式", "未就绪")
BAND_STATES = ("偏高", "正常", "偏低", "未就绪")

READINESS_ACTIVE = "active"
READINESS_DORMANT = "dormant"
READINESS_UNAVAILABLE = "unavailable"
READINESS_VALUES = (READINESS_ACTIVE, READINESS_DORMANT, READINESS_UNAVAILABLE)
READ_GUIDE_MAX_LEN = 60
SMART_IDLE_STATE = "当前无活跃下跌段"
# 与计算常量同源的展示阈值，禁止另写数字。
SMART_STRONG = C_MEDIAN
SMART_WEAK = C_WEAK
SMART_DRAWDOWN_PCT = round(abs(C_DRAWDOWN) * 100)
ENTRY_MA = A_MA
ENTRY_BAND = A_BAND
ANCHOR_LO_PCT = round(REGIME_LO * 100)
ANCHOR_HI_PCT = round(REGIME_HI * 100)
_LAST_DONE_RATIO_RE = re.compile(r"最近完成段留存率(-?\d+(?:\.\d+)?)")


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


def to_yyyymmdd(value: Any) -> str | None:
    iso = to_iso(value)
    return iso.replace("-", "") if iso else None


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


def _row(
    date,
    key: str,
    value: float | None,
    percentile: float | None,
    state: str,
    note: str,
) -> dict[str, Any]:
    return {
        "date": to_iso(date),
        "factor_key": key,
        "name": FACTOR_META[key],
        "value": _round(value),
        "percentile": _round(percentile),
        "state": state,
        "note": note,
    }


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


def rolling_beta(y, x, window: int):
    xp, yp = x.shift(1), y.shift(1)
    valid = xp.rolling(window).count().ge(window) & yp.rolling(window).count().ge(
        window
    )
    vx = xp.rolling(window).var(ddof=0)
    cov = xp.rolling(window).cov(yp, ddof=0)
    beta = cov / vx.where(vx.gt(0))
    return beta.where(valid)


def asof_series(target_dates, source, value):
    src = pd.DataFrame(
        {"date": pd.to_datetime(source["date"]), "value": pd.Series(value).to_numpy()}
    ).dropna()
    src = src.sort_values("date")
    left = pd.DataFrame(
        {
            "ord": np.arange(len(target_dates)),
            "date": pd.to_datetime(target_dates),
        }
    )
    merged = pd.merge_asof(
        left.sort_values("date"), src, on="date", direction="backward"
    )
    return merged.sort_values("ord")["value"].reset_index(drop=True)


def read_csv(name: str, raw_dir: Path | None = None) -> pd.DataFrame:
    path = (raw_dir or RAW_DIR) / name
    if not path.exists():
        raise FileNotFoundError(path)
    frame = pd.read_csv(path)
    if "date" not in frame.columns:
        raise ValueError(f"{name}: missing date")
    frame["date"] = pd.to_datetime(frame["date"], errors="raise")
    return frame.sort_values("date").reset_index(drop=True)


def to_num(frame: pd.DataFrame, column: str) -> pd.Series:
    return pd.to_numeric(frame[column], errors="coerce")


def read_panel(path: Path | None = None) -> pd.DataFrame:
    panel_path = path or PANEL_PATH
    raw = pd.read_csv(panel_path)
    needed = [
        "date",
        "etf_share_size_total_share",
        "etf_daily_close",
        "etf_nav_unit_nav",
    ]
    missing = [c for c in needed if c not in raw.columns]
    if missing:
        raise ValueError(f"panel missing columns: {missing}")
    frame = pd.DataFrame(
        {
            "date": pd.to_datetime(raw["date"], errors="raise"),
            "share": pd.to_numeric(raw["etf_share_size_total_share"], errors="coerce"),
            "price": pd.to_numeric(raw["etf_daily_close"], errors="coerce"),
            "unit_nav": pd.to_numeric(raw["etf_nav_unit_nav"], errors="coerce"),
        }
    ).sort_values("date")
    frame = frame.reset_index(drop=True)
    if frame.date.isna().any() or frame.date.duplicated().any():
        raise ValueError("panel: invalid/duplicate dates")
    frame["known"] = frame.share.shift(1)
    return frame


def entry_signals(
    known: pd.Series,
) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
    ma = known.rolling(A_MA, min_periods=A_MA).mean()
    upper = ma.shift(1).rolling(A_BAND, min_periods=A_BAND).max()
    lower = ma.shift(1).rolling(A_BAND, min_periods=A_BAND).min()
    high, low = ma.gt(upper), ma.lt(lower)
    up = high & ~high.shift(1, fill_value=False)
    down = low & ~low.shift(1, fill_value=False)
    span = upper - lower
    pos = (ma - lower) / span.where(span.gt(0))
    value = (2.0 * pos - 1.0).clip(-1.0, 1.0)
    return up, down, value, ma


def compute_etf_entry(panel: pd.DataFrame) -> list[dict[str, Any]]:
    """持仓态：上穿当日起「进场」至下一次下穿；下穿当日起「观望」至下一次上穿。

    与阶段 3 `validate_cn_factors.strategy` / R1 的持仓标记一致（空仓遇上穿开、
    持仓遇下穿平、不叠仓）。样本末日强平只属于回测记账，日频读数保持持仓。
    预热（区间未形成）维持观望 + 未就绪文案。
    """
    up, down, value, _ma = entry_signals(panel.known)
    rows = []
    holding = False
    last_up: str | None = None
    last_down: str | None = None
    for i, day in enumerate(panel.date):
        ready = pd.notna(value.iloc[i])
        if bool(up.iloc[i]):
            if not holding:
                last_up = to_iso(day)
            holding = True
        elif bool(down.iloc[i]):
            holding = False
            last_down = to_iso(day)
        state = "进场" if holding else "观望"
        reading = float(value.iloc[i]) if ready else None
        if not ready:
            note = "MA20 与此前60日区间尚未形成，观望。"
        elif holding:
            note = (
                f"处于进场状态（上穿于 {last_up}），当前读数 {reading:.4f}"
                "（-1=下沿，1=上沿）。"
            )
        elif last_up is not None:
            note = (
                f"空仓观望（最近下穿于 {last_down}），当前读数 {reading:.4f}"
                "（-1=下沿，1=上沿）。"
            )
        else:
            note = f"尚无进场信号，当前读数 {reading:.4f}（-1=下沿，1=上沿）。"
        rows.append(_row(day, "gold_etf_entry", reading, None, state, note))
    return rows


def _smart_state(ratio: float) -> str:
    if ratio < C_MEDIAN:
        return "承接强"
    if ratio > C_WEAK:
        return "承接偏弱"
    return "承接一般"


def compute_smart_money(panel: pd.DataFrame) -> list[dict[str, Any]]:
    price = np.asarray(panel.price, dtype=float)
    share = np.asarray(panel.share, dtype=float)
    n = len(panel)
    peak = 0
    active = False
    trough = 0
    last_done: dict[str, Any] | None = None
    rows: list[dict[str, Any]] = []
    for i in range(n):
        if i > 0 and np.isfinite(price[i]):
            if not active:
                if np.isfinite(price[peak]) and price[i] > price[peak]:
                    peak = i
                if (
                    np.isfinite(price[peak])
                    and price[i] / price[peak] - 1 <= C_DRAWDOWN
                ):
                    active = True
                    trough = i
            if active:
                if price[i] < price[trough]:
                    trough = i
                recovered = price[i] >= C_RECOVER * price[peak]
                window = price[max(0, i - 20) : i]
                window = window[np.isfinite(window)]
                new_high = len(window) > 0 and price[i] > window.max()
                if i > trough and (recovered or new_high):
                    pr = price[trough] / price[peak] - 1
                    hr = (
                        share[trough] / share[peak] - 1
                        if np.isfinite(share[trough])
                        and np.isfinite(share[peak])
                        and share[peak] > 0
                        else np.nan
                    )
                    done_ratio = hr / pr if np.isfinite(hr) and pr != 0 else np.nan
                    last_done = {
                        "peak": to_iso(panel.date.iloc[peak]),
                        "trough": to_iso(panel.date.iloc[trough]),
                        "end": to_iso(panel.date.iloc[i]),
                        "ratio": _round(done_ratio),
                    }
                    peak, trough, active = i, i, False
        day = panel.date.iloc[i]
        if active:
            pr = (
                price[i] / price[peak] - 1
                if np.isfinite(price[i]) and price[peak]
                else np.nan
            )
            hr = (
                share[i] / share[peak] - 1
                if np.isfinite(share[i])
                and np.isfinite(share[peak])
                and share[peak] > 0
                else np.nan
            )
            ratio = (
                hr / pr if np.isfinite(hr) and np.isfinite(pr) and pr != 0 else np.nan
            )
            if np.isfinite(ratio):
                state = _smart_state(float(ratio))
                note = (
                    f"活跃下跌段内实时留存率{ratio:.4f}"
                    f"（份额变化%/价格变化%，前高{to_iso(panel.date.iloc[peak])}），"
                    f"{state}（境内完成段中位{C_MEDIAN}）。"
                )
                rows.append(
                    _row(day, "gold_smart_money", float(ratio), None, state, note)
                )
            else:
                rows.append(
                    _row(
                        day,
                        "gold_smart_money",
                        None,
                        None,
                        "承接一般",
                        f"活跃下跌段中留存率不可算（价格变化为0或份额缺失），前高{to_iso(panel.date.iloc[peak])}。",
                    )
                )
        else:
            if last_done and last_done["ratio"] is not None:
                note = (
                    f"当前无活跃下跌段；最近完成段留存率{last_done['ratio']:.4f}"
                    f"（前高{last_done['peak']}至谷底{last_done['trough']}，确认{last_done['end']}）。"
                )
            elif last_done:
                note = (
                    f"当前无活跃下跌段；最近完成段前高{last_done['peak']}"
                    f"至谷底{last_done['trough']}，留存率缺失。"
                )
            else:
                note = "当前无活跃下跌段，尚无已完成下跌段可作参考。"
            rows.append(
                _row(day, "gold_smart_money", None, None, "当前无活跃下跌段", note)
            )
    return rows


def _crowd_state(percentile: float | None) -> str:
    if percentile is None:
        return "未就绪"
    if percentile > CROWD_EXTREME_HI:
        return "极端拥挤"
    if percentile > CROWD_HI:
        return "偏拥挤"
    if percentile < CROWD_EXTREME_LO:
        return "极端折价"
    if percentile < CROWD_LO:
        return "偏折价"
    return "正常"


def compute_crowding(panel: pd.DataFrame) -> list[dict[str, Any]]:
    tradeable = panel.price / panel.unit_nav.shift(1) - 1
    pct = rolling_percentile(tradeable)
    rows = []
    for i, day in enumerate(panel.date):
        prem = _finite(tradeable.iloc[i])
        value = None if prem is None else prem * 100.0
        percentile = None if pd.isna(pct.iloc[i]) else float(pct.iloc[i]) * 100.0
        state = _crowd_state(percentile)
        if value is None:
            note = "可交易溢价（close/unit_nav.shift(1)−1）缺失。"
        elif percentile is None:
            note = f"可交易溢价{value:.4f}%，250日分位未就绪。"
        else:
            note = f"可交易溢价{value:.4f}%，250日分位{percentile:.1f}，{state}。"
        rows.append(_row(day, "gold_crowding", value, percentile, state, note))
    return rows


def _band_state(percentile: float | None) -> str:
    if percentile is None:
        return "未就绪"
    if percentile > BAND_HI:
        return "偏高"
    if percentile < BAND_LO:
        return "偏低"
    return "正常"


def _anchor_state(percentile: float | None) -> str:
    if percentile is None:
        return "未就绪"
    if percentile < REGIME_LO * 100.0:
        return "利率模式"
    if percentile > REGIME_HI * 100.0:
        return "央行模式"
    return "混合"


def compute_anchoring(
    panel: pd.DataFrame, xau: pd.DataFrame, tips: pd.DataFrame
) -> list[dict[str, Any]]:
    frame = pd.DataFrame({"date": pd.to_datetime(xau["date"]), "price": xau["price"]})
    frame = frame.sort_values("date").reset_index(drop=True)
    frame["tips"] = asof_series(frame.date, tips, tips["y10"])
    frame["g_ret"] = frame.price.pct_change(fill_method=None)
    frame["d_tips"] = frame.tips.diff()
    frame["beta"] = rolling_beta(frame.g_ret, frame.d_tips, BETA_W120)
    frame["pct"] = rolling_percentile(frame.beta, REGIME_LOOKBACK, REGIME_MIN)
    mapped_pct = asof_series(panel.date, frame, frame.pct)
    mapped_beta = asof_series(panel.date, frame, frame.beta)
    rows = []
    for i, day in enumerate(panel.date):
        percentile = (
            None if pd.isna(mapped_pct.iloc[i]) else float(mapped_pct.iloc[i]) * 100.0
        )
        beta = _finite(mapped_beta.iloc[i])
        state = _anchor_state(percentile)
        value = percentile
        if percentile is None:
            note = "金价对TIPS 10Y的120日beta及其250日分位尚未就绪。"
        else:
            beta_txt = "—" if beta is None else f"{beta:.4f}"
            note = (
                f"XAUUSD对TIPS 10Y的120日滚动beta={beta_txt}，"
                f"250日分位{percentile:.1f}，{state}。"
            )
        rows.append(_row(day, "gold_anchoring", value, percentile, state, note))
    return rows


def compute_sge_premium(
    panel: pd.DataFrame,
    au: pd.DataFrame,
    xau: pd.DataFrame,
    usdcnh: pd.DataFrame,
) -> list[dict[str, Any]]:
    au_s = asof_series(
        panel.date, au.dropna(subset=["price"]), au.dropna(subset=["price"]).price
    )
    xau_s = asof_series(
        panel.date, xau.dropna(subset=["price"]), xau.dropna(subset=["price"]).price
    )
    cnh_s = asof_series(
        panel.date, usdcnh.dropna(subset=["fx"]), usdcnh.dropna(subset=["fx"]).fx
    )
    london = xau_s * cnh_s / TROY_G
    spread = au_s / london - 1
    pct = rolling_percentile(spread)
    rows = []
    for i, day in enumerate(panel.date):
        raw = _finite(spread.iloc[i])
        value = None if raw is None else raw * 100.0
        percentile = None if pd.isna(pct.iloc[i]) else float(pct.iloc[i]) * 100.0
        state = _band_state(percentile)
        if value is None:
            note = "沪伦价差缺失（Au99.99 / XAUUSD / USDCNH 未齐）。"
        elif percentile is None:
            note = f"沪伦价差{value:.4f}%，250日分位未就绪。"
        else:
            note = f"沪伦价差{value:.4f}%（Au99.99×{TROY_G}/(XAUUSD×USDCNH)−1），250日分位{percentile:.1f}，{state}。"
        rows.append(_row(day, "gold_sge_premium", value, percentile, state, note))
    return rows


def compute_gsr(
    panel: pd.DataFrame, xau: pd.DataFrame, xag: pd.DataFrame
) -> list[dict[str, Any]]:
    gold = xau.dropna(subset=["price"]).copy()
    silver = xag.dropna(subset=["price"])
    gold["xag"] = asof_series(gold.date, silver, silver.price)
    gold["gsr"] = gold.price / gold.xag
    gold["pct"] = rolling_percentile(gold.gsr)
    mapped = asof_series(panel.date, gold, gold.gsr)
    mapped_pct = asof_series(panel.date, gold, gold.pct)
    rows = []
    for i, day in enumerate(panel.date):
        value = _finite(mapped.iloc[i])
        percentile = (
            None if pd.isna(mapped_pct.iloc[i]) else float(mapped_pct.iloc[i]) * 100.0
        )
        state = _band_state(percentile)
        if value is None:
            note = "金银比缺失（XAUUSD/XAGUSD 未齐）。"
        elif percentile is None:
            note = f"金银比{value:.4f}，250日分位未就绪。"
        else:
            note = f"金银比{value:.4f}（XAUUSD/XAGUSD），250日分位{percentile:.1f}，{state}。"
        rows.append(_row(day, "gold_gsr", value, percentile, state, note))
    return rows


def load_inputs(
    *,
    panel_path: Path | None = None,
    raw_dir: Path | None = None,
) -> dict[str, Any]:
    raw_dir = raw_dir or RAW_DIR
    panel = read_panel(panel_path)
    xau = read_csv("xauusd.csv", raw_dir)
    xau["price"] = to_num(xau, "bid_close")
    au = read_csv("au9999.csv", raw_dir)
    au["price"] = to_num(au, "close")
    tips = read_csv("tips_10y.csv", raw_dir)
    tips["y10"] = to_num(tips, "y10")
    usdcnh = read_csv("usdcnh.csv", raw_dir)
    usdcnh["fx"] = to_num(usdcnh, "bid_close")
    xag = read_csv("xagusd.csv", raw_dir)
    xag["price"] = to_num(xag, "bid_close")
    return {
        "panel": panel,
        "xau": xau,
        "au": au,
        "tips": tips,
        "usdcnh": usdcnh,
        "xag": xag,
    }


def compute_factor_history(
    as_of: str | None = None,
    *,
    data: dict[str, Any] | None = None,
    panel_path: Path | None = None,
    raw_dir: Path | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """计算截至 as_of（含）的全部交易日 × 6 因子。默认用主表最新日。"""
    bundle = data or load_inputs(panel_path=panel_path, raw_dir=raw_dir)
    panel = bundle["panel"].copy()
    target = parse_date(as_of)
    if target is not None:
        panel = panel[panel.date <= target].reset_index(drop=True)
    if panel.empty:
        raise ValueError(f"no panel rows on or before {as_of}")
    as_of_iso = to_iso(panel.date.iloc[-1])
    assert as_of_iso is not None
    chunks = [
        compute_etf_entry(panel),
        compute_smart_money(panel),
        compute_crowding(panel),
        compute_anchoring(panel, bundle["xau"], bundle["tips"]),
        compute_sge_premium(panel, bundle["au"], bundle["xau"], bundle["usdcnh"]),
        compute_gsr(panel, bundle["xau"], bundle["xag"]),
    ]
    rows: list[dict[str, Any]] = []
    for chunk in chunks:
        rows.extend(chunk)
    rows.sort(
        key=lambda item: (item["date"] or "", FACTOR_KEYS.index(item["factor_key"]))
    )
    return as_of_iso, rows


def compute_factors(
    as_of: str | None = None,
    *,
    data: dict[str, Any] | None = None,
    panel_path: Path | None = None,
    raw_dir: Path | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """只返回 as_of 当日 6 因子。"""
    as_of_iso, history = compute_factor_history(
        as_of, data=data, panel_path=panel_path, raw_dir=raw_dir
    )
    latest = [row for row in history if row["date"] == as_of_iso]
    return as_of_iso, latest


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


def last_done_ratio_from_note(note: str | None) -> float | None:
    """从既有 note 解析最近完成段留存率；不新增距段天数/回撤等计算。"""
    if not note:
        return None
    match = _LAST_DONE_RATIO_RE.search(str(note))
    if not match:
        return None
    return _finite(match.group(1))


def catalog_threshold_markers() -> dict[str, tuple[str, ...]]:
    """catalog factor_desc 必须包含的阈值数字串（防口径漂移）。"""
    return {
        "gold_etf_entry": (f"MA{ENTRY_MA}", str(ENTRY_BAND)),
        "gold_smart_money": (
            f"{SMART_STRONG:g}",
            f">{SMART_WEAK:g}",
            f"{SMART_DRAWDOWN_PCT}",
        ),
        "gold_crowding": (
            f">{CROWD_EXTREME_HI:g}",
            f">{CROWD_HI:g}",
            f"<{CROWD_LO:g}",
            f"<{CROWD_EXTREME_LO:g}",
        ),
        "gold_anchoring": (f"<{ANCHOR_LO_PCT}", f">{ANCHOR_HI_PCT}"),
        "gold_sge_premium": (f"{TROY_G:.7f}", str(PCT_LOOKBACK)),
        "gold_gsr": (f">{BAND_HI:g}", f"<{BAND_LO:g}"),
    }


def _entry_rule() -> str:
    return (
        f"MA{ENTRY_MA}上穿此前{ENTRY_BAND}日区间=进场并保持至下穿；"
        "下穿后观望；读数∈[-1,1]（-1下沿/1上沿）。"
    )


def _smart_rule() -> str:
    return (
        f"仅活跃下跌段（回撤≥{SMART_DRAWDOWN_PCT}%）有值；"
        f"留存率<{SMART_STRONG:g}承接强、>{SMART_WEAK:g}承接偏弱、其间一般。"
    )


def _crowd_rule() -> str:
    return (
        f"可交易溢价=(收盘/前日净值−1)×100；{PCT_LOOKBACK}日分位"
        f">{CROWD_EXTREME_HI:g}极端拥挤、>{CROWD_HI:g}偏拥挤、"
        f"<{CROWD_LO:g}偏折价、<{CROWD_EXTREME_LO:g}极端折价。"
    )


def _anchor_rule() -> str:
    return (
        f"XAUUSD对TIPS 10Y的{BETA_W120}日beta之{REGIME_LOOKBACK}日分位："
        f"<{ANCHOR_LO_PCT}利率模式、>{ANCHOR_HI_PCT}央行模式、其间混合。"
    )


def _premium_rule() -> str:
    return (
        f"沪伦溢价率及{PCT_LOOKBACK}日分位："
        f"分位>{BAND_HI:g}偏高、<{BAND_LO:g}偏低、其间正常。"
    )


def _gsr_rule() -> str:
    return (
        f"金银比=XAUUSD/XAGUSD；{PCT_LOOKBACK}日分位"
        f">{BAND_HI:g}偏高、<{BAND_LO:g}偏低、其间正常。"
    )


def _guide_etf_entry(row: dict[str, Any]) -> dict[str, Any]:
    value = _finite(row.get("value"))
    state = str(row.get("state") or "")
    caveat = "进场是持仓态而非单日事件；区间未形成时不可解读为观望信号。"
    if value is None:
        return _pack_guide(
            READINESS_UNAVAILABLE,
            _entry_rule(),
            f"MA{ENTRY_MA}与此前{ENTRY_BAND}日区间尚未形成，读数未就绪。",
            caveat,
        )
    shown = _fmt4(value)
    if state == "进场":
        reading = f"当期读数 {shown}，处于进场状态（上穿后保持至下穿）。"
    elif state == "观望":
        reading = f"当期读数 {shown}，处于观望状态（未上穿或已下穿）。"
    else:
        reading = f"当期读数 {shown}，状态为{state}。"
    return _pack_guide(READINESS_ACTIVE, _entry_rule(), reading, caveat)


def _guide_smart_money(row: dict[str, Any]) -> dict[str, Any]:
    value = _finite(row.get("value"))
    state = str(row.get("state") or "")
    if state == SMART_IDLE_STATE:
        last = last_done_ratio_from_note(row.get("note"))
        if last is None:
            if row.get("note") and "留存率缺失" in str(row.get("note")):
                reading = "当前无当期读数（静默期）；最近完成段留存率缺失，无法分档。"
            else:
                reading = "当前无当期读数（静默期）；尚无已完成下跌段可作参考。"
        else:
            band = _smart_state(last)
            reading = (
                f"当前无当期读数（静默期）；最近完成段 {_fmt4(last)} → 按口径属{band}档"
            )
        return _pack_guide(
            READINESS_DORMANT,
            _smart_rule(),
            reading,
            "历史段不代表当前，静默期不构成方向信号",
        )
    if value is None:
        return _pack_guide(
            READINESS_UNAVAILABLE,
            _smart_rule(),
            "活跃下跌段内留存率不可算，当期读数未就绪。",
            "只在活跃下跌段内解读当期值；勿把留存率当成涨跌幅。",
        )
    band = _smart_state(value)
    return _pack_guide(
        READINESS_ACTIVE,
        _smart_rule(),
        f"当期留存率 {_fmt4(value)}，按口径属{band}档。",
        "只在活跃下跌段内解读当期值；勿把留存率当成涨跌幅。",
    )


def _guide_crowding(row: dict[str, Any]) -> dict[str, Any]:
    value = _finite(row.get("value"))
    percentile = _finite(row.get("percentile"))
    caveat = "分位是自身历史位置，不是绝对贵贱；勿把溢价点位当拥挤结论。"
    if value is None:
        return _pack_guide(
            READINESS_UNAVAILABLE,
            _crowd_rule(),
            "可交易溢价缺失，拥挤度读数未就绪。",
            caveat,
        )
    if percentile is None:
        reading = (
            f"当期溢价{_fmt4(value)}%，{PCT_LOOKBACK}日分位未就绪，暂不按分位分档。"
        )
    else:
        state = _crowd_state(percentile)
        reading = (
            f"当期溢价{_fmt4(value)}%，{PCT_LOOKBACK}日分位{_fmt_pct(percentile)}，"
            f"按口径属{state}。"
        )
    return _pack_guide(READINESS_ACTIVE, _crowd_rule(), reading, caveat)


def _guide_anchoring(row: dict[str, Any]) -> dict[str, Any]:
    value = _finite(row.get("value"))
    percentile = _finite(row.get("percentile"))
    if percentile is None:
        percentile = value
    caveat = "锚分位描述定价主导层，不单独构成多空方向。"
    if percentile is None:
        return _pack_guide(
            READINESS_UNAVAILABLE,
            _anchor_rule(),
            f"{BETA_W120}日beta或其{REGIME_LOOKBACK}日分位尚未就绪。",
            caveat,
        )
    state = _anchor_state(percentile)
    return _pack_guide(
        READINESS_ACTIVE,
        _anchor_rule(),
        f"当期锚分位{_fmt_pct(percentile)}，按口径属{state}。",
        caveat,
    )


def _guide_band_factor(
    row: dict[str, Any],
    *,
    rule: str,
    unit: str,
    label: str,
    missing: str,
    caveat: str,
) -> dict[str, Any]:
    value = _finite(row.get("value"))
    percentile = _finite(row.get("percentile"))
    if value is None:
        return _pack_guide(READINESS_UNAVAILABLE, rule, missing, caveat)
    if percentile is None:
        reading = f"当期{label}{_fmt4(value)}{unit}，{PCT_LOOKBACK}日分位未就绪，暂不按分位分档。"
    else:
        state = _band_state(percentile)
        reading = (
            f"当期{label}{_fmt4(value)}{unit}，{PCT_LOOKBACK}日分位{_fmt_pct(percentile)}，"
            f"按口径属{state}。"
        )
    return _pack_guide(READINESS_ACTIVE, rule, reading, caveat)


def _guide_sge_premium(row: dict[str, Any]) -> dict[str, Any]:
    return _guide_band_factor(
        row,
        rule=_premium_rule(),
        unit="%",
        label="溢价率",
        missing="沪伦价差缺失，溢价率读数未就绪。",
        caveat="分位高低是相对自身历史，不是内外盘套利指令。",
    )


def _guide_gsr(row: dict[str, Any]) -> dict[str, Any]:
    return _guide_band_factor(
        row,
        rule=_gsr_rule(),
        unit="",
        label="金银比",
        missing="金银比缺失（XAUUSD/XAGUSD未齐）。",
        caveat="分位偏高偏低是相对位置，不单独构成金银切换信号。",
    )


_READ_GUIDE_BUILDERS = {
    "gold_etf_entry": _guide_etf_entry,
    "gold_smart_money": _guide_smart_money,
    "gold_crowding": _guide_crowding,
    "gold_anchoring": _guide_anchoring,
    "gold_sge_premium": _guide_sge_premium,
    "gold_gsr": _guide_gsr,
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
