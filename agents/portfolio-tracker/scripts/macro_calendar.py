"""macro_calendar — 宏观经济日历（中国 + 国际）

每周 fundamental_review 跑一次：扫下周关键宏观事件 + 美股财报日。

数据源：
  - Tushare `cn_schedule`（国家统计局发布日历，中国 CPI/PMI/GDP 等）
  - Tushare `eco_cal`（国际经济日历，含美国 CPI/FOMC/非农等）

关键事件过滤：
  - 中国 CPI / PPI / PMI / GDP / 货币（M2）/ 社融 → 影响 A 股 + 黄金
  - 美国 CPI / FOMC / 非农 / 零售 → 影响 QDII + 黄金
  - 欧洲 ECB → 影响黄金
"""
from __future__ import annotations
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import _tushare_call  # noqa: E402


# 关键词过滤：只保留对持仓重要的事件
KEY_KEYWORDS = [
    # 中国
    "CPI", "PPI", "PMI", "GDP", "货币", "M0", "M1", "M2",
    "社融", "金融机构", "存款", "贷款", "外汇储备", "外贸", "工业生产",
    "固定资产", "工业企业", "采购经理",
    # 美国
    "美国CPI", "美联储", "FOMC", "非农", "失业率", "零售", "PCE",
    "ISM", "GDP", "耐用品", "成屋", "新屋",
    # 欧洲
    "欧元区", "ECB", "欧央行", "德国", "英国央行",
    # 通用
    "议息", "利率", "降息", "加息", "降准", "MLF", "LPR",
]


def _yyyymmdd_in(n_days: int) -> str:
    return time.strftime("%Y%m%d", time.localtime(time.time() + n_days * 86400))


def _yyyymmdd_today() -> str:
    return time.strftime("%Y%m%d")


def fetch_cn_schedule(days_forward: int = 14) -> list[dict]:
    """国家统计局发布日历，近 N 天。cn_schedule 不支持区间，全量后 Python 过滤。"""
    today = _yyyymmdd_today()
    end = _yyyymmdd_in(days_forward)
    rows, status = _tushare_call("cn_schedule")
    if not rows:
        return []
    items = []
    for r in rows:
        title = (r.get("title") or "")
        d = r.get("publish_date") or ""
        # 时间窗口 + 关键词过滤
        if not (today <= d <= end):
            continue
        if not any(kw in title for kw in KEY_KEYWORDS):
            continue
        items.append({
            "date": d,
            "time": None,
            "country": "中国",
            "event": title,
            "issuing_org": r.get("issuing_org"),
            "category": "schedule",
        })
    items.sort(key=lambda x: x["date"] or "")
    return items


def fetch_eco_cal(days_forward: int = 14) -> list[dict]:
    """国际经济日历。"""
    today = _yyyymmdd_today()
    end = _yyyymmdd_in(days_forward)
    rows, status = _tushare_call(
        "eco_cal",
        start_date=today,
        end_date=end,
    )
    if not rows:
        return []
    items = []
    for r in rows:
        ev = (r.get("event") or "")
        if any(kw in ev for kw in KEY_KEYWORDS):
            items.append({
                "date": r.get("date"),
                "time": r.get("time"),
                "country": r.get("country"),
                "event": ev,
                "currency": r.get("currency"),
                "pre_value": r.get("pre_value"),
                "fore_value": _safe_str(r.get("fore_value")),
                "category": "eco_cal",
            })
    items.sort(key=lambda x: (x["date"] or "", x.get("time") or ""))
    return items


def _safe_str(v) -> str | None:
    if v is None:
        return None
    try:
        import math
        if isinstance(v, float) and math.isnan(v):
            return None
    except Exception:  # noqa: BLE001
        pass
    return str(v)


def get_macro_calendar(days: int = 14) -> dict:
    """汇总下 N 天关键宏观日历。"""
    cn = fetch_cn_schedule(days_forward=days)
    intl = fetch_eco_cal(days_forward=days)
    return {
        "days_forward": days,
        "today": _yyyymmdd_today(),
        "cn_events": cn,
        "intl_events": intl,
        "n_cn": len(cn),
        "n_intl": len(intl),
    }


if __name__ == "__main__":
    import json as _json
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 14
    r = get_macro_calendar(days)
    print(_json.dumps(r, ensure_ascii=False, indent=2, default=str)[:4000])
