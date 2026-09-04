# -*- coding: utf-8 -*-
"""P5 冒烟：分析框架工具 + 真实 invest 链路「帮我分析股票600570」。"""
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

from app.agent_prompts import resolve_system_prompt  # noqa: E402
from app.agent_runtime import run_agent  # noqa: E402
from app.agent_tools import GUIDE_MAX_CHARS, invoke_tool  # noqa: E402
from app.guides_files import GUIDES, GUIDES_DIR  # noqa: E402

PROMPT = "帮我分析股票600570"
GUIDE_TITLES = {
    "fund": "公募基金分析框架",
    "stock": "个股分析框架",
    "gold": "黄金/贵金属分析框架",
    "bond": "债券/利率分析框架",
    "macro": "宏观/经济分析框架",
}
STOCK_SECTIONS = (
    "数据基准日",
    "核心结论",
    "风格",
)


async def smoke_unit() -> int:
    print("===== 1) load_analysis_guide 五种 guide + 非法 guide =====", flush=True)
    ok = True
    for guide, title in GUIDE_TITLES.items():
        text = await invoke_tool("load_analysis_guide", {"guide": guide})
        expected = (GUIDES_DIR / GUIDES[guide]).read_text(encoding="utf-8")
        if title not in text:
            print(f"FAIL: {guide} 缺少标题 {title!r}")
            ok = False
        elif not text.startswith(expected[:80]):
            print(f"FAIL: {guide} 未返回对应文件全文前缀")
            ok = False
        elif len(text) > GUIDE_MAX_CHARS:
            print(f"FAIL: {guide} 超过 {GUIDE_MAX_CHARS}")
            ok = False
        else:
            print(f"OK {guide} chars={len(text)} file={GUIDES[guide]}")
    bad = await invoke_tool("load_analysis_guide", {"guide": "crypto"})
    if "guide 必须是" not in bad:
        print(f"FAIL: 非法 guide 未返回友好错误: {bad!r}")
        ok = False
    else:
        print(f"OK invalid guide: {bad}")
    return 0 if ok else 1


def smoke_prompt() -> int:
    print("===== 2) resolve_system_prompt 不含旧 MCP 工具名 =====", flush=True)
    prompt = resolve_system_prompt("invest")
    hits = []
    for token in ("mcp_fin_", "mcp_guides_load_analysis_guide", "search_memos"):
        if token in prompt:
            hits.append(token)
    if hits:
        print(f"FAIL: system prompt 仍含 {hits}")
        return 1
    if "load_analysis_guide" not in prompt:
        print("FAIL: system prompt 缺少 load_analysis_guide")
        return 1
    print(f"OK prompt chars={len(prompt)} no legacy mcp_fin_ names")
    return 0


def _dump_events(events) -> list[dict]:
    return [e.as_dict() for e in events]


async def smoke_real() -> int:
    print("===== 3) run_agent pro / invest 帮我分析股票600570 =====", flush=True)
    result = await run_agent("pro", PROMPT, role="invest")
    events = _dump_events(result.events)
    payload = {
        "answer_head": (result.answer or "")[:600],
        "finish_reason": result.finish_reason,
        "error": result.error,
        "tool_calls": result.tool_calls,
        "usage": result.usage,
        "events": [
            {
                "kind": e.get("kind"),
                "label": e.get("label"),
                "icon": e.get("icon"),
                "text": (e.get("text") or "")[:80],
            }
            for e in events
        ],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    ok = True
    if result.error:
        print("FAIL: error=", result.error)
        ok = False
    if not (result.answer or "").strip():
        print("FAIL: answer 为空")
        ok = False
    guide_hit = any(
        (e.get("kind") == "tool" and e.get("label") == "load_analysis_guide")
        or (isinstance(name, str) and name == "load_analysis_guide")
        for e, name in zip(events, result.tool_calls or [])
    ) or any(e.get("kind") == "tool" and e.get("label") == "load_analysis_guide" for e in events)
    if not guide_hit:
        print("FAIL: 事件中无 tool label=load_analysis_guide")
        ok = False
    else:
        print("OK event load_analysis_guide")
    answer = result.answer or ""
    missing = [sec for sec in STOCK_SECTIONS if sec not in answer]
    if missing:
        print(f"FAIL: answer 缺少 STOCK_ANALYSIS_GUIDE 结构段落 {missing}")
        ok = False
    else:
        print("OK answer 含 数据基准日 / 核心结论 / 风格")
    if ok:
        print("OK smoke real")
    return 0 if ok else 1


async def main() -> int:
    rc = await smoke_unit()
    rc |= smoke_prompt()
    rc |= await smoke_real()
    return rc


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
