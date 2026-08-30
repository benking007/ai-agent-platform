#!/usr/bin/env python3
"""H5：切走再切回 running session 后恢复 job 轮询。"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
BASE = "https://myfund.work"
from _jwt_secret import require_jwt_secret

JWT_SECRET = require_jwt_secret()
SHOT_RUNNING = ROOT / "h5_resume_running.png"
SHOT_DONE = ROOT / "h5_history_done.png"


def _token() -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": "3",
            "username": "atester",
            "iat": now,
            "exp": now + timedelta(days=7),
        },
        JWT_SECRET,
        algorithm="HS256",
    )


def _ok(name: str, ok: bool, evidence: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {evidence}", flush=True)
    return ok


def main() -> int:
    token = _token()
    user = {
        "id": 3,
        "username": "atester",
        "display_name": "atester",
        "role": "admin",
        "balance": 0,
        "preferences": {"theme": "light", "language": "zh", "agent_persona": ""},
    }
    page_errors: list[str] = []
    results: dict[str, bool] = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.add_init_script(
            "localStorage.setItem('myfund_token', %s); localStorage.setItem('myfund_user', %s);"
            % (json.dumps(token), json.dumps(json.dumps(user, ensure_ascii=False)))
        )
        page.goto(f"{BASE}/chat", wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_selector(".command-bar-input, [data-editable='1']", timeout=20000)
        except PlaywrightTimeout:
            page.screenshot(path=str(ROOT / "h5_debug.png"), full_page=True)
            print(f"debug url={page.url} shot={ROOT / 'h5_debug.png'}", flush=True)
            raise

        page.fill(".command-bar-input", "分析下白银")
        page.click(".command-send")
        page.wait_for_url("**/chat?session=*", timeout=45000)
        session_a = page.url.split("session=")[-1].split("&")[0]
        page.wait_for_selector("text=分析中", timeout=15000)

        # 立刻切到新会话 B，再切回 A
        page.goto(f"{BASE}/chat", wait_until="domcontentloaded")
        page.wait_for_selector(".command-bar-input", timeout=15000)
        page.goto(f"{BASE}/chat?session={session_a}", wait_until="domcontentloaded")

        try:
            page.wait_for_selector("text=分析中", timeout=20000)
            diagnosing = True
        except PlaywrightTimeout:
            diagnosing = page.locator(".msg-assistant .msg-body").count() > 0
        page.screenshot(path=str(SHOT_RUNNING), full_page=True)
        results["a_resume_status"] = _ok(
            "a 切回后分析中或已出回答",
            diagnosing or page.locator(".msg-assistant").count() > 0,
            f"session={session_a} shot={SHOT_RUNNING}",
        )

        try:
            page.wait_for_selector(".msg-assistant .msg-body", timeout=240000)
            page.wait_for_function(
                """() => !document.body.innerText.includes('推理 · 分析中')""",
                timeout=240000,
            )
            body = page.inner_text(".chat-messages")
            has_answer = len(body.strip()) > 20 and "分析下白银" in body
            results["a_final_answer"] = _ok("a 最终回答渲染", has_answer, f"chars={len(body)}")
        except PlaywrightTimeout:
            results["a_final_answer"] = _ok("a 最终回答渲染", False, "timeout waiting assistant")

        # b: 完成后切走再切回
        page.goto(f"{BASE}/chat", wait_until="domcontentloaded")
        page.goto(f"{BASE}/chat?session={session_a}", wait_until="domcontentloaded")
        try:
            page.wait_for_selector(".msg-assistant .msg-body", timeout=20000)
            empty = page.locator(".empty-state").count()
            diagnosing_again = "推理 · 分析中" in page.inner_text("body")
            hist = page.inner_text(".chat-messages")
            ok_b = empty == 0 and "分析下白银" in hist and len(hist) > 40
            results["b_history"] = _ok(
                "b 完成后切回直接显示历史",
                ok_b,
                f"empty={empty} diagnosing={diagnosing_again} chars={len(hist)}",
            )
        except PlaywrightTimeout:
            results["b_history"] = _ok("b 完成后切回直接显示历史", False, "blank / no assistant")
        page.screenshot(path=str(SHOT_DONE), full_page=True)

        results["c_no_pageerror"] = _ok(
            "c 无未捕获异常",
            len(page_errors) == 0,
            json.dumps(page_errors, ensure_ascii=False) if page_errors else "none",
        )
        browser.close()

    summary = {
        "results": results,
        "shots": [str(SHOT_RUNNING), str(SHOT_DONE)],
        "page_errors": page_errors,
    }
    print("===== summary =====", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
