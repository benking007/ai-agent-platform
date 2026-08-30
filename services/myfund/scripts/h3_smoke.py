# -*- coding: utf-8 -*-
"""H3 冒烟：skill/透传/web 单测 + 真实调用 + skill 路由链路 + 回归。"""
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

NEWS_URL = "https://news.ycombinator.com/"
ROUTE_Q = "看看600519怎么样"


def _ok(name: str, ok: bool, evidence: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {evidence}", flush=True)
    return ok


def _py() -> str:
    venv = ROOT / ".venv" / "bin" / "python"
    return str(venv) if venv.is_file() else sys.executable


def run_unit() -> bool:
    print("===== 1) H3 unit =====", flush=True)
    proc = subprocess.run(
        [
            _py(),
            "-m",
            "unittest",
            "tests.test_h3_skills",
            "tests.test_agent_tools",
            "-q",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        print(out[-2500:])
    tail = out.strip().splitlines()[-1] if out.strip() else ""
    return _ok("unit H3", proc.returncode == 0, tail)


def _event_brief(events) -> list[dict]:
    out = []
    for ev in events or []:
        kind = getattr(ev, "kind", None) or (ev.get("kind") if isinstance(ev, dict) else "")
        label = getattr(ev, "label", None) or (ev.get("label") if isinstance(ev, dict) else "")
        text = getattr(ev, "text", None) or (ev.get("text") if isinstance(ev, dict) else "")
        out.append({"kind": kind, "label": label, "text": (text or "")[:160]})
    return out


async def _live_tools() -> dict:
    from app.agent_tools import invoke_tool
    from app.llm import close_http_client
    from app.proxy import close_http_client as close_proxy

    out: dict = {}
    try:
        listed = await invoke_tool("list_skills", {})
        payload = json.loads(listed)
        names = [s.get("name") for s in payload.get("skills") or []]
        fin = [n for n in names if isinstance(n, str) and n.startswith("fin-data-")]
        out["list_skills"] = {
            "count": payload.get("count"),
            "fin_data_count": len(fin),
            "head": names[:8],
        }

        dossier = await invoke_tool("read_skill", {"name": "fin-data-dossier"})
        out["read_skill"] = {
            "chars": len(dossier),
            "has_title": "fin-data-dossier" in dossier,
            "has_endpoint": "stock-dossier" in dossier,
            "head": dossier[:240],
        }

        query = await invoke_tool(
            "fin_data_query",
            {
                "path": "/api/v1/composite/stock-dossier",
                "params": '{"code":"600519"}',
            },
        )
        out["fin_data_query"] = {
            "chars": len(query),
            "looks_error": query.startswith(("参数错误", "查询失败", "fin-data", "工具执行")),
            "snippet": query[:500],
        }

        search = await invoke_tool("web_search", {"query": "腾讯控股 最新财报"})
        hits = [ln for ln in search.splitlines() if ln.strip().startswith(tuple("12345"))]
        out["web_search"] = {
            "chars": len(search),
            "hits": len(hits),
            "looks_error": search.startswith(("搜索失败", "未找到")),
            "text": search[:800],
        }

        fetched = await invoke_tool("web_fetch", {"url": NEWS_URL})
        out["web_fetch"] = {
            "url": NEWS_URL,
            "chars": len(fetched),
            "looks_error": fetched.startswith(("抓取失败", "参数错误")),
            "snippet": fetched[:400],
        }
        return out
    finally:
        await close_proxy()
        await close_http_client()


async def _live_route() -> dict:
    from app.agent_runtime import run_agent
    from app.llm import close_http_client
    from app.proxy import close_http_client as close_proxy

    events = []

    def on_event(ev) -> None:
        events.append(ev)

    t0 = time.time()
    try:
        result = await run_agent(
            "pro",
            ROUTE_Q,
            role="invest",
            on_event=on_event,
        )
    finally:
        await close_proxy()
        await close_http_client()
    tools = list(result.tool_calls or [])
    hit = any(n in {"read_skill", "list_skills"} for n in tools)
    return {
        "question": ROUTE_Q,
        "elapsed_sec": round(time.time() - t0, 1),
        "usage": result.usage,
        "tool_calls": tools,
        "skill_routed": hit,
        "error": result.error,
        "events": _event_brief(events),
        "answer_head": (result.answer or "")[:600],
    }


def run_live_tools() -> dict:
    print("===== 2) live tools =====", flush=True)
    data = asyncio.run(_live_tools())
    print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)
    ls = data.get("list_skills") or {}
    rs = data.get("read_skill") or {}
    fq = data.get("fin_data_query") or {}
    ws = data.get("web_search") or {}
    wf = data.get("web_fetch") or {}
    ok = (
        _ok("list_skills ≥80", int(ls.get("fin_data_count") or 0) >= 80, str(ls.get("fin_data_count")))
        and _ok("read_skill dossier", bool(rs.get("has_title") and rs.get("has_endpoint")), f"{rs.get('chars')} chars")
        and _ok("fin_data_query 600519", not fq.get("looks_error") and bool(fq.get("snippet")), f"{fq.get('chars')} chars")
        and _ok("web_search ≥3", int(ws.get("hits") or 0) >= 3 and not ws.get("looks_error"), f"hits={ws.get('hits')}")
        and _ok("web_fetch news", not wf.get("looks_error") and int(wf.get("chars") or 0) > 40, f"{wf.get('chars')} chars")
    )
    return {"data": data, "ok": ok}


def run_live_route() -> dict:
    print("===== 3) live skill route =====", flush=True)
    data = asyncio.run(_live_route())
    print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)
    ok = _ok(
        "skill 路由",
        bool(data.get("skill_routed")) and not data.get("error"),
        f"tools={data.get('tool_calls')} {data.get('elapsed_sec')}s",
    )
    return {"data": data, "ok": ok}


def run_regression() -> bool:
    print("===== 4) run_tests.sh =====", flush=True)
    proc = subprocess.run(
        ["bash", str(ROOT / "run_tests.sh")],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    print(out[-2500:], flush=True)
    tail = out.strip().splitlines()[-1] if out.strip() else ""
    return _ok("run_tests.sh", proc.returncode == 0, tail)


def main() -> int:
    unit_ok = run_unit()
    tools = run_live_tools()
    route = run_live_route()
    regress_ok = run_regression()
    print("===== summary =====", flush=True)
    print(
        json.dumps(
            {
                "unit": unit_ok,
                "live_tools": tools.get("ok"),
                "list_skills_fin": (tools.get("data") or {}).get("list_skills", {}).get("fin_data_count"),
                "web_search_hits": (tools.get("data") or {}).get("web_search", {}).get("hits"),
                "skill_routed": (route.get("data") or {}).get("skill_routed"),
                "route_tools": (route.get("data") or {}).get("tool_calls"),
                "regression": regress_ok,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if unit_ok and tools.get("ok") and route.get("ok") and regress_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
