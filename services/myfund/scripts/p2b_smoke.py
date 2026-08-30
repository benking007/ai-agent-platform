# -*- coding: utf-8 -*-
"""P2b 冒烟：真实跑一条 invest 问询 + 约束文件缺失 AgentError。"""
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

from app.agent_runtime import run_agent  # noqa: E402


PROMPT = "帮我查一下腾讯控股(00700)最新价格和市盈率，一句话回答"


def _dump_events(events) -> list[dict]:
    return [e.as_dict() for e in events]


async def smoke_real() -> int:
    print("===== smoke 1: run_agent pro / invest =====")
    result = await run_agent("pro", PROMPT, role="invest")
    payload = {
        "answer": result.answer,
        "finish_reason": result.finish_reason,
        "error": result.error,
        "tool_calls": result.tool_calls,
        "usage": result.usage,
        "events": _dump_events(result.events),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    ok = True
    if not (result.answer or "").strip():
        print("FAIL: answer 为空")
        ok = False
    if not any(e.kind == "tool" for e in result.events):
        print("FAIL: 没有 tool 事件")
        ok = False
    if not int((result.usage or {}).get("total_tokens") or 0):
        print("FAIL: usage.total_tokens 缺失或为 0")
        ok = False
    if result.error:
        print("FAIL: error=", result.error)
        ok = False
    # 终答应带真实数字（价格或 PE）
    if not any(ch.isdigit() for ch in (result.answer or "")):
        print("FAIL: answer 不含数字，可能未用到真实行情/PE")
        ok = False
    if ok:
        print("OK smoke 1")
    return 0 if ok else 1


async def smoke_missing_agents() -> int:
    print("===== smoke 2: role=nonexistent → 回退 invest =====")
    result = await run_agent("flash", "现在几点，一句话", role="nonexistent")
    if result.error:
        print(f"FAIL: {result.error}")
        return 1
    print(f"OK unknown role fallback invest answer={result.answer[:80]!r}")
    return 0


async def main() -> int:
    rc = await smoke_real()
    rc |= await smoke_missing_agents()
    return rc


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
