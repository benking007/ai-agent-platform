# -*- coding: utf-8 -*-
"""H2 冒烟：编排单测 + 真实深度分析 vs 简单问价 + 回归。"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

DEEP_Q = "全面分析港股 00700 腾讯控股"
SIMPLE_Q = "帮我查一下腾讯控股最新价格"
SECTION_WORDS = ("公告", "研报", "资金", "一致预期", "南向")


def _ok(name: str, ok: bool, evidence: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {evidence}", flush=True)
    return ok


def _py() -> str:
    venv = ROOT / ".venv" / "bin" / "python"
    return str(venv) if venv.is_file() else sys.executable


def run_unit() -> bool:
    print("===== 1) H2 unit =====", flush=True)
    proc = subprocess.run(
        [_py(), "-m", "unittest", "tests.test_agent_orchestrator", "-q"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=90,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        print(out[-2000:])
    tail = out.strip().splitlines()[-1] if out.strip() else ""
    return _ok("unit H2", proc.returncode == 0, tail)


def _event_brief(events) -> list[dict]:
    out = []
    for ev in events or []:
        kind = getattr(ev, "kind", None) or (ev.get("kind") if isinstance(ev, dict) else "")
        label = getattr(ev, "label", None) or (ev.get("label") if isinstance(ev, dict) else "")
        text = getattr(ev, "text", None) or (ev.get("text") if isinstance(ev, dict) else "")
        out.append({"kind": kind, "label": label, "text": (text or "")[:160]})
    return out


def _count_sub(events) -> int:
    n = 0
    for ev in events or []:
        label = getattr(ev, "label", None) or (ev.get("label") if isinstance(ev, dict) else "")
        text = getattr(ev, "text", None) or (ev.get("text") if isinstance(ev, dict) else "")
        blob = f"{label or ''} {text or ''}"
        if "子研究" in blob:
            n += 1
    return n


async def _live_deep() -> dict:
    from app.agent_orchestrator import run_deep_research, should_deep_research

    triggered = should_deep_research(DEEP_Q)
    events = []

    def on_event(ev) -> None:
        events.append(ev)

    t0 = time.time()
    result = await run_deep_research(
        "pro",
        DEEP_Q,
        history=None,
        context=None,
        role="invest",
        on_event=on_event,
    )
    elapsed = time.time() - t0
    answer = result.answer or ""
    sections = [w for w in SECTION_WORDS if w in answer]
    return {
        "question": DEEP_Q,
        "triggered": triggered,
        "elapsed_sec": round(elapsed, 1),
        "usage": result.usage,
        "tool_calls": result.tool_calls,
        "finish_reason": result.finish_reason,
        "error": result.error,
        "sub_events": _count_sub(events),
        "sections": sections,
        "events": _event_brief(events),
        "answer": answer,
        "answer_head": answer[:800],
    }


async def _live_simple() -> dict:
    from app.agent_orchestrator import should_deep_research
    from app.agent_runtime import run_agent

    triggered = should_deep_research(SIMPLE_Q)
    events = []

    def on_event(ev) -> None:
        events.append(ev)

    t0 = time.time()
    result = await run_agent(
        "flash",
        SIMPLE_Q,
        role="invest",
        on_event=on_event,
    )
    elapsed = time.time() - t0
    return {
        "question": SIMPLE_Q,
        "triggered": triggered,
        "elapsed_sec": round(elapsed, 1),
        "usage": result.usage,
        "error": result.error,
        "sub_events": _count_sub(events),
        "events": _event_brief(events),
        "answer": result.answer or "",
        "answer_head": (result.answer or "")[:400],
    }


async def _live_both() -> tuple[dict, dict]:
    from app.llm import close_http_client

    try:
        deep = await _live_deep()
        simple = await _live_simple()
        return deep, simple
    finally:
        await close_http_client()


def run_live() -> dict:
    print("===== 2) live deep vs simple =====", flush=True)
    deep, simple = asyncio.run(_live_both())
    print(
        json.dumps(
            {
                "question": deep["question"],
                "triggered": deep["triggered"],
                "elapsed_sec": deep["elapsed_sec"],
                "usage": deep["usage"],
                "sub_events": deep["sub_events"],
                "sections": deep["sections"],
                "events": deep["events"],
                "answer_head": deep["answer_head"],
                "error": deep["error"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )
    deep_ok = (
        deep["triggered"]
        and not deep["error"]
        and bool(deep["answer"].strip())
        and deep["sub_events"] >= 2
        and len(deep["sections"]) >= 2
        and deep["elapsed_sec"] < 180
    )
    _ok(
        "deep 00700",
        deep_ok,
        f"sub={deep['sub_events']} sections={deep['sections']} {deep['elapsed_sec']}s",
    )

    print(
        json.dumps(
            {
                "question": simple["question"],
                "triggered": simple["triggered"],
                "elapsed_sec": simple["elapsed_sec"],
                "usage": simple["usage"],
                "sub_events": simple["sub_events"],
                "events": simple["events"],
                "answer_head": simple["answer_head"],
                "error": simple["error"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )
    simple_ok = (
        not simple["triggered"]
        and simple["sub_events"] == 0
        and not simple["error"]
        and bool(simple["answer"].strip())
    )
    _ok(
        "simple quote",
        simple_ok,
        f"triggered={simple['triggered']} sub={simple['sub_events']} {simple['elapsed_sec']}s",
    )
    return {"deep": deep, "simple": simple, "ok": bool(deep_ok and simple_ok)}


def run_regression() -> bool:
    print("===== 3) run_tests.sh =====", flush=True)
    proc = subprocess.run(
        ["bash", str(ROOT / "run_tests.sh")],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    print(out[-2500:], flush=True)
    tail = out.strip().splitlines()[-1] if out.strip() else ""
    return _ok("run_tests.sh", proc.returncode == 0, tail)


def main() -> int:
    unit_ok = run_unit()
    live = run_live()
    regress_ok = run_regression()
    print("===== summary =====", flush=True)
    print(
        json.dumps(
            {
                "unit": unit_ok,
                "live_ok": live.get("ok"),
                "deep_elapsed": (live.get("deep") or {}).get("elapsed_sec"),
                "deep_sub_events": (live.get("deep") or {}).get("sub_events"),
                "simple_triggered": (live.get("simple") or {}).get("triggered"),
                "regression": regress_ok,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if unit_ok and live.get("ok") and regress_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
