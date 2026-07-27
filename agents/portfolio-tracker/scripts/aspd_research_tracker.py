"""aspd_research_tracker — A 股持仓个股近期券商研报追踪

数据源：fin-data /api/v1/aspd/research/reports（东财公开接口，免 key）

用途：
  - 周日 fundamental_review 加段「持仓股近期研报摘要」
  - 提取：标题 / 评级 / 当年/明年 EPS 预测 / 当年/明年 PE / 评级变化

只对 A 股有效（aspd-research 是 A 股专属，港股没有等价接口）。
"""
from __future__ import annotations
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import query_fin_data  # noqa: E402


# 评级变化 ratingChange 映射（东财）
RATING_CHANGE_MAP = {
    -1: "下调",
    0: "首次评级",
    1: "维持",
    2: "上调",
    3: "维持",
    None: "—",
}


def get_recent_reports(code: str, days: int = 14, max_n: int = 8) -> dict:
    """拿持仓股近 N 天研报。"""
    bare = (code or "").strip().split(".")[0]
    if not bare.isdigit() or len(bare) != 6:
        return {"ok": False, "error": f"invalid code: {code}"}
    try:
        p = query_fin_data(
            "/api/v1/aspd/research/reports",
            {"code": bare, "page_size": max_n, "begin_date": _days_ago(days)},
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}

    records = p.get("records") or []
    # 提炼核心字段
    items = []
    for r in records[:max_n]:
        items.append({
            "title": (r.get("title") or "")[:100],
            "publish_date": (r.get("publishDate") or "")[:10],
            "org": r.get("orgSName") or r.get("orgName"),
            "rating": r.get("emRatingName"),
            "rating_change": RATING_CHANGE_MAP.get(r.get("ratingChange"), str(r.get("ratingChange"))),
            "eps_this_year": _safe_float(r.get("predictThisYearEps")),
            "eps_next_year": _safe_float(r.get("predictNextYearEps")),
            "eps_next2_year": _safe_float(r.get("predictNextTwoYearEps")),
            "pe_this_year": _safe_float(r.get("predictThisYearPe")),
            "pe_next_year": _safe_float(r.get("predictNextYearPe")),
            "pe_next2_year": _safe_float(r.get("predictNextTwoYearPe")),
            "industry": r.get("indvInduName"),
        })
    return {
        "ok": True,
        "code": bare,
        "total": p.get("total"),
        "returned": len(items),
        "days": days,
        "items": items,
    }


def _safe_float(v) -> float | None:
    try:
        if v in (None, "", "0", "0.0"):
            return None
        return round(float(v), 2)
    except Exception:  # noqa: BLE001
        return None


def _days_ago(n: int) -> str:
    import time
    return time.strftime("%Y-%m-%d", time.localtime(time.time() - n * 86400))


# A 股持仓个股
RESEARCH_TARGETS = [
    ("000426", "兴业银锡"),
]


def fetch_holdings_research(days: int = 14) -> list[dict]:
    out = []
    for code, name in RESEARCH_TARGETS:
        r = get_recent_reports(code, days=days, max_n=8)
        r["name"] = name
        out.append(r)
    return out


if __name__ == "__main__":
    import json as _json
    if len(sys.argv) < 2:
        print("Usage: aspd_research_tracker.py holdings | <code>")
        sys.exit(0)
    if sys.argv[1] == "holdings":
        for r in fetch_holdings_research():
            print(_json.dumps(r, ensure_ascii=False, indent=2, default=str)[:2500])
        sys.exit(0)
    code = sys.argv[1]
    print(_json.dumps(get_recent_reports(code), ensure_ascii=False, indent=2, default=str)[:3000])
