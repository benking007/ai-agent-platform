#!/usr/bin/env python3
"""H6：侧栏会话列表 running 转圈 / done 勾选。"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import jwt
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
BASE = "https://myfund.work"
from _jwt_secret import require_jwt_secret

JWT_SECRET = require_jwt_secret()
SHOT_RUNNING = ROOT / "h6_running.png"
SHOT_DONE = ROOT / "h6_done.png"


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


def check_sessions_api(token: str) -> bool:
    req = Request(
        f"{BASE}/api/chat/sessions",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urlopen(req, timeout=20) as resp:
            items = json.loads(resp.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        return _ok("a GET /api/chat/sessions 含 status", False, str(exc))
    if not isinstance(items, list) or not items:
        return _ok("a GET /api/chat/sessions 含 status", False, f"empty_or_bad={type(items).__name__}")
    missing = [x.get("id") for x in items if "status" not in x]
    sample = {k: items[0].get(k) for k in ("id", "title", "status")}
    return _ok(
        "a GET /api/chat/sessions 含 status",
        len(missing) == 0,
        f"n={len(items)} missing={missing[:5]} sample={sample}",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-only", action="store_true")
    args = parser.parse_args()

    token = _token()
    results: dict[str, bool] = {}
    results["a_api_status"] = check_sessions_api(token)
    if args.api_only:
        print("===== summary =====", flush=True)
        print(json.dumps({"results": results}, ensure_ascii=False, indent=2))
        return 0 if all(results.values()) else 1

    user = {
        "id": 3,
        "username": "atester",
        "display_name": "atester",
        "role": "admin",
        "balance": 0,
        "preferences": {"theme": "light", "language": "zh", "agent_persona": ""},
    }
    page_errors: list[str] = []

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
            page.screenshot(path=str(ROOT / "h6_debug.png"), full_page=True)
            print(f"debug url={page.url} shot={ROOT / 'h6_debug.png'}", flush=True)
            raise

        page.fill(".command-bar-input", "分析下白银短线")
        page.click(".command-send")
        page.wait_for_url("**/chat?session=*", timeout=45000)
        session_id = page.url.split("session=")[-1].split("&")[0]
        row = page.locator(f'[data-session-id="{session_id}"]')

        try:
            row.locator(".sidebar-dot.is-running").wait_for(timeout=20000)
            running_ok = True
        except PlaywrightTimeout:
            running_ok = row.locator(".sidebar-dot.is-running").count() > 0
        page.screenshot(path=str(SHOT_RUNNING), full_page=True)
        results["b_running_spinner"] = _ok(
            "b 该会话行出现转圈",
            running_ok,
            f"session={session_id} status={row.get_attribute('data-session-status')} shot={SHOT_RUNNING}",
        )

        try:
            row.locator(".sidebar-dot.is-done").wait_for(timeout=240000)
            done_ok = True
        except PlaywrightTimeout:
            done_ok = row.locator(".sidebar-dot.is-done").count() > 0
        page.screenshot(path=str(SHOT_DONE), full_page=True)
        results["c_done_check"] = _ok(
            "c 该会话行完成后变勾选",
            done_ok,
            f"session={session_id} status={row.get_attribute('data-session-status')} shot={SHOT_DONE}",
        )

        results["d_no_pageerror"] = _ok(
            "d 无未捕获异常",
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
