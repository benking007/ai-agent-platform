"""fund_div_tracker — 持仓基金分红除息识别

防"净值假跌"误判：基金分红除息日 NAV 看上去下跌，但收益不变。

用法：
  check_recent_divs() → 近 N 天持仓基金有无除权除息
  返回 {持仓 code: [div records...]}

集成：closing_brief + fundamental_review
"""
from __future__ import annotations
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import query_fin_data  # noqa: E402


# 持仓基金代码
HOLDING_FUND_CODES = [
    "002207.OF", "014156.OF", "016665.OF", "021277.OF",
    "022184.OF", "011609.OF", "160424.OF",
]


def _yyyymmdd_n_days_ago(n: int) -> str:
    return time.strftime("%Y%m%d", time.localtime(time.time() - n * 86400))


def check_fund_divs(code: str, lookback_days: int = 30) -> dict:
    """单只基金近 N 天分红除息记录。"""
    end = time.strftime("%Y%m%d")
    start = _yyyymmdd_n_days_ago(lookback_days)
    try:
        payload = query_fin_data(
            "/api/v1/tushare/fund/div",
            {"ts_code": code, "start_date": start, "end_date": end},
        )
    except Exception as exc:  # noqa: BLE001
        return {"code": code, "error": str(exc)}
    items = payload.get("items") or []
    return {
        "code": code,
        "n_records": len(items),
        "items": [
            {
                "ann_date": r.get("ann_date"),
                "ex_date": r.get("ex_date"),
                "record_date": r.get("record_date"),
                "pay_date": r.get("pay_date"),
                "div_cash": r.get("div_cash"),
                "div_proc": r.get("div_proc"),
            }
            for r in items
        ],
    }


def check_recent_divs(lookback_days: int = 14) -> dict:
    """全持仓基金近 N 天除权除息扫描。

    Returns:
        {
            "lookback_days": N,
            "scanned_codes": [...],
            "alerts": [{"code", "name", "ex_date", "div_cash", "msg"}],  # 命中的
            "details": {code: {...}, ...},
        }
    """
    today = time.strftime("%Y%m%d")
    cutoff = _yyyymmdd_n_days_ago(lookback_days)
    alerts = []
    details = {}
    for code in HOLDING_FUND_CODES:
        d = check_fund_divs(code, lookback_days=lookback_days)
        details[code] = d
        for it in d.get("items", []) or []:
            ex_date = it.get("ex_date") or ""
            if ex_date and ex_date >= cutoff:
                alerts.append({
                    "code": code,
                    "ex_date": ex_date,
                    "div_cash": it.get("div_cash"),
                    "div_proc": it.get("div_proc"),
                    "msg": f"{code} 除息日 {ex_date}（每份派 {it.get('div_cash')} 元）—— 净值除息下跌非真实跌幅",
                })
    return {
        "lookback_days": lookback_days,
        "today": today,
        "scanned_codes": list(HOLDING_FUND_CODES),
        "alerts": alerts,
        "n_alerts": len(alerts),
        "details": details,
    }


if __name__ == "__main__":
    import json as _json
    r = check_recent_divs(lookback_days=30)
    print(_json.dumps({
        "lookback_days": r["lookback_days"],
        "n_alerts": r["n_alerts"],
        "alerts": r["alerts"],
    }, ensure_ascii=False, indent=2, default=str))
