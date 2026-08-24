"""
/services/realtime_market_flow.py — 全市场主力资金流（盘中实时，同花顺）。

数据源：akshare stock_fund_flow_individual(symbol='即时') —— 同花顺当日全市场
资金流（一次请求 105 页 ≈ 16s，覆盖 5000+ 只：最新价/涨跌幅/换手率/流入/流出/
净额/成交额）。净额口径 = 同花顺主力净流入（超大单+大单）。东财 push2 本机 502、
腾讯 ff_ 接口已失效（none_match），同花顺为本机已验证唯一全市场实时资金源。

缓存 120s（拉取 16s 较重，资金流 2 分钟敏感度足够）。

返回：
{
  "success": true, "source": "ths:fund_flow_individual", "fetched_at": "...",
  "count": 5207, "market_inflow_yi": ..., "market_outflow_yi": ...,
  "market_net_yi": ...,   # 全市场主力净流入（亿，负=净流出）
  "top_in":  [{"code","name","pct","amount_yi","net_yi","turnover"}...10],
  "top_out": [...10],
  "sectors": {"top_in": [{"name","net_yi","count"}...5],
              "top_out": [...5]},
}
失败返回 {"success": False, "error": ...}
"""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

_CACHE_TTL = 120.0
_lock = threading.Lock()
_cache: dict[str, Any] = {"_at": 0.0}

try:
    import akshare as ak
except Exception:  # pragma: no cover
    ak = None  # type: ignore[assignment]


def _to_float(v) -> float:
    try:
        if v is None:
            return 0.0
        s = str(v).strip()
        if not s or s in ("-", "--", "None"):
            return 0.0
        neg = 1.0
        if s.startswith("-"):
            neg = -1.0
            s = s[1:]
        unit = 1.0
        for suf, m in (("亿", 1e8), ("万", 1e4), ("万亿", 1e12)):
            if s.endswith(suf):
                unit = m
                s = s[: -len(suf)]
                break
        try:
            return neg * float(s) * unit
        except ValueError:
            return 0.0
    except Exception:
        return 0.0


def _beijing_now_iso() -> str:
    try:
        from core._timeutil import beijing_now_iso  # type: ignore
        return beijing_now_iso()
    except Exception:
        from datetime import datetime, timezone, timedelta
        return datetime.now(timezone(timedelta(hours=8))).isoformat()


def _load_sw_map() -> dict[str, str]:
    try:
        from services.realtime_market_breadth import _load_sw_l1_map
        return _load_sw_l1_map()
    except Exception:
        return {}


def _fetch_raw() -> list[dict[str, Any]]:
    """akshare 拉取 + 标准化。抛异常由调用方兜住。"""
    if ak is None:
        raise RuntimeError("akshare unavailable")
    df = ak.stock_fund_flow_individual(symbol="即时")
    rows: list[dict[str, Any]] = []
    for _, r in df.iterrows():
        rows.append(
            {
                "code": str(r.get("股票代码") or "").zfill(6),
                "name": str(r.get("股票简称") or ""),
                "price": _to_float(r.get("最新价")),
                "pct": _to_float(str(r.get("涨跌幅") or "").replace("%", "")),
                "turnover": _to_float(str(r.get("换手率") or "").replace("%", "")),
                "inflow": _to_float(r.get("流入资金")),
                "outflow": _to_float(r.get("流出资金")),
                "net": _to_float(r.get("净额")),
                "amount": _to_float(r.get("成交额")),
            }
        )
    return rows


def fetch_market_flow(force: bool = False, ttl: float | None = None) -> dict[str, Any]:
    """全市场主力资金流（同花顺即时）。默认 120s 缓存。"""
    global _cache
    ttl = ttl or _CACHE_TTL
    now = time.time()
    with _lock:
        if not force and _cache.get("success") and now - _cache["_at"] < ttl:
            out = dict(_cache)
            out["_cached"] = True
            return out

    t0 = time.time()
    try:
        rows = _fetch_raw()
    except Exception as exc:  # noqa: BLE001
        return {"success": False, "error": f"ths fund flow fetch failed: {exc}"}

    if not rows:
        return {"success": False, "error": "ths fund flow empty"}

    net_sum = sum(r["net"] for r in rows)
    inflow_sum = sum(r["inflow"] for r in rows)
    outflow_sum = sum(r["outflow"] for r in rows)

    ranked = sorted(rows, key=lambda r: r["net"], reverse=True)
    top_in = [
        {
            "code": r["code"],
            "name": r["name"],
            "pct": round(r["pct"], 2),
            "amount_yi": round(r["amount"] / 1e8, 2),
            "net_yi": round(r["net"] / 1e8, 2),
            "turnover": round(r["turnover"], 2),
        }
        for r in ranked[:10]
    ]
    top_out = [
        {
            "code": r["code"],
            "name": r["name"],
            "pct": round(r["pct"], 2),
            "amount_yi": round(r["amount"] / 1e8, 2),
            "net_yi": round(r["net"] / 1e8, 2),
            "turnover": round(r["turnover"], 2),
        }
        for r in ranked[-10:][::-1]
    ]

    # 申万 L1 行业聚合（主力净额）
    sw_map = _load_sw_map()
    sec_acc: dict[str, dict[str, Any]] = {}
    for r in rows:
        name = sw_map.get(r["code"])
        if not name:
            continue
        g = sec_acc.setdefault(name, {"name": name, "net": 0.0, "count": 0})
        g["net"] += r["net"]
        g["count"] += 1
    sec_items = sorted(sec_acc.values(), key=lambda g: g["net"], reverse=True)
    sectors = {
        "top_in": [
            {"name": g["name"], "net_yi": round(g["net"] / 1e8, 2), "count": g["count"]}
            for g in sec_items[:5]
        ],
        "top_out": [
            {"name": g["name"], "net_yi": round(g["net"] / 1e8, 2), "count": g["count"]}
            for g in sec_items[-5:][::-1]
        ],
    }

    result = {
        "success": True,
        "source": "ths:fund_flow_individual",
        "fetched_at": _beijing_now_iso(),
        "count": len(rows),
        "elapsed_s": round(time.time() - t0, 1),
        "market_inflow_yi": round(inflow_sum / 1e8, 1),
        "market_outflow_yi": round(outflow_sum / 1e8, 1),
        "market_net_yi": round(net_sum / 1e8, 1),
        "top_in": top_in,
        "top_out": top_out,
        "sectors": sectors,
        "_cached": False,
    }
    with _lock:
        _cache = dict(result)
        _cache["_at"] = now
    return result
