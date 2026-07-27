"""hk_eps_forecast — 港股一致预期 EPS / 前向 PE（走 iFind）

iFind 的 global_stock_financial 能拿港股 + 美股一致预期数据，
我们做一个针对持仓港股的封装。

iFind 配额：每只 1 次/查询，缓存 7 天。
"""
from __future__ import annotations
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ifind_helpers import ifind_call, extract_text  # noqa: E402


# 持仓 + 观察池港股（user iFind 付费 → 全覆盖）
HK_TARGETS = [
    # 持仓
    ("00700", "腾讯控股"),
    ("02722", "重庆机电"),
    # 观察池
    ("00285", "比亚迪电子"),
    ("01357", "美图"),
    ("03396", "联想控股"),
    ("01907", "中国旭阳"),
    ("01347", "华虹半导体"),
    ("00981", "中芯国际"),
]


def get_hk_eps_forecast(code: str, name: str) -> dict:
    """走 iFind 拿单只港股的一致预期 EPS / ROE / 净利润增速。

    Returns:
        {ok, code, name, text}  text 是 iFind 返回的 markdown table
    """
    q = f"{name}{code} 2026 2027 一致预期 EPS 净利润同比增速 ROE 净利润预测"
    r = ifind_call("global_stock", "global_stock_financial", {"query": q})
    if not r.get("ok"):
        return {"ok": False, "code": code, "name": name, "error": r.get("error")}
    text = extract_text(r)
    return {
        "ok": True,
        "code": code,
        "name": name,
        "text": (text or "")[:4000],
        "cached": r.get("cached", False),
        "elapsed_sec": r.get("elapsed_sec"),
    }


def fetch_holdings_hk_eps() -> list[dict]:
    return [get_hk_eps_forecast(c, n) for c, n in HK_TARGETS]


if __name__ == "__main__":
    import json as _json
    if len(sys.argv) > 1:
        code = sys.argv[1]
        name = sys.argv[2] if len(sys.argv) > 2 else "?"
        r = get_hk_eps_forecast(code, name)
    else:
        r = fetch_holdings_hk_eps()
    print(_json.dumps(r, ensure_ascii=False, indent=2, default=str)[:3500])
