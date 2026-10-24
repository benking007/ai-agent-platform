"""forecast_event_tracker — A 股业绩预告 / 业绩快报检测

每日 closing_brief 检测今日是否有持仓 / 观察池公司发布业绩预告 / 快报。
命中则在简报里高亮（预增/预减/扭亏/续亏 + 同比预测）。

关键事件 type：
  - 预增、预减、续盈、续亏、扭亏、首亏、略增、略减、不确定
"""
from __future__ import annotations
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import query_fin_data  # noqa: E402

# 持仓 + 观察池 A 股代码（含 ts_code 后缀）
HOLDING_A_CODES = [
    "000426.SZ",  # 兴业银锡
]

WATCH_A_CODES = [
    "688981.SH",  # 中芯国际 A 股
]


def check_recent_forecasts(codes: list[str], days: int = 7) -> list[dict]:
    """对每只代码拿近 N 天业绩预告。"""
    cutoff = time.strftime("%Y%m%d", time.localtime(time.time() - days * 86400))
    out = []
    for code in codes:
        try:
            p = query_fin_data(
                "/api/v1/findata/fina/forecast",
                {"ts_code": code, "start_date": cutoff},
            )
        except Exception as exc:  # noqa: BLE001
            out.append({"code": code, "error": str(exc)})
            continue
        items = p.get("items") or []
        for r in items:
            ann = r.get("ann_date") or ""
            if ann and ann >= cutoff:
                out.append({
                    "code": code,
                    "ann_date": ann,
                    "end_date": r.get("end_date"),
                    "type": r.get("type"),
                    "p_change_min": r.get("p_change_min"),
                    "p_change_max": r.get("p_change_max"),
                    "net_profit_min": r.get("net_profit_min"),  # 万元
                    "net_profit_max": r.get("net_profit_max"),
                    "summary": (r.get("summary") or "")[:200],
                    "change_reason": (r.get("change_reason") or "")[:200],
                })
    return out


def check_recent_express(codes: list[str], days: int = 7) -> list[dict]:
    """业绩快报（财报正式披露前的快报）— 接口待集成 Tushare express。"""
    # 暂只接入预告；express 端点在 fin-data 未必暴露，先空
    return []


def check_holdings_and_watchlist(days: int = 7) -> dict:
    fc_h = check_recent_forecasts(HOLDING_A_CODES, days=days)
    fc_w = check_recent_forecasts(WATCH_A_CODES, days=days)
    return {
        "days": days,
        "holdings": fc_h,
        "watchlist": fc_w,
        "n_holdings_hit": len(fc_h),
        "n_watchlist_hit": len(fc_w),
    }


if __name__ == "__main__":
    import json as _json
    r = check_holdings_and_watchlist(days=14)
    print(_json.dumps(r, ensure_ascii=False, indent=2, default=str)[:2500])
