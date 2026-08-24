"""伦敦金波动率指数（GVZ）— CBOE VIX 方差复制法 + 已实现波动率代理。

期权链输入预留（chain_json / option_chain）；默认读
gold_pm_daily_snapshot.xau_usd（FXCM 回填）走 Realized Vol。
纯函数用 math / bisect，不依赖 numpy。
"""

from __future__ import annotations

import json
import logging
import math
from bisect import bisect_right
from datetime import date, datetime, timedelta, timezone
from typing import Any

log = logging.getLogger("fin-data.gold-vol-index")

BJ_TZ = timezone(timedelta(hours=8))

MIN_CALENDAR_DAYS = 7
DAYS_PER_YEAR = 365.0
T30 = 30.0 / DAYS_PER_YEAR
ANNUAL_TRADING = 252
EWMA_LAMBDA = 0.94
LEASE_RATE_DEFAULT = 0.005
MIN_MID = 0.01
MIN_STRIKES = 3
NORM_INV_25 = 0.6744897501960817  # Φ^{-1}(0.75) = -Φ^{-1}(0.25)
SPOT_SQL_LIMIT = 65

SOURCE_SPOT = "gold_pm_daily_snapshot(FXCM)"
SOURCE_CHAIN_NONE = "none(CBOE/Yahoo crumb/Tushare opt 无权限)"
SOURCE_CHAIN_REQ = "request_chain"

ANNUAL_NOTE = (
    "已实现波动率代理：对数收益二阶矩年化 100·√(252·E[r²])，单位百分数。"
    "期权链不可得时 method=realized_proxy、gvz 为空。"
)


def _f(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(n) or math.isinf(n):
        return None
    return n


def _round2(v: Any) -> float | None:
    n = _f(v)
    if n is None:
        return None
    return round(n, 2)


def _as_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    if not s:
        return None
    try:
        if len(s) >= 10 and s[4] == "-" and s[7] == "-":
            return date.fromisoformat(s[:10])
        if len(s) >= 10 and s[4] == "/" and s[7] == "/":
            return date(int(s[0:4]), int(s[5:7]), int(s[8:10]))
        digits = "".join(ch for ch in s if ch.isdigit())
        if len(digits) >= 8:
            return date(int(digits[0:4]), int(digits[4:6]), int(digits[6:8]))
    except ValueError:
        return None
    return None


def _today() -> date:
    return datetime.now(BJ_TZ).date()


def _norm_cdf(x: float) -> float:
    """标准正态 CDF，math.erf。"""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def variance_from_sum(sum_q: float, T: float, r: float, F: float, K0: float) -> float:
    """§5.4 σ² = (2 e^{rT} / T) · Σ(ΔK/K²)Q(K) − (1/T)(F/K0 − 1)²。"""
    if T <= 0 or K0 <= 0:
        raise ValueError("T and K0 must be positive")
    return (2.0 * math.exp(r * T) / T) * sum_q - (1.0 / T) * (F / K0 - 1.0) ** 2


def interpolate_var30(
    var1: float,
    T1: float,
    var2: float | None = None,
    T2: float | None = None,
    t30: float = T30,
) -> float:
    """近月/次月方差线性插值到 30/365 年。次月缺失时退回 var1。"""
    if var2 is None or T2 is None or T2 <= T1:
        return var1
    return ((T2 - t30) * var1 + (t30 - T1) * var2) / (T2 - T1)


def _row_get(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] is not None and row[key] != "":
            return row[key]
    lower = {str(k).lower(): v for k, v in row.items()}
    for key in keys:
        if key.lower() in lower and lower[key.lower()] not in (None, ""):
            return lower[key.lower()]
    return None


def _mid_of(bid: float | None, ask: float | None, mid: float | None) -> float | None:
    if bid is not None and ask is not None and bid > 0 and ask > 0:
        return (bid + ask) / 2.0
    if mid is not None and mid > MIN_MID:
        return mid
    return None


def _clean_side(bid: Any, ask: Any, mid: Any) -> tuple[float | None, float | None, float | None]:
    b, a, m = _f(bid), _f(ask), _f(mid)
    mid_v = _mid_of(b, a, m)
    if mid_v is None or mid_v <= MIN_MID:
        return None, None, None
    if b is not None and a is not None:
        if b <= 0 or a <= 0:
            return None, None, None
    else:
        # 仅有 mid 的合成链：用 mid 充 bid/ask，满足 bid/ask>0
        b = mid_v
        a = mid_v
    return b, a, mid_v


def _normalize_rows(chain: Any) -> list[dict[str, Any]]:
    if chain is None:
        return []
    if hasattr(chain, "to_dict"):
        try:
            chain = chain.to_dict("records")
        except Exception:  # noqa: BLE001
            chain = None
    if isinstance(chain, dict):
        for key in ("chain", "items", "rows", "strikes", "data"):
            inner = chain.get(key)
            if isinstance(inner, list):
                chain = inner
                break
        else:
            chain = [chain]
    if not isinstance(chain, list):
        return []
    wide: dict[float, dict[str, Any]] = {}
    for raw in chain:
        if not isinstance(raw, dict):
            continue
        strike = _f(_row_get(raw, "strike", "K", "k", "strike_price"))
        if strike is None or strike <= 0:
            continue
        cp = str(_row_get(raw, "option_type", "cp", "type", "call_put") or "").upper()
        slot = wide.setdefault(strike, {"strike": strike})
        if cp in {"C", "CALL"}:
            slot["call_bid"] = _row_get(raw, "bid", "call_bid")
            slot["call_ask"] = _row_get(raw, "ask", "call_ask")
            slot["call_mid"] = _row_get(raw, "mid", "call_mid", "C")
        elif cp in {"P", "PUT"}:
            slot["put_bid"] = _row_get(raw, "bid", "put_bid")
            slot["put_ask"] = _row_get(raw, "ask", "put_ask")
            slot["put_mid"] = _row_get(raw, "mid", "put_mid", "P")
        else:
            slot["call_bid"] = _row_get(raw, "call_bid", "bid_c", "c_bid")
            slot["call_ask"] = _row_get(raw, "call_ask", "ask_c", "c_ask")
            slot["call_mid"] = _row_get(raw, "call_mid", "C", "c_mid", "call")
            slot["put_bid"] = _row_get(raw, "put_bid", "bid_p", "p_bid")
            slot["put_ask"] = _row_get(raw, "put_ask", "ask_p", "p_ask")
            slot["put_mid"] = _row_get(raw, "put_mid", "P", "p_mid", "put")
    out: list[dict[str, Any]] = []
    for strike in sorted(wide):
        row = wide[strike]
        cb, ca, cm = _clean_side(row.get("call_bid"), row.get("call_ask"), row.get("call_mid"))
        pb, pa, pm = _clean_side(row.get("put_bid"), row.get("put_ask"), row.get("put_mid"))
        if cm is None and pm is None:
            continue
        out.append(
            {
                "strike": strike,
                "call_bid": cb,
                "call_ask": ca,
                "call_mid": cm,
                "put_bid": pb,
                "put_ask": pa,
                "put_mid": pm,
            }
        )
    return out


def _delta_k(strikes: list[float], i: int) -> float:
    """CBOE ΔK：两端取相邻间距，中间取左右半距。"""
    n = len(strikes)
    if n < 2:
        return 0.0
    if i == 0:
        return strikes[1] - strikes[0]
    if i == n - 1:
        return strikes[-1] - strikes[-2]
    return 0.5 * (strikes[i + 1] - strikes[i - 1])


def calculate_variance(chain_df: Any, T: float, r: float) -> dict[str, Any]:
    """§5.4 单期方差：清洗 → F → K0 → ΔK → Σ(ΔK/K²)Q(K) → σ²。

    返回 dict（variance/F/K0/sum/n），失败时 variance 为 None 并带 error，不抛异常。
    """
    t = _f(T)
    rate = _f(r)
    if t is None or t <= 0 or rate is None:
        return {
            "variance": None,
            "F": None,
            "K0": None,
            "sum": None,
            "n": 0,
            "error": "bad_T_or_r",
        }
    rows = _normalize_rows(chain_df)
    both = [row for row in rows if row.get("call_mid") is not None and row.get("put_mid") is not None]
    if len(both) < MIN_STRIKES:
        return {
            "variance": None,
            "F": None,
            "K0": None,
            "sum": None,
            "n": len(both),
            "error": "klen_lt_3",
        }
    # F = K_min|C-P| + e^{rT}(C-P)
    best = min(both, key=lambda row: abs(row["call_mid"] - row["put_mid"]))
    k_min = best["strike"]
    cp_diff = best["call_mid"] - best["put_mid"]
    F = k_min + math.exp(rate * t) * cp_diff
    strikes = [row["strike"] for row in both]
    k0_idx = bisect_right(strikes, F) - 1
    if k0_idx < 0:
        return {
            "variance": None,
            "F": F,
            "K0": None,
            "sum": None,
            "n": len(both),
            "error": "K0_below_strikes",
        }
    K0 = strikes[k0_idx]
    sum_q = 0.0
    used = 0
    for i, row in enumerate(both):
        k = row["strike"]
        if k < K0:
            q = row["put_mid"]
        elif k > K0:
            q = row["call_mid"]
        else:
            q = 0.5 * (row["call_mid"] + row["put_mid"])
        if q is None or q <= 0:
            continue
        dk = _delta_k(strikes, i)
        if dk <= 0:
            continue
        sum_q += (dk / (k * k)) * q
        used += 1
    if used < MIN_STRIKES:
        return {
            "variance": None,
            "F": F,
            "K0": K0,
            "sum": sum_q,
            "n": used,
            "error": "klen_lt_3",
        }
    var = variance_from_sum(sum_q, t, rate, F, K0)
    return {
        "variance": var,
        "F": F,
        "K0": K0,
        "sum": sum_q,
        "n": used,
        "error": None,
    }


def _expiry_groups(option_chain: Any) -> list[dict[str, Any]]:
    if option_chain is None:
        return []
    if isinstance(option_chain, dict):
        if isinstance(option_chain.get("expirations"), list):
            raw_groups = option_chain["expirations"]
        elif isinstance(option_chain.get("near"), dict) or isinstance(option_chain.get("next"), dict):
            raw_groups = [
                g for g in (option_chain.get("near"), option_chain.get("next")) if isinstance(g, dict)
            ]
        else:
            raw_groups = [option_chain]
    elif isinstance(option_chain, list):
        if option_chain and isinstance(option_chain[0], dict) and (
            "chain" in option_chain[0] or "expiry" in option_chain[0] or "T" in option_chain[0]
        ):
            raw_groups = option_chain
        else:
            by_exp: dict[str, list[dict[str, Any]]] = {}
            for row in option_chain:
                if not isinstance(row, dict):
                    continue
                exp = str(_row_get(row, "expiry", "expiration", "expire_date") or "")
                by_exp.setdefault(exp or "_", []).append(row)
            raw_groups = [{"expiry": k, "chain": v} for k, v in by_exp.items()]
    else:
        return []
    groups: list[dict[str, Any]] = []
    for g in raw_groups:
        if not isinstance(g, dict):
            continue
        chain = g.get("chain") or g.get("items") or g.get("rows") or g
        if isinstance(chain, dict) and chain is g:
            continue
        groups.append(
            {
                "expiry": g.get("expiry") or g.get("expiration") or g.get("date"),
                "T": _f(g.get("T") or g.get("t")),
                "r": _f(g.get("r") or g.get("rate")),
                "chain": chain,
            }
        )
    return groups


def _lookup_rate(risk_free_rates: Any, expiry: Any, T: float | None, index: int) -> float | None:
    if risk_free_rates is None:
        return None
    if isinstance(risk_free_rates, (int, float)):
        return float(risk_free_rates)
    if isinstance(risk_free_rates, dict):
        if index == 0:
            n = _f(risk_free_rates.get("near") or risk_free_rates.get("r1"))
            if n is not None:
                return n
        if index == 1:
            n = _f(risk_free_rates.get("next") or risk_free_rates.get("r2"))
            if n is not None:
                return n
        exp_s = str(expiry) if expiry is not None else ""
        if exp_s and exp_s in risk_free_rates:
            return _f(risk_free_rates[exp_s])
        iso = _as_date(expiry)
        if iso:
            key = iso.isoformat()
            if key in risk_free_rates:
                return _f(risk_free_rates[key])
            compact = iso.strftime("%Y%m%d")
            if compact in risk_free_rates:
                return _f(risk_free_rates[compact])
        if T is not None:
            for key, val in risk_free_rates.items():
                if _f(key) is not None and abs(float(key) - T) < 1e-6:
                    return _f(val)
    if isinstance(risk_free_rates, list) and risk_free_rates and index < len(risk_free_rates):
        item = risk_free_rates[index]
        if isinstance(item, dict):
            return _f(item.get("r") or item.get("rate"))
        return _f(item)
    return None


def calculate_gvz(
    current_date: Any,
    option_chain: Any,
    risk_free_rates: Any = None,
) -> dict[str, Any]:
    """§5.1–5.6：近月（T>7 天最短）+ 次月 → 线性插值 var30 → GVZ=100·√var30。"""
    asof = _as_date(current_date) or _today()
    groups = _expiry_groups(option_chain)
    dated: list[dict[str, Any]] = []
    for g in groups:
        t = g.get("T")
        if t is None:
            exp = _as_date(g.get("expiry"))
            if exp is None:
                continue
            days = (exp - asof).days
            t = days / DAYS_PER_YEAR
            g = {**g, "T": t, "expiry": exp.isoformat(), "days": days}
        else:
            g = {**g, "days": t * DAYS_PER_YEAR}
        if t * DAYS_PER_YEAR <= MIN_CALENDAR_DAYS:
            continue
        dated.append(g)
    dated.sort(key=lambda x: float(x["T"]))
    if not dated:
        return {
            "gvz": None,
            "T1": None,
            "T2": None,
            "var1": None,
            "var2": None,
            "F1": None,
            "F2": None,
            "K0": None,
            "var30": None,
            "errors": ["no_expiry_T_gt_7d"],
        }
    near = dated[0]
    nxt = dated[1] if len(dated) > 1 else None
    r1 = near.get("r") or _lookup_rate(risk_free_rates, near.get("expiry"), near.get("T"), 0)
    r2 = None
    if nxt is not None:
        r2 = nxt.get("r") or _lookup_rate(risk_free_rates, nxt.get("expiry"), nxt.get("T"), 1)
    if r1 is None:
        r1 = 0.05
    v1 = calculate_variance(near.get("chain"), float(near["T"]), float(r1))
    v2: dict[str, Any] | None = None
    if nxt is not None and r2 is not None:
        v2 = calculate_variance(nxt.get("chain"), float(nxt["T"]), float(r2))
    errors: list[str] = []
    if v1.get("error"):
        errors.append(f"near:{v1['error']}")
    if v2 is not None and v2.get("error"):
        errors.append(f"next:{v2['error']}")
    var1 = v1.get("variance")
    var2 = v2.get("variance") if v2 else None
    T1 = float(near["T"])
    T2 = float(nxt["T"]) if nxt is not None else None
    if var1 is None:
        return {
            "gvz": None,
            "T1": T1,
            "T2": T2,
            "var1": None,
            "var2": var2,
            "F1": v1.get("F"),
            "F2": v2.get("F") if v2 else None,
            "K0": v1.get("K0"),
            "var30": None,
            "errors": errors or ["near_variance_failed"],
        }
    var30 = interpolate_var30(var1, T1, var2, T2)
    gvz = 100.0 * math.sqrt(max(var30, 0.0))
    return {
        "gvz": round(gvz, 2),
        "T1": T1,
        "T2": T2,
        "var1": var1,
        "var2": var2,
        "F1": v1.get("F"),
        "F2": v2.get("F") if v2 else None,
        "K0": v1.get("K0"),
        "K01": v1.get("K0"),
        "K02": v2.get("K0") if v2 else None,
        "var30": var30,
        "errors": errors,
    }


def _smile_vol(k: float, f: float, atm: float, sig25p: float, sig25c: float, t: float) -> float:
    """三价 smile：25ΔP / ATM / 25ΔC，按行权价线性插值，外侧平推。"""
    sqrt_t = math.sqrt(max(t, 1e-12))
    k_25p = f * math.exp(-NORM_INV_25 * sig25p * sqrt_t + 0.5 * sig25p * sig25p * t)
    k_25c = f * math.exp(NORM_INV_25 * sig25c * sqrt_t + 0.5 * sig25c * sig25c * t)
    nodes = sorted([(k_25p, sig25p), (f, atm), (k_25c, sig25c)], key=lambda x: x[0])
    if k <= nodes[0][0]:
        return nodes[0][1]
    if k >= nodes[-1][0]:
        return nodes[-1][1]
    for i in range(len(nodes) - 1):
        k0, v0 = nodes[i]
        k1, v1 = nodes[i + 1]
        if k0 <= k <= k1:
            if k1 <= k0:
                return v0
            w = (k - k0) / (k1 - k0)
            return v0 + w * (v1 - v0)
    return atm


def _black76_price(F: float, K: float, r: float, sigma: float, T: float) -> tuple[float, float]:
    """Black-76 欧式：C = e^{-rT}[F N(d1) − K N(d2)]，P 对称。"""
    df = math.exp(-r * T)
    if sigma <= 0 or T <= 0:
        intrinsic_c = df * max(F - K, 0.0)
        intrinsic_p = df * max(K - F, 0.0)
        return intrinsic_c, intrinsic_p
    vol_sqrt_t = sigma * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * T) / vol_sqrt_t
    d2 = d1 - vol_sqrt_t
    call = df * (F * _norm_cdf(d1) - K * _norm_cdf(d2))
    put = df * (K * _norm_cdf(-d2) - F * _norm_cdf(-d1))
    return call, put


def calculate_variance_black76(
    spot: Any,
    F: Any,
    rate: Any,
    strike_row: Any,
    T: Any,
) -> dict[str, Any]:
    """§8.2 OTC 扩展：F=S e^{(r−q)T}（q 默认 0.005），ATM+RR25+BF25 重构 smile 后 Black-76 定价。

    σ25C = ATM + BF25 + 0.5·RR25；σ25P = ATM + BF25 − 0.5·RR25。
    返回各 strike 的 call_mid / put_mid，供后续喂给 calculate_variance。
    """
    t = _f(T)
    r = _f(rate)
    s = _f(spot)
    if t is None or t <= 0 or r is None:
        return {"items": [], "error": "bad_T_or_rate"}
    row = strike_row if isinstance(strike_row, dict) else {}
    q = _f(_row_get(row, "q", "lease_rate", "lease"))
    if q is None:
        q = LEASE_RATE_DEFAULT
    fwd = _f(F)
    if fwd is None or fwd <= 0:
        if s is None or s <= 0:
            return {"items": [], "error": "bad_spot_or_F", "q": q}
        fwd = s * math.exp((r - q) * t)
    atm = _f(_row_get(row, "atm", "atm_vol", "sigma_atm", "vol"))
    rr25 = _f(_row_get(row, "rr25", "RR25", "risk_reversal")) or 0.0
    bf25 = _f(_row_get(row, "bf25", "BF25", "butterfly")) or 0.0
    if atm is None or atm <= 0:
        return {"items": [], "error": "missing_atm_vol", "F": fwd, "q": q}
    # σ25C / σ25P
    sig25c = atm + bf25 + 0.5 * rr25
    sig25p = atm + bf25 - 0.5 * rr25
    strikes: list[float] = []
    raw_strikes = row.get("strikes") or row.get("K") or row.get("strike")
    if isinstance(strike_row, list):
        raw_strikes = strike_row
    if isinstance(raw_strikes, (int, float, str)):
        raw_strikes = [raw_strikes]
    if isinstance(raw_strikes, list):
        for item in raw_strikes:
            if isinstance(item, dict):
                k = _f(_row_get(item, "strike", "K", "k"))
            else:
                k = _f(item)
            if k is not None and k > 0:
                strikes.append(k)
    if not strikes:
        strikes = [fwd]
    items: list[dict[str, Any]] = []
    for k in strikes:
        sigma = max(_smile_vol(k, fwd, atm, sig25p, sig25c, t), 1e-6)
        call, put = _black76_price(fwd, k, r, sigma, t)
        items.append(
            {
                "strike": k,
                "call_mid": call,
                "put_mid": put,
                "iv": sigma,
            }
        )
    return {
        "items": items,
        "F": fwd,
        "q": q,
        "atm": atm,
        "sigma_25c": sig25c,
        "sigma_25p": sig25p,
        "error": None,
    }


def _log_returns(prices: list[float]) -> list[float]:
    rets: list[float] = []
    for i in range(1, len(prices)):
        a, b = prices[i - 1], prices[i]
        if a is None or b is None or a <= 0 or b <= 0:
            continue
        rets.append(math.log(b / a))
    return rets


def _ann_from_second_moment(rets: list[float], annual: int) -> float | None:
    if len(rets) < 1:
        return None
    second = sum(x * x for x in rets) / len(rets)
    if second < 0:
        return None
    return _round2(100.0 * math.sqrt(annual * second))


def _ewma_ann(rets: list[float], lam: float, annual: int) -> float | None:
    if not rets:
        return None
    var = rets[0] * rets[0]
    for r in rets[1:]:
        var = lam * var + (1.0 - lam) * r * r
    return _round2(100.0 * math.sqrt(annual * var))


def realized_vol_30d(
    prices: Any,
    window: int = 30,
    annual: int = ANNUAL_TRADING,
) -> dict[str, Any]:
    """对数收益 → 年化 √(252·E[r²])；同时给 20/30/60 与 EWMA(λ=0.94)。百分数保留两位。"""
    series: list[float] = []
    if isinstance(prices, dict):
        prices = prices.get("prices") or prices.get("items") or []
    for p in prices or []:
        if isinstance(p, (list, tuple)) and p:
            n = _f(p[-1])
        elif isinstance(p, dict):
            n = _f(p.get("xau_usd") or p.get("price") or p.get("close"))
        else:
            n = _f(p)
        if n is not None and n > 0:
            series.append(n)
    rets = _log_returns(series)
    win = int(window or 30)
    if win < 2:
        win = 30

    def _windowed(n: int) -> float | None:
        if len(rets) < n:
            return None
        return _ann_from_second_moment(rets[-n:], annual)

    ewma_rets = rets[-win:] if len(rets) >= 2 else rets
    out = {
        "realized_20d": _windowed(20),
        "realized_30d": _windowed(30),
        "realized_60d": _windowed(60),
        "ewma_30d": _ewma_ann(ewma_rets, EWMA_LAMBDA, annual) if len(ewma_rets) >= 1 else None,
        "n_prices": len(series),
        "n_returns": len(rets),
        "window": win,
        "error": None,
    }
    if win not in (20, 30, 60):
        out[f"realized_{win}d"] = _windowed(win)
    if len(series) < 2:
        out["error"] = "insufficient_prices"
    return out


def _load_xau_spot_series(limit: int = SPOT_SQL_LIMIT) -> tuple[list[dict[str, Any]], str | None]:
    """WHERE xau_usd IS NOT NULL ORDER BY trade_date DESC LIMIT N，再反序成升序。"""
    n = max(2, min(int(limit or SPOT_SQL_LIMIT), 500))
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT trade_date, xau_usd FROM gold_pm_daily_snapshot "
                f"WHERE xau_usd IS NOT NULL ORDER BY trade_date DESC LIMIT {n}"
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("gold-vol-index load xau_usd failed: %s", exc)
        return [], f"db:{type(exc).__name__}"
    items: list[dict[str, Any]] = []
    for row in rows or []:
        rec = dict(row)
        px = _f(rec.get("xau_usd"))
        d = rec.get("trade_date")
        iso = _as_date(d)
        if px is None or px <= 0:
            continue
        items.append({"trade_date": iso.isoformat() if iso else str(d), "xau_usd": px})
    items.reverse()
    return items, None


def _fetch_realtime_xau(timeout: float = 5.0) -> tuple[float | None, str | None]:
    """内部实时现货：realtime/precious-metals hf_XAU current_price。返回 (px, asof_iso)。"""
    try:
        import httpx

        with httpx.Client(timeout=timeout) as client:
            resp = client.get(
                "http://127.0.0.1:8000/api/v1/realtime/precious-metals"
            )
            resp.raise_for_status()
            data = resp.json()
        for it in data.get("items") or []:
            if it.get("product_key") in ("hf_XAU", "XAU", "xau_usd"):
                px = _f(it.get("current_price"))
                if px and px > 0:
                    return px, str(it.get("as_of") or data.get("timestamp") or "")
        return None, None
    except Exception as exc:  # noqa: BLE001
        log.warning("gold-vol-index fetch realtime xau failed: %s", exc)
        return None, None


def _append_intraday_spot(series: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str | None]:
    """若库表最新日期 < 今日，用实时盘中价补尾（标注 intraday）。返回 (series, intraday_note)。"""
    today = _today()
    last = None
    for row in reversed(series):
        if isinstance(row, dict) and row.get("trade_date"):
            last = str(row["trade_date"])[:10]
            break
    if last and last >= today.isoformat():
        return series, None
    px, _asof = _fetch_realtime_xau()
    if px is None:
        return series, None
    series = list(series) + [{"trade_date": today.isoformat(), "xau_usd": px, "intraday": True}]
    return series, f"{today.isoformat()} 为实时盘中价（{px:,.2f} USD/oz）"


def _parse_chain_json(chain_json: Any) -> tuple[Any | None, Any | None, Any | None, str | None]:
    """返回 (option_chain, rates, current_date, error)。"""
    if chain_json is None or chain_json == "":
        return None, None, None, None
    raw: Any = chain_json
    if isinstance(chain_json, str):
        try:
            raw = json.loads(chain_json)
        except json.JSONDecodeError as exc:
            return None, None, None, f"chain_json:{exc.msg}"
    if not isinstance(raw, (dict, list)):
        return None, None, None, "chain_json:not_object"
    if isinstance(raw, dict):
        if "option_chain" in raw:
            chain = raw.get("option_chain")
        else:
            chain = raw
        return (
            chain,
            raw.get("risk_free_rates") or raw.get("rates"),
            raw.get("current_date") or raw.get("asof") or raw.get("as_of"),
            None,
        )
    return raw, None, None, None


def build_gold_vol_index(
    window: int = 30,
    chain_json: str | None = None,
    option_chain: Any | None = None,
    risk_free_rates: Any | None = None,
    current_date: Any | None = None,
    prices: Any | None = None,
    limit: int = SPOT_SQL_LIMIT,
) -> dict[str, Any]:
    """端点主函数：默认 realized_proxy；带 option_chain / chain_json 则走 full_gvz。"""
    errors: list[str] = []
    intraday_note: str | None = None
    series: list[dict[str, Any]] = []
    if prices is not None:
        parsed = realized_vol_30d(prices, window=window)
        if isinstance(prices, list) and prices and isinstance(prices[0], dict):
            series = [p for p in prices if isinstance(p, dict)]
        else:
            series = [{"xau_usd": _f(p)} for p in (prices or [])]
    else:
        series, db_err = _load_xau_spot_series(limit=limit)
        if db_err:
            errors.append(db_err)
        series, intraday_note = _append_intraday_spot(series)
        parsed = realized_vol_30d(
            [row.get("xau_usd") for row in series],
            window=window,
        )
    if parsed.get("error"):
        errors.append(parsed["error"])

    data_as_of = None
    for row in reversed(series):
        if isinstance(row, dict) and row.get("trade_date"):
            data_as_of = str(row["trade_date"])
            break

    chain_obj = option_chain
    rates = risk_free_rates
    asof = current_date
    if chain_json:
        parsed_chain, parsed_rates, parsed_asof, chain_err = _parse_chain_json(chain_json)
        if chain_err:
            errors.append(chain_err)
        else:
            chain_obj = chain_obj or parsed_chain
            rates = rates or parsed_rates
            asof = asof or parsed_asof

    gvz_block: dict[str, Any] | None = None
    method = "realized_proxy"
    chain_source = SOURCE_CHAIN_NONE
    if chain_obj:
        gvz_block = calculate_gvz(asof or data_as_of or _today(), chain_obj, rates)
        chain_source = SOURCE_CHAIN_REQ
        if gvz_block.get("gvz") is not None:
            method = "full_gvz"
        elif gvz_block.get("errors"):
            errors.extend(str(e) for e in gvz_block["errors"])

    note = ANNUAL_NOTE
    if method == "realized_proxy":
        note = ANNUAL_NOTE + " 当前无可用期权链（CBOE GLD / Yahoo crumb / Tushare SHFE 均不可得）。"
    if intraday_note and method == "realized_proxy":
        note = note + " " + intraday_note

    payload: dict[str, Any] = {
        "success": parsed.get("realized_30d") is not None or method == "full_gvz",
        "method": method,
        "gvz": gvz_block.get("gvz") if gvz_block else None,
        "realized_30d": parsed.get("realized_30d"),
        "realized_20d": parsed.get("realized_20d"),
        "realized_60d": parsed.get("realized_60d"),
        "ewma_30d": parsed.get("ewma_30d"),
        "annual_note": ANNUAL_NOTE,
        "data_as_of": data_as_of,
        "sources": {
            "gold_spot": SOURCE_SPOT,
            "option_chain": chain_source,
        },
        "note": note,
        "window": int(window or 30),
        "n_prices": parsed.get("n_prices"),
    }
    if gvz_block:
        payload.update(
            {
                "T1": gvz_block.get("T1"),
                "T2": gvz_block.get("T2"),
                "var1": gvz_block.get("var1"),
                "var2": gvz_block.get("var2"),
                "F1": gvz_block.get("F1"),
                "F2": gvz_block.get("F2"),
                "K0": gvz_block.get("K0"),
                "var30": gvz_block.get("var30"),
            }
        )
    if errors:
        payload["errors"] = errors
        if parsed.get("realized_30d") is None and method != "full_gvz":
            payload["success"] = False
    return payload
