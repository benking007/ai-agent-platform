# -*- coding: utf-8 -*-
"""P2a 冒烟：真实调用 5 个代表性工具，确认返回数据而非错误文本。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_tools import invoke_tool  # noqa: E402

CASES = [
    ("quote_a_realtime", {"symbol": "600519"}),
    ("quote_hk_realtime", {"symbol": "00700"}),
    ("web_quote", {"symbol": "00700", "market": "HK"}),
    ("kline_a_daily", {"symbol": "600519", "limit": 20}),
    ("fina_indicator", {"symbol": "600519", "limit": 2}),
]

_ERR_PREFIX = (
    "缺少",
    "未知工具",
    "工具执行失败",
    "TODO:",
    "参数错误",
    "查询失败",
    "fin-data 上游",
    "K 线无数据",
)


def _ok(text: str) -> bool:
    if not text or not text.strip():
        return False
    head = text.lstrip()
    if any(head.startswith(p) for p in _ERR_PREFIX):
        return False
    try:
        payload = json.loads(text) if head.startswith("{") or head.startswith("[") else None
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict):
        for key in ("items", "rows", "records", "data", "price", "last", "count"):
            val = payload.get(key)
            if val not in (None, "", [], {}):
                return True
        # web_quote 常见扁平字段
        if payload.get("success") or payload.get("trailing_pe") or payload.get("name"):
            return True
    return len(text) > 40 and "{" in text


async def main() -> int:
    failed = []
    for name, args in CASES:
        print(f"===== {name} {args} =====")
        text = await invoke_tool(name, args)
        preview = text if len(text) <= 700 else text[:700] + "…"
        print(preview)
        print()
        if not _ok(text):
            failed.append((name, text[:200]))
    if failed:
        print("FAIL:", failed)
        return 1
    print(f"OK {len(CASES)}/{len(CASES)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
