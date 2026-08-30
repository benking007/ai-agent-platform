#!/usr/bin/env python3
"""Playwright：澄清卡 session_id / proposal 卡 / 自定义创建 building→active。"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
BASE = "https://myfund.work"
from _jwt_secret import require_jwt_secret

JWT_SECRET = require_jwt_secret()
SHOT_ASK = ROOT / "fix_chain_ask.png"
SHOT_PROPOSAL = ROOT / "fix_chain_proposal.png"
SHOT_ACTIVE = ROOT / "fix_chain_active.png"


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


def _session_from_url(page) -> str:
    return page.evaluate("() => new URL(location.href).searchParams.get('session') || ''")


def main() -> int:
    token = _token()
    results: dict[str, bool] = {}
    page_errors: list[str] = []
    chat_posts: list[dict] = []
    user = {
        "id": 3,
        "username": "atester",
        "display_name": "atester",
        "role": "admin",
        "balance": 0,
        "preferences": {"theme": "light", "language": "zh", "agent_persona": ""},
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.add_init_script(
            "localStorage.setItem('myfund_token', %s); localStorage.setItem('myfund_user', %s);"
            % (json.dumps(token), json.dumps(json.dumps(user, ensure_ascii=False)))
        )

        def _on_request(req):
            if req.method == "POST" and "/api/chat" in req.url and "/jobs" not in req.url:
                try:
                    chat_posts.append(req.post_data_json or {})
                except Exception:
                    chat_posts.append({"_raw": req.post_data})

        page.on("request", _on_request)

        # --- a. 澄清卡回传保持原会话 ---
        page.goto(f"{BASE}/chat", wait_until="domcontentloaded")
        page.wait_for_timeout(800)
        box = page.locator(".command-bar-input, [data-editable='1']").first
        box.click()
        trigger = (
            "帮我创建一个每天监控黄金价格的自动化任务。"
            "先用 ask_user 选项问我确认监控频率（每日/每周），不要直接出结论。"
        )
        box.fill(trigger)
        box.press("Enter")

        ask = page.locator('[data-testid="ask-user-card"]')
        try:
            ask.first.wait_for(state="visible", timeout=180_000)
            before = _session_from_url(page)
            page.screenshot(path=str(SHOT_ASK), full_page=True)
            choice = ask.first.locator(".ask-card-choice").first
            if choice.count() == 0:
                custom = ask.first.locator("input[type='text']")
                custom.fill("每日")
                ask.first.locator("button[type='submit']").click()
                clicked = "custom:每日"
            else:
                label = choice.inner_text().strip()
                choice.click()
                clicked = label
            page.wait_for_timeout(1500)
            after = _session_from_url(page)
            same = bool(before) and before == after
            reply_post = next(
                (p for p in reversed(chat_posts) if p.get("ask_user_answer")),
                {},
            )
            sid_in_post = reply_post.get("session_id")
            results["ask_same_session"] = _ok(
                "a.ask_same_session",
                same and sid_in_post is not None and str(sid_in_post) == str(before),
                f"url {before}->{after} post.session_id={sid_in_post} clicked={clicked!r}",
            )
            page.get_by_text(clicked, exact=False).first.wait_for(timeout=30_000)
            results["ask_reply_appended"] = _ok(
                "a.ask_reply_appended", True, f"原会话追加回传 {clicked!r}"
            )
        except PlaywrightTimeout:
            page.screenshot(path=str(SHOT_ASK), full_page=True)
            results["ask_same_session"] = _ok(
                "a.ask_same_session", False, "180s 内未出现 ask-user-card"
            )
            results["ask_reply_appended"] = _ok("a.ask_reply_appended", False, "无澄清卡可点")

        # --- b. proposal 卡（真正的任务提案，不是 ask-card）---
        try:
            page.locator('[data-testid="proposal-card"]').first.wait_for(timeout=180_000)
            page.screenshot(path=str(SHOT_PROPOSAL), full_page=True)
            results["proposal_card"] = _ok("b.proposal_card", True, str(SHOT_PROPOSAL))
        except PlaywrightTimeout:
            has_json = page.get_by_text('{"proposal"').count() > 0
            page.screenshot(path=str(SHOT_PROPOSAL), full_page=True)
            results["proposal_card"] = _ok(
                "b.proposal_card",
                has_json,
                f"timeout; json_in_dom={has_json} shot={SHOT_PROPOSAL}",
            )

        # --- c. 自动化页自定义创建 ---
        page.goto(f"{BASE}/automations", wait_until="domcontentloaded")
        page.wait_for_timeout(800)
        page.get_by_role("button", name="新建自动化").first.click()
        page.locator(".auto-create-pick-card").filter(has_text="自定义创建").click()
        name = f"PW验证-{datetime.now().strftime('%H%M%S')}"
        page.locator("#acw-name").fill(name)
        page.locator("#acw-desc").fill("Playwright 验证自定义创建 building→active")
        page.get_by_role("button", name="立即创建").click()
        page.wait_for_timeout(1500)

        def _api(path: str):
            req = urllib.request.Request(
                f"http://127.0.0.1:8010{path}",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode())

        reached_active = False
        prompt_len = 0
        status = ""
        for _ in range(40):
            items = _api("/api/automations")
            row = next((x for x in items if x.get("name") == name), None)
            if row:
                status = row.get("status") or ""
                prompt_len = len(row.get("prompt") or "")
                if status == "active" and prompt_len > 0:
                    reached_active = True
                    break
                if status == "failed":
                    break
            time.sleep(3)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(800)
        page.screenshot(path=str(SHOT_ACTIVE), full_page=True)
        results["custom_create_active"] = _ok(
            "c.custom_create_active",
            reached_active,
            f"name={name} status={status} prompt_len={prompt_len} shot={SHOT_ACTIVE}",
        )

        browser.close()

    results["no_pageerror"] = _ok("pageerror", not page_errors, "; ".join(page_errors[:3]))
    failed = [k for k, v in results.items() if not v]
    print("----", flush=True)
    print("shots:", SHOT_ASK, SHOT_PROPOSAL, SHOT_ACTIVE, flush=True)
    print("failed:", failed, flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
