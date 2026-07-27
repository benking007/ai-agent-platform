"""eps_forecast_tracker — A 股持仓一致预期 EPS + 前向 PE 追踪

数据源：fin-data /api/v1/aspd/eps-forecast（同花顺机构一致预期，免 key）

价值：
  - 价值投资核心变量：现价 / EPS(next year) = 前向 PE
  - 一致预期机构数（n_institutions）反映共识强度
  - 行业平均 EPS 做横向对比
  - 多年预期看增长曲线（2026 / 2027 / 2028）

提供：
  - get_eps_forecast(code) → 原始 records
  - compute_forward_pe(code, current_price) → {forward_pe_2026, forward_pe_2027, ...}
  - assess_valuation(code, current_price, history_band) → {🟢/🟡/🔴, 解读}
"""
from __future__ import annotations
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import query_fin_data  # noqa: E402


def get_eps_forecast(code: str) -> dict:
    """拿 A 股一致预期 EPS。

    Args:
        code: 6 位代码（如 000426，可带或不带后缀）

    Returns:
        {ok, records: [{year, n_institutions, eps_min, eps_avg, eps_max, industry_avg}, ...]}
        失败返回 {ok: False, error}
    """
    bare = (code or "").strip().split(".")[0]
    if not bare.isdigit() or len(bare) != 6:
        return {"ok": False, "error": f"invalid code: {code}"}
    try:
        payload = query_fin_data("/api/v1/aspd/eps-forecast", {"code": bare})
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    records = payload.get("records") if isinstance(payload, dict) else None
    if not records:
        return {"ok": False, "error": "no records"}
    return {"ok": True, "code": bare, "records": records}


def compute_forward_pe(code: str, current_price: float) -> dict:
    """算前向 PE = price / EPS_avg。"""
    fc = get_eps_forecast(code)
    if not fc.get("ok"):
        return {"ok": False, "error": fc.get("error"), "code": code}
    out = {"ok": True, "code": code, "current_price": current_price, "items": []}
    for r in fc["records"]:
        eps_avg = r.get("eps_avg")
        if not isinstance(eps_avg, (int, float)) or eps_avg <= 0:
            continue
        ind_avg = r.get("industry_avg")
        try:
            ind_pe = round(current_price / float(ind_avg), 2) if ind_avg else None
        except Exception:  # noqa: BLE001
            ind_pe = None
        out["items"].append({
            "year": r.get("year"),
            "n_institutions": r.get("n_institutions"),
            "eps_min": r.get("eps_min"),
            "eps_avg": eps_avg,
            "eps_max": r.get("eps_max"),
            "industry_avg_eps": ind_avg,
            "forward_pe_avg": round(current_price / float(eps_avg), 2),
            "forward_pe_min": round(current_price / float(r.get("eps_max") or eps_avg), 2),
            "forward_pe_max": round(current_price / float(r.get("eps_min") or eps_avg), 2),
            "industry_avg_pe": ind_pe,
        })
    return out


def assess_valuation(
    code: str,
    current_price: float,
    history_pe_band: tuple[float, float] | None = None,
) -> dict:
    """估值评估。

    Args:
        current_price: 当前价
        history_pe_band: (low, high) 历史 PE 中枢区间；None 时不评

    Returns:
        {ok, summary, items: [{year, forward_pe_avg, vs_history, flag}], action}
    """
    pe_data = compute_forward_pe(code, current_price)
    if not pe_data.get("ok"):
        return pe_data

    items = []
    for item in pe_data["items"]:
        fpe = item["forward_pe_avg"]
        flag = "🟢"
        comment = ""
        if history_pe_band:
            low, high = history_pe_band
            mid = (low + high) / 2
            if fpe < low:
                flag = "🟢"
                comment = f"前向 PE {fpe} 低于历史区间下界 {low}（低估）"
            elif fpe < mid:
                flag = "🟢"
                comment = f"前向 PE {fpe} 在历史区间下半段（合理偏低）"
            elif fpe < high:
                flag = "🟡"
                comment = f"前向 PE {fpe} 在历史区间上半段（合理偏高）"
            else:
                flag = "🔴"
                comment = f"前向 PE {fpe} 高于历史区间上界 {high}（高估）"
        else:
            comment = f"前向 PE {fpe}（无历史区间对比）"
        items.append({
            "year": item["year"],
            "forward_pe_avg": fpe,
            "n_institutions": item["n_institutions"],
            "industry_avg_pe": item.get("industry_avg_pe"),
            "flag": flag,
            "comment": comment,
        })

    summary = items[0]["comment"] if items else "无预期数据"
    return {
        "ok": True,
        "code": code,
        "current_price": current_price,
        "history_pe_band": history_pe_band,
        "items": items,
        "summary": summary,
    }


# ─── 持仓集成 ───

# A 股个股持仓（注意：腾讯 / 重庆机电是港股，aspd-eps-forecast 只覆盖 A 股）
A_HOLDING_VALUATION_TARGETS = [
    # (code, name, history_pe_band)
    ("000426", "兴业银锡", (15.0, 28.0)),  # 与触发位检查的 PE 区间一致
]


def fetch_holdings_eps(realtime_prices: dict[str, float] | None = None) -> list[dict]:
    """对所有 A 股持仓个股拿一致预期 EPS + 前向 PE。

    Args:
        realtime_prices: {code: price}，由 closing_brief 传入；缺失时降级到 fin-data 实时

    Returns:
        list of assess_valuation 结果
    """
    out = []
    rp = realtime_prices or {}
    for code, name, band in A_HOLDING_VALUATION_TARGETS:
        price = rp.get(code) or rp.get(f"{code}.SZ") or rp.get(f"{code}.SH")
        if not isinstance(price, (int, float)):
            # 备用：拉 realtime
            try:
                payload = query_fin_data("/api/v1/realtime/quotes", {"symbols": f"sz{code}" if code.startswith("0") else f"sh{code}"})
                items = payload.get("items") or []
                if items:
                    price = items[0].get("last")
            except Exception:  # noqa: BLE001
                price = None
        if not isinstance(price, (int, float)):
            out.append({"code": code, "name": name, "error": "no price"})
            continue
        r = assess_valuation(code, float(price), band)
        r["name"] = name
        out.append(r)
    return out


if __name__ == "__main__":
    import json as _json
    if len(sys.argv) < 2:
        print("Usage: eps_forecast_tracker.py <code> [price] [pe_low] [pe_high]")
        print("       eps_forecast_tracker.py holdings")
        sys.exit(0)
    if sys.argv[1] == "holdings":
        for r in fetch_holdings_eps():
            print(_json.dumps(r, ensure_ascii=False, indent=2, default=str))
        sys.exit(0)
    code = sys.argv[1]
    price = float(sys.argv[2]) if len(sys.argv) > 2 else None
    band = None
    if len(sys.argv) > 4:
        band = (float(sys.argv[3]), float(sys.argv[4]))
    if price is not None:
        r = assess_valuation(code, price, band)
    else:
        r = get_eps_forecast(code)
    print(_json.dumps(r, ensure_ascii=False, indent=2, default=str))
