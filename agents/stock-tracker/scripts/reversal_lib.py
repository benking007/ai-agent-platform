"""Shared utilities for reversal (超跌反转) strategy.

Provides:
- Fin-data HTTP client with retry
- Trade calendar helpers
- All-stock universe fetching with exclusion (ST/退/B-share/young)
- Per-trade-date market snapshots (factor + daily-basic) with on-disk cache
- 7-rule reversal screen against a given signal date

Designed for: one daily pick OR 40-day batch backtest.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable

import urllib.error
import urllib.parse
import urllib.request


FIN_DATA_BASE_URL = os.environ.get("FIN_DATA_BASE_URL", "http://localhost:8000")
CACHE_DIR = Path("/root/workspace/ai-agent-platform/agents/stock-tracker/data/reversal_cache")
CACHE_DIR.mkdir(parents=True, exist_ok=True)
logger = logging.getLogger(__name__)


def _get(url: str, retries: int = 2, timeout: int = 30) -> dict | None:
    """GET JSON with simple retry. Returns None if all retries fail."""
    last_err = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
            last_err = e
            time.sleep(0.5 + attempt * 0.5)
    print(f"  [warn] GET {url[:80]} failed after {retries+1} attempts: {last_err}", file=sys.stderr)
    return None


def api(path: str, **params) -> dict | None:
    qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    url = f"{FIN_DATA_BASE_URL}{path}?{qs}" if qs else f"{FIN_DATA_BASE_URL}{path}"
    return _get(url)


# ---------------------- trade calendar ----------------------

_CAL_CACHE: dict[tuple, list[str]] = {}


def latest_completed_quarter_end(as_of: datetime | date | None = None) -> str:
    """Most recently completed quarter-end as YYYYMMDD.

    Examples: 2026-08-19 → 20260630; 2026-06-30 → 20260630; 2026-01-15 → 20251231.
    Year is derived from ``as_of`` (default: now); never hard-coded.
    """
    dt = as_of or datetime.now()
    d = dt.date() if isinstance(dt, datetime) else dt
    y, m, day = d.year, d.month, d.day
    for qm, qd in ((12, 31), (9, 30), (6, 30), (3, 31)):
        if (m, day) >= (qm, qd):
            return f"{y}{qm:02d}{qd:02d}"
    return f"{y - 1}1231"


def default_signal_window() -> tuple[str, str]:
    """Default backtest [start, end] YYYYMMDD from data availability, else last 1y.

    Probes the trade calendar; on failure falls back to (today-365d, today).
    """
    today = datetime.now()
    end_fb = today.strftime("%Y%m%d")
    start_fb = (today - timedelta(days=365)).strftime("%Y%m%d")
    probe_start = (today - timedelta(days=800)).strftime("%Y%m%d")
    cal = trade_days(probe_start, end_fb)
    if not cal:
        return start_fb, end_fb
    end = cal[-1]
    start_target = (datetime.strptime(end, "%Y%m%d") - timedelta(days=365)).strftime("%Y%m%d")
    earlier = [d for d in cal if d >= start_target]
    start = earlier[0] if earlier else cal[0]
    return start, end


def trade_calendar_span(start: str, end: str, hold_days: int = 20) -> tuple[str, str]:
    """Calendar fetch window: ~240 calendar days before ``start``, hold buffer after ``end``.

    Screening needs 119 prior trade days; hold_days need subsequent sessions.
    """
    lookback = 240
    forward = max(60, hold_days * 3 + 14)
    d0 = datetime.strptime(start, "%Y%m%d") - timedelta(days=lookback)
    d1 = datetime.strptime(end, "%Y%m%d") + timedelta(days=forward)
    return d0.strftime("%Y%m%d"), d1.strftime("%Y%m%d")


def trade_days(start: str, end: str) -> list[str]:
    """Return list of open trade days [start, end] in YYYYMMDD ascending order."""
    key = (start, end)
    if key in _CAL_CACHE:
        return _CAL_CACHE[key]
    r = api("/api/v1/findata/stock/trade-cal", start_date=start, end_date=end, limit=2000)
    if not r or "items" not in r:
        return []
    days = sorted([it["cal_date"] for it in r["items"] if it.get("is_open") == 1])
    _CAL_CACHE[key] = days
    return days


# ---------------------- stock universe ----------------------

_BASIC_CACHE: list[dict] | None = None


def stock_basic_all() -> list[dict]:
    """Full A-share list. Already excludes B-shares by Tushare convention (B-shares need explicit fetch)."""
    global _BASIC_CACHE
    if _BASIC_CACHE is not None:
        return _BASIC_CACHE
    items: list[dict] = []
    offset = 0
    while True:
        # Try to get all in one pull with limit (most endpoints accept large limit)
        r = api("/api/v1/findata/stock/basic", limit=6000, offset=offset)
        if not r or "items" not in r:
            break
        batch = r["items"]
        items.extend(batch)
        if len(batch) < 6000:
            break
        offset += len(batch)
    _BASIC_CACHE = items
    return items


def is_excluded(b: dict, signal_date: str) -> bool:
    """Exclusion rules: ST/*ST/退, B-share (代码 9xxxxx 或 .BJ), 上市不足 60 交易日."""
    name = b.get("name") or ""
    if "ST" in name or "退" in name or "*" in name:
        return True
    ts_code = b.get("ts_code") or ""
    symbol = b.get("symbol") or ""
    # B-share / Beijing
    if ts_code.endswith(".BJ"):
        return True
    if symbol.startswith("9"):
        return True
    # Listed for < 60 trade days? Approximate by 90 calendar days.
    ld = b.get("list_date") or ""
    if ld:
        try:
            d_sig = datetime.strptime(signal_date, "%Y%m%d")
            d_lst = datetime.strptime(ld, "%Y%m%d")
            if (d_sig - d_lst).days < 90:
                return True
        except ValueError:
            pass
    return False


# ---------------------- daily market snapshots ----------------------

def _cache_path(kind: str, trade_date: str) -> Path:
    return CACHE_DIR / f"{kind}_{trade_date}.json"


def _write_nonempty_cache(cache: Path, items: list[dict], label: str) -> bool:
    if not items:
        logger.warning("%s returned 0 rows; skip cache write: %s", label, cache)
        return False
    cache.write_text(json.dumps(items, ensure_ascii=False))
    return True


def fetch_factor_day(trade_date: str, force: bool = False) -> list[dict]:
    """All stocks' OHLCV + MACD + technicals for a given trade_date.

    Cached on disk under data/reversal_cache/factor_<date>.json.
    Returns [] if data not available.
    """
    cache = _cache_path("factor", trade_date)
    if cache.exists() and not force:
        try:
            return json.loads(cache.read_text())
        except json.JSONDecodeError:
            pass
    r = api("/api/v1/findata/stock/quote/factor", trade_date=trade_date, limit=6000)
    if not r or "items" not in r:
        return []
    items = r["items"]
    _write_nonempty_cache(cache, items, f"factor {trade_date}")
    return items


def fetch_daily_basic_day(trade_date: str, force: bool = False) -> list[dict]:
    """daily-basic for all stocks on trade_date (mv, volume_ratio, etc.)."""
    cache = _cache_path("dbasic", trade_date)
    if cache.exists() and not force:
        try:
            return json.loads(cache.read_text())
        except json.JSONDecodeError:
            pass
    r = api("/api/v1/findata/stock/daily-basic", trade_date=trade_date, limit=6000)
    if not r or "items" not in r:
        return []
    items = r["items"]
    _write_nonempty_cache(cache, items, f"daily-basic {trade_date}")
    return items


def fetch_fina_indicator(ts_code: str) -> list[dict]:
    """Per-stock financial indicators history (cached)."""
    cache = _cache_path(f"fina_{ts_code.replace('.','_')}", "all")
    if cache.exists():
        try:
            return json.loads(cache.read_text())
        except json.JSONDecodeError:
            pass
    r = api("/api/v1/findata/fina/indicator", ts_code=ts_code, limit=20)
    if not r or "items" not in r:
        return []
    items = r["items"]
    _write_nonempty_cache(cache, items, f"fina-indicator {ts_code}")
    return items


def fetch_income_history(ts_code: str) -> list[dict]:
    """Per-stock income statement history (cached). Cumulative values.

    Returns list of {ts_code, end_date, ann_date, n_income_attr_p, revenue, report_type}
    deduped (keep first occurrence of each end_date by report_type='1').
    """
    cache = _cache_path(f"inc_{ts_code.replace('.','_')}", "all")
    if cache.exists():
        try:
            return json.loads(cache.read_text())
        except json.JSONDecodeError:
            pass
    r = api(
        "/api/v1/findata/fina/income",
        ts_code=ts_code,
        start_date="20220101",
        end_date=latest_completed_quarter_end(),
        fields="ts_code,end_date,ann_date,n_income_attr_p,revenue,report_type",
        limit=80,
    )
    if not r or "items" not in r:
        return []
    # Dedupe: prefer report_type='1' (consolidated), keep first occurrence
    seen: dict[str, dict] = {}
    for it in r["items"]:
        ed = it.get("end_date")
        if not ed:
            continue
        rt = str(it.get("report_type") or "")
        if ed not in seen:
            seen[ed] = it
        else:
            # If existing is not type 1 but new one is, replace
            existing_rt = str(seen[ed].get("report_type") or "")
            if rt == "1" and existing_rt != "1":
                seen[ed] = it
    items = sorted(seen.values(), key=lambda x: x["end_date"], reverse=True)
    _write_nonempty_cache(cache, items, f"income {ts_code}")
    return items


def _quarter_index(end_date: str) -> int:
    """Return 1-4 for Q1-Q4 based on end_date YYYYMMDD."""
    md = end_date[4:8]
    if md == "0331":
        return 1
    if md == "0630":
        return 2
    if md == "0930":
        return 3
    if md == "1231":
        return 4
    return 0


def _prev_q_end(end_date: str) -> str:
    """Return previous quarter end of same year, or '' if Q1."""
    y, q = end_date[:4], _quarter_index(end_date)
    if q == 1:
        return ""
    if q == 2:
        return f"{y}0331"
    if q == 3:
        return f"{y}0630"
    if q == 4:
        return f"{y}0930"
    return ""


def _prior_year_same_q(end_date: str) -> str:
    y = int(end_date[:4])
    return f"{y-1}{end_date[4:8]}"


def compute_quarterly_yoy(ts_code: str, signal_date: str) -> dict | None:
    """Compute single-quarter YoY for net-profit-attr-parent and revenue.

    Strategy (HTML 报告口径):
      1. Fetch full income history (cumulative values per Tushare)
      2. Pick the most recent report with ann_date < signal_date (PIT, no leak)
      3. Compute single-quarter values by: cum_Q - cum_(Q-1)  (Q1 special: single = cum_Q1)
      4. Find prior-year same-quarter cum + (Q-1) cum to compute prior single
      5. yoy = (this_q_single - prior_q_single) / abs(prior_q_single)

    Returns {
      'end_date': str, 'ann_date': str,
      'q_profit_yoy': float, 'q_revenue_yoy': float,
      'source': 'computed',
      'confidence': 'high' | 'medium' | 'low',
      'this_q_profit': float, 'prior_q_profit': float,
      'this_q_revenue': float, 'prior_q_revenue': float,
    } or None if unable to compute.

    confidence:
      'high' = all 4 cum reports present + prior_year same-q non-zero
      'medium' = had to use abs() because prior_q_single near zero (small denominator)
      'low' = prior_q_single missing/zero — treated as 0, yoy computed as +inf-ish capped
    """
    inc = fetch_income_history(ts_code)
    if not inc:
        return None

    # PIT: only reports already disclosed by the signal date, period-end on/before as_of.
    # Using the full history here would pick up post-signal revisions (look-ahead).
    as_of = signal_date
    eligible = [
        r for r in inc
        if r.get("ann_date") and r["ann_date"] < as_of
        and r.get("end_date") and r["end_date"] <= as_of
    ]
    if not eligible:
        return None
    eligible.sort(key=lambda r: r["ann_date"], reverse=True)
    latest = eligible[0]
    end_date = latest["end_date"]
    ann_date = latest["ann_date"]
    assert ann_date < signal_date, f"future leak: ann_date={ann_date} >= signal={signal_date}"

    q = _quarter_index(end_date)
    if q == 0:
        return None  # unusual end_date

    # Newest disclosed revision per end_date (eligible is newest-ann first).
    by_end: dict[str, dict] = {}
    for r in eligible:
        ed = r["end_date"]
        if ed not in by_end:
            by_end[ed] = r

    def _val(ed: str, key: str) -> float | None:
        r = by_end.get(ed)
        if r is None:
            return None
        v = r.get(key)
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    # This-year single-Q
    cum_this = _val(end_date, "n_income_attr_p")
    cum_rev_this = _val(end_date, "revenue")
    if cum_this is None or cum_rev_this is None:
        return None
    if q == 1:
        this_q_profit = cum_this
        this_q_revenue = cum_rev_this
    else:
        prev_end = _prev_q_end(end_date)
        cum_prev = _val(prev_end, "n_income_attr_p")
        cum_rev_prev = _val(prev_end, "revenue")
        if cum_prev is None or cum_rev_prev is None:
            return None
        this_q_profit = cum_this - cum_prev
        this_q_revenue = cum_rev_this - cum_rev_prev

    # Prior-year same-quarter single-Q
    prior_end = _prior_year_same_q(end_date)
    cum_prior = _val(prior_end, "n_income_attr_p")
    cum_rev_prior = _val(prior_end, "revenue")
    confidence = "high"
    if cum_prior is None or cum_rev_prior is None:
        # Try ann-date PIT eligibility for prior records (they should be old enough)
        return {
            "end_date": end_date,
            "ann_date": ann_date,
            "q_profit_yoy": None,
            "q_revenue_yoy": None,
            "source": "computed",
            "confidence": "low",
            "reason": "prior_year_missing",
            "this_q_profit": this_q_profit,
            "prior_q_profit": None,
            "this_q_revenue": this_q_revenue,
            "prior_q_revenue": None,
        }

    if q == 1:
        prior_q_profit = cum_prior
        prior_q_revenue = cum_rev_prior
    else:
        prior_prev_end = _prev_q_end(prior_end)
        cum_prior_prev = _val(prior_prev_end, "n_income_attr_p")
        cum_rev_prior_prev = _val(prior_prev_end, "revenue")
        if cum_prior_prev is None or cum_rev_prior_prev is None:
            return {
                "end_date": end_date,
                "ann_date": ann_date,
                "q_profit_yoy": None,
                "q_revenue_yoy": None,
                "source": "computed",
                "confidence": "low",
                "reason": "prior_year_intra_quarter_missing",
                "this_q_profit": this_q_profit,
                "prior_q_profit": None,
                "this_q_revenue": this_q_revenue,
                "prior_q_revenue": None,
            }
        prior_q_profit = cum_prior - cum_prior_prev
        prior_q_revenue = cum_rev_prior - cum_rev_prior_prev

    def _yoy(this_v: float, prior_v: float) -> float | None:
        if prior_v == 0:
            return None
        return (this_v - prior_v) / abs(prior_v)

    q_profit_yoy = _yoy(this_q_profit, prior_q_profit)
    q_revenue_yoy = _yoy(this_q_revenue, prior_q_revenue)

    # Confidence downgrade if denominator near zero
    if prior_q_profit != 0 and abs(prior_q_profit) < 1e6:  # <100万 利润
        confidence = "medium"
    if q_profit_yoy is None:
        confidence = "low"

    return {
        "end_date": end_date,
        "ann_date": ann_date,
        "q_profit_yoy": q_profit_yoy,
        "q_revenue_yoy": q_revenue_yoy,
        "source": "computed",
        "confidence": confidence,
        "this_q_profit": this_q_profit,
        "prior_q_profit": prior_q_profit,
        "this_q_revenue": this_q_revenue,
        "prior_q_revenue": prior_q_revenue,
    }


# ---------------------- screening logic ----------------------

@dataclass
class FactorRow:
    ts_code: str
    trade_date: str
    open: float
    high: float
    low: float
    close: float
    pre_close: float
    vol: float
    macd_dif: float | None
    macd_dea: float | None


def _to_row(it: dict) -> FactorRow | None:
    try:
        return FactorRow(
            ts_code=it["ts_code"],
            trade_date=it["trade_date"],
            open=float(it["open"]),
            high=float(it["high"]),
            low=float(it["low"]),
            close=float(it["close"]),
            pre_close=float(it["pre_close"]),
            vol=float(it["vol"]),
            macd_dif=None if it.get("macd_dif") is None else float(it["macd_dif"]),
            macd_dea=None if it.get("macd_dea") is None else float(it["macd_dea"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def build_series_by_stock(trade_dates: list[str]) -> dict[str, list[FactorRow]]:
    """Build per-stock chronological FactorRow series from daily factor snapshots.

    trade_dates: list of YYYYMMDD ascending. Loads from cache (or fetches).
    """
    series: dict[str, list[FactorRow]] = defaultdict(list)
    for td in trade_dates:
        items = fetch_factor_day(td)
        for it in items:
            row = _to_row(it)
            if row is not None:
                series[row.ts_code].append(row)
    # ensure ascending sort
    for k in series:
        series[k].sort(key=lambda r: r.trade_date)
    return series


def screen_signal_day(
    signal_date: str,
    series_by_stock: dict[str, list[FactorRow]],
    daily_basic: dict[str, dict],
    basic_index: dict[str, dict],
    max_mcap_wan: float,
) -> list[dict]:
    """Apply 7 reversal rules for one signal day.

    series_by_stock: must include rows for at least the 120 trade days ending at signal_date,
        and the 3-day window ending at signal_date.
    daily_basic: ts_code -> daily-basic row on signal_date
    basic_index: ts_code -> stock_basic row
    max_mcap_wan: total_mv ceiling in 万元
    """
    hits: list[dict] = []
    for ts_code, rows in series_by_stock.items():
        b = basic_index.get(ts_code)
        if b is None or is_excluded(b, signal_date):
            continue

        # Find signal day row
        sig_row = None
        sig_idx = -1
        for i, r in enumerate(rows):
            if r.trade_date == signal_date:
                sig_row = r
                sig_idx = i
                break
        if sig_row is None or sig_idx < 2:
            continue  # need at least 3 days

        # Rule 7 first (mv) — cheap reject
        db = daily_basic.get(ts_code)
        if db is None:
            continue
        total_mv = db.get("total_mv")
        if total_mv is None or total_mv >= max_mcap_wan:
            continue

        # Rule 4: 缩量 — volume_ratio < 1.0
        vr = db.get("volume_ratio")
        if vr is None or vr >= 1.0:
            continue

        # Rule 2: 3 连阳 (close > open) on signal day, D-1, D-2
        r2, r1, r0 = rows[sig_idx - 2], rows[sig_idx - 1], rows[sig_idx]
        if not (r0.close > r0.open and r1.close > r1.open and r2.close > r2.open):
            continue

        # Rule 5: 3 连阳累计涨幅 < 12%  (close at D vs close at D-3)
        if sig_idx < 3:
            continue
        base_close = rows[sig_idx - 3].close
        if base_close <= 0:
            continue
        ret_3d = (r0.close - base_close) / base_close
        if ret_3d >= 0.12:
            continue

        # Rule 3: MACD daily 金叉 — prev DIF <= DEA, today DIF > DEA
        if r0.macd_dif is None or r0.macd_dea is None or r1.macd_dif is None or r1.macd_dea is None:
            continue
        if not (r1.macd_dif <= r1.macd_dea and r0.macd_dif > r0.macd_dea):
            continue

        # Rule 1: 半年新低 — within last 7 trade days, low < min(low) over past 120 days (excluding those 7)
        # Interpretation: 信号日 D 之前 7 个交易日（含 D 当天向前数 7）内创过 120 日新低
        # The 120-day window is the trade days from D-119 to D inclusive.
        # 最近 7 天内的最低 low 必须 < 120 日窗口内的最低 low（之前的部分）。
        if sig_idx < 119:
            continue
        window_120 = rows[sig_idx - 119: sig_idx + 1]  # 120 days ending at D
        last7 = rows[sig_idx - 6: sig_idx + 1]  # 7 days ending at D
        prior113 = rows[sig_idx - 119: sig_idx - 6]  # the 113 days before last7
        if not prior113:
            continue
        min_low_last7 = min(r.low for r in last7)
        min_low_prior = min(r.low for r in prior113)
        # 创过 120 日新低 = last7 中有一天 low <= prior113 的最低
        if min_low_last7 > min_low_prior:
            continue

        # Rule 6: 业绩 point-in-time double increase
        fina = fetch_fina_indicator(ts_code)
        if not fina:
            continue
        # ann_date < signal_date strictly (avoid future leak)
        eligible = [f for f in fina if f.get("ann_date") and f["ann_date"] < signal_date]
        if not eligible:
            continue
        # pick most recent by ann_date
        eligible.sort(key=lambda f: f["ann_date"], reverse=True)
        latest = eligible[0]
        ann_date = latest["ann_date"]
        # Assert no future leak
        assert ann_date < signal_date, f"future leak: ann_date={ann_date} >= signal={signal_date}"
        # spec 用 q_profit_yoy；fin-data 的 /fina/indicator 没有该字段，退化到 netprofit_yoy（累计同比）
        q_profit_yoy = latest.get("netprofit_yoy")
        or_yoy = latest.get("or_yoy")
        if q_profit_yoy is None or or_yoy is None:
            continue
        try:
            if float(q_profit_yoy) <= 0 or float(or_yoy) <= 0:
                continue
        except (TypeError, ValueError):
            continue

        hits.append({
            "ts_code": ts_code,
            "name": b.get("name"),
            "industry": b.get("industry"),
            "close": r0.close,
            "volume_ratio": vr,
            "3day_return": round(ret_3d, 4),
            "total_mv": total_mv,
            "consec_ann_date": ann_date,
            "q_profit_yoy": float(q_profit_yoy),
            "or_yoy": float(or_yoy),
        })
    # sort by total_mv ascending (prefer smaller caps)
    hits.sort(key=lambda x: x["total_mv"])
    return hits


def need_history_dates(signal_date: str, tcal: list[str]) -> list[str]:
    """Return the 120 trade days ending at signal_date (inclusive)."""
    if signal_date not in tcal:
        return []
    idx = tcal.index(signal_date)
    start = max(0, idx - 119)
    return tcal[start: idx + 1]


def load_blacklist(path: str | None = None) -> set[str]:
    """Load active blacklist ts_codes from data/blacklist.yaml.

    Returns empty set if file missing / yaml load fails. Entries with
    status != 'active' or expired `until` are excluded.
    """
    import os
    if path is None:
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(here, "..", "data", "blacklist.yaml")
    if not os.path.exists(path):
        return set()
    try:
        import yaml  # type: ignore
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except Exception:
        return set()
    today = _now_yyyymmdd()
    active: set[str] = set()
    for e in data.get("entries", []) or []:
        if e.get("status") and e["status"] != "active":
            continue
        until = e.get("until")
        if until and str(until).replace("-", "") < today:
            continue
        if e.get("ts_code"):
            active.add(e["ts_code"])
    return active


def _now_yyyymmdd() -> str:
    import datetime
    return datetime.datetime.now().strftime("%Y%m%d")


def screen_signal_day_v2(
    signal_date: str,
    series_by_stock: dict[str, list[FactorRow]],
    daily_basic: dict[str, dict],
    basic_index: dict[str, dict],
    max_mcap_wan: float,
    blacklist: set[str] | None = None,
    max_yoy_divergence: float = 50.0,
    max_vol_ratio: float = 1.2,
) -> list[dict]:
    """v2: Same 7 rules as v1, but rule 6 (业绩) uses computed single-quarter yoy.

    - Rule 6 升级：q_profit_yoy 与 q_revenue_yoy 均 > 0（单季同比双增）
    - 低置信记录 (confidence='low') 被丢弃
    - 中等置信 (confidence='medium', 因分母小) 仍保留但标注
    - 2026-06-18 新增 Rule 8（硬过滤）：利润营收背离 > max_yoy_divergence × 直接剔除
    - 2026-06-18 新增黑名单过滤：blacklist 内 ts_code 一律剔除
    - 2026-08-04 方案 A：max_vol_ratio 参数化（默认 1.2，原硬编码 < 1.0）
    """
    if blacklist is None:
        blacklist = load_blacklist()
    hits: list[dict] = []
    for ts_code, rows in series_by_stock.items():
        if ts_code in blacklist:
            continue
        b = basic_index.get(ts_code)
        if b is None or is_excluded(b, signal_date):
            continue

        sig_row = None
        sig_idx = -1
        for i, r in enumerate(rows):
            if r.trade_date == signal_date:
                sig_row = r
                sig_idx = i
                break
        if sig_row is None or sig_idx < 2:
            continue

        # Rule 7: mcap ceiling
        db = daily_basic.get(ts_code)
        if db is None:
            continue
        total_mv = db.get("total_mv")
        if total_mv is None or total_mv >= max_mcap_wan:
            continue

        # Rule 4: volume_ratio < max_vol_ratio（方案 A: 1.2，原 v2: 1.0）
        vr = db.get("volume_ratio")
        if vr is None or vr >= max_vol_ratio:
            continue

        # Rule 2: 3 连阳
        r2, r1, r0 = rows[sig_idx - 2], rows[sig_idx - 1], rows[sig_idx]
        if not (r0.close > r0.open and r1.close > r1.open and r2.close > r2.open):
            continue

        # Rule 5: 3 day cum return < 12%
        if sig_idx < 3:
            continue
        base_close = rows[sig_idx - 3].close
        if base_close <= 0:
            continue
        ret_3d = (r0.close - base_close) / base_close
        if ret_3d >= 0.12:
            continue

        # Rule 3: MACD 金叉
        if r0.macd_dif is None or r0.macd_dea is None or r1.macd_dif is None or r1.macd_dea is None:
            continue
        if not (r1.macd_dif <= r1.macd_dea and r0.macd_dif > r0.macd_dea):
            continue

        # Rule 1: 7天内创 120 天新低
        if sig_idx < 119:
            continue
        last7 = rows[sig_idx - 6: sig_idx + 1]
        prior113 = rows[sig_idx - 119: sig_idx - 6]
        if not prior113:
            continue
        min_low_last7 = min(r.low for r in last7)
        min_low_prior = min(r.low for r in prior113)
        if min_low_last7 > min_low_prior:
            continue

        # Rule 6 (v2): 单季 yoy 双增
        yoy = compute_quarterly_yoy(ts_code, signal_date)
        if yoy is None:
            continue
        if yoy.get("confidence") == "low":
            continue
        qp = yoy.get("q_profit_yoy")
        qr = yoy.get("q_revenue_yoy")
        if qp is None or qr is None:
            continue
        if qp <= 0 or qr <= 0:
            continue

        # Rule 8（2026-06-18 新增）: 利润营收背离硬过滤
        # 若 |q_profit_yoy| / max(|q_revenue_yoy|, 0.05) > max_yoy_divergence，剔除。
        # 防止非经常性损益（卖资产 / 政府补贴 / 公允价值变动）伪装"业绩双增"。
        # 6/17 大恒科技 600288 利润 +720.9% vs 营收 +2.3% (ratio 318) 是触发原型。
        divergence = abs(qp) / max(abs(qr), 0.05)
        if divergence > max_yoy_divergence:
            continue

        hits.append({
            "ts_code": ts_code,
            "name": b.get("name"),
            "industry": b.get("industry"),
            "close": r0.close,
            "volume_ratio": vr,
            "3day_return": round(ret_3d, 4),
            "total_mv": total_mv,
            "fina_ann_date": yoy["ann_date"],
            "fina_end_date": yoy["end_date"],
            "q_profit_yoy": round(qp, 4),
            "q_revenue_yoy": round(qr, 4),
            "fina_confidence": yoy["confidence"],
        })
    hits.sort(key=lambda x: x["total_mv"])
    return hits
