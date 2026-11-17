# -*- coding: utf-8 -*-
"""H4 冒烟：ask_user/todo 单测 + 真实链路 + 前端构建 + 浏览器截图 + 回归。"""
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
WEB = ROOT.parent.parent / "apps" / "myfund-web"
PREVIEW = ROOT / "scripts" / "h4_preview.html"
SHOT = ROOT / "scripts" / "h4_browser.png"
CHROME = Path("/root/.cache/ms-playwright/chromium-1217/chrome-linux64/chrome")
LIVE_Q = "帮我建一个监控任务，当茅台跌破1000提醒我"


def _ok(name: str, ok: bool, evidence: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {evidence}", flush=True)
    return ok


def _py() -> str:
    venv = ROOT / ".venv" / "bin" / "python"
    return str(venv) if venv.is_file() else sys.executable


def run_unit() -> bool:
    print("===== 1) H4 unit =====", flush=True)
    proc = subprocess.run(
        [_py(), "-m", "unittest", "tests.test_h4_experience", "-q"],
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
    return _ok("unit H4", proc.returncode == 0, tail)


async def _live_ask() -> dict:
    from app.agent_runtime import run_agent
    from app.chat import extract_ask_user, strip_display_json
    from app.llm import close_http_client

    events = []

    def on_event(ev) -> None:
        events.append(ev)

    t0 = time.time()
    try:
        result = await run_agent("flash", LIVE_Q, role="invest", on_event=on_event)
    finally:
        await close_http_client()
    ask = extract_ask_user(result.answer or "")
    todo = [e for e in events if getattr(e, "kind", "") == "todo"]
    return {
        "question": LIVE_Q,
        "elapsed_sec": round(time.time() - t0, 1),
        "error": result.error,
        "answer_head": (result.answer or "")[:400],
        "display_has_json": '{"ask_user"' in (strip_display_json(result.answer or "")),
        "ask_user": ask,
        "todo_count": len(todo),
        "todo_items": (todo[0].items if todo else None),
        "event_kinds": [getattr(e, "kind", "") for e in events],
    }


def run_live() -> dict:
    print("===== 2) live ask_user + todo =====", flush=True)
    try:
        data = asyncio.run(_live_ask())
    except Exception as exc:
        data = {"error": str(exc), "ask_user": None, "todo_count": 0}
    print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)
    ok = _ok(
        "live 缺参监控",
        bool(data.get("ask_user") and data["ask_user"].get("question"))
        and not data.get("display_has_json")
        and not data.get("error"),
        f"ask={bool(data.get('ask_user'))} todo={data.get('todo_count')} {data.get('elapsed_sec')}s",
    )
    return {"data": data, "ok": ok}


def run_web_build() -> bool:
    print("===== 3) npm run build =====", flush=True)
    proc = subprocess.run(
        ["npm", "run", "build"],
        cwd=str(WEB),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        print(out[-2500:])
    tail = out.strip().splitlines()[-1] if out.strip() else ""
    return _ok("npm run build", proc.returncode == 0, tail)


def run_browser() -> dict:
    print("===== 4) browser screenshot =====", flush=True)
    if not CHROME.is_file() or not PREVIEW.is_file():
        return {"ok": _ok("browser", False, f"chrome={CHROME.is_file()} preview={PREVIEW.is_file()}")}
    if SHOT.exists():
        SHOT.unlink()
    proc = subprocess.run(
        [
            str(CHROME),
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            "--window-size=720,900",
            f"--screenshot={SHOT}",
            PREVIEW.as_uri(),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    html = PREVIEW.read_text(encoding="utf-8")
    has_marks = 'data-testid="ask-user-card"' in html and 'data-testid="todo-plan"' in html
    ok = SHOT.is_file() and SHOT.stat().st_size > 1000 and has_marks and proc.returncode == 0
    return {
        "ok": _ok("browser ask_user+todo", ok, f"shot={SHOT} bytes={SHOT.stat().st_size if SHOT.is_file() else 0}"),
        "path": str(SHOT) if SHOT.is_file() else "",
        "bytes": SHOT.stat().st_size if SHOT.is_file() else 0,
    }


def run_regression() -> bool:
    print("===== 5) run_tests.sh =====", flush=True)
    proc = subprocess.run(
        ["bash", str(ROOT / "run_tests.sh")],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    print(out[-2500:], flush=True)
    tail = out.strip().splitlines()[-1] if out.strip() else ""
    return _ok("run_tests.sh", proc.returncode == 0, tail)


def main() -> int:
    os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
    os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")
    unit_ok = run_unit()
    live = run_live()
    web_ok = run_web_build()
    browser = run_browser()
    regress_ok = run_regression()
    summary = {
        "unit": unit_ok,
        "live_ask_user": bool((live.get("data") or {}).get("ask_user")),
        "live_todo": (live.get("data") or {}).get("todo_count"),
        "live_ok": live.get("ok"),
        "npm_build": web_ok,
        "browser": browser.get("ok"),
        "browser_shot": browser.get("path"),
        "regression": regress_ok,
    }
    print("===== summary =====", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if unit_ok and web_ok and browser.get("ok") and regress_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
