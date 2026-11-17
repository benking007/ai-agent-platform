# -*- coding: utf-8 -*-
"""web_search 真实冒烟：SearXNG JSON + run_agent 走 web_search 工具。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_tools import WEB_SEARCH_MAX_CHARS, invoke_tool  # noqa: E402
from app.agent_runtime import run_agent  # noqa: E402

SEARCH_CASES = (
    ("茅台 最新公告", {"query": "茅台 最新公告", "category": "news", "time_range": "month"}),
    ("deepseek news", {"query": "deepseek news"}),
)
AGENT_PROMPT = "帮我搜索下今天黄金价格最新消息"


def _ok(name: str, ok: bool, evidence: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {evidence}", flush=True)
    return ok


def _has_url(text: str) -> bool:
    low = text.lower()
    return "http://" in low or "https://" in low


async def smoke_searxng() -> tuple[bool, list[dict]]:
    print("===== 1) invoke_tool web_search =====", flush=True)
    rows: list[dict] = []
    all_ok = True
    for label, args in SEARCH_CASES:
        text = await invoke_tool("web_search", args)
        row = {
            "query": label,
            "chars": len(text or ""),
            "has_url": _has_url(text or ""),
            "source": "searxng" if "来源: SearXNG" in (text or "") else (
                "ddg" if "DuckDuckGo" in (text or "") else "other"
            ),
            "looks_error": (text or "").startswith(("搜索失败", "未找到", "缺少")),
            "head": (text or "")[:600],
        }
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False, indent=2), flush=True)
        ok = (
            _ok(f"{label} ≤4000", row["chars"] <= WEB_SEARCH_MAX_CHARS, f"chars={row['chars']}")
            and _ok(f"{label} 含 url", row["has_url"], row["source"])
            and _ok(f"{label} 非错误", not row["looks_error"], (text or "")[:80])
        )
        all_ok = all_ok and ok
    return all_ok, rows


async def smoke_run_agent() -> tuple[bool, dict]:
    print("===== 2) run_agent web_search =====", flush=True)
    events: list[dict] = []

    def on_event(ev) -> None:
        events.append(ev.as_dict() if hasattr(ev, "as_dict") else ev)

    t0 = time.time()
    result = await run_agent("pro", AGENT_PROMPT, role="invest", on_event=on_event)
    tools = list(result.tool_calls or [])
    ev_kinds = [
        (e.get("kind") if isinstance(e, dict) else getattr(e, "kind", ""),
         e.get("label") if isinstance(e, dict) else getattr(e, "label", ""))
        for e in events
    ]
    has_ws_event = any(
        kind == "tool" and label == "web_search" for kind, label in ev_kinds
    )
    answer = (result.answer or "").strip()
    payload = {
        "prompt": AGENT_PROMPT,
        "elapsed_sec": round(time.time() - t0, 1),
        "tool_calls": tools,
        "has_web_search_event": has_ws_event,
        "event_kinds": ev_kinds,
        "error": result.error,
        "answer_chars": len(answer),
        "answer_head": answer[:800],
        "usage": result.usage,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
    ok = (
        _ok("web_search 事件", has_ws_event or "web_search" in tools, f"tools={tools}")
        and _ok("answer 有实质内容", len(answer) >= 40 and not result.error, f"chars={len(answer)}")
    )
    return ok, payload


async def main() -> int:
    from app.llm import close_http_client
    from app.proxy import close_http_client as close_proxy

    try:
        search_ok, _ = await smoke_searxng()
        agent_ok, _ = await smoke_run_agent()
    finally:
        await close_proxy()
        await close_http_client()
    print("===== summary =====", flush=True)
    print(
        json.dumps(
            {"searxng_search": search_ok, "run_agent": agent_ok},
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0 if search_ok and agent_ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
