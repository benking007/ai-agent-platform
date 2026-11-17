#!/usr/bin/env python3
"""侧栏「管理」分组：默认收起、点击展开/收起、刷新保持。"""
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
SHOT_COLLAPSED = ROOT / "sidebar_admin_collapsed.png"
SHOT_EXPANDED = ROOT / "sidebar_admin_expanded.png"
ADMIN_HREFS = (
    "/templates",
    "/admin/models",
    "/admin/agents-files",
    "/admin/hard-rules",
    "/admin/index-files",
    "/admin/guides",
    "/admin/users",
)
BUSINESS_HREFS = ("/", "/watchlist", "/automations", "/artifacts", "/settings")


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


def _visible_count(page, hrefs) -> int:
    return sum(1 for href in hrefs if page.locator(f'.sidebar-nav a[href="{href}"]').count() > 0)


def main() -> int:
    token = _token()
    results: dict[str, bool] = {}
    page_errors: list[str] = []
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
        page.goto(f"{BASE}/chat", wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_selector('[data-testid="sidebar-admin-toggle"]', timeout=20000)
        except PlaywrightTimeout:
            page.screenshot(path=str(ROOT / "sidebar_admin_debug.png"), full_page=True)
            print(f"debug url={page.url} shot={ROOT / 'sidebar_admin_debug.png'}", flush=True)
            raise

        group = page.locator('[data-testid="sidebar-admin-group"]')
        toggle = page.locator('[data-testid="sidebar-admin-toggle"]')
        results["default_collapsed"] = _ok(
            "默认收起",
            group.get_attribute("data-admin-open") == "0"
            and toggle.get_attribute("aria-expanded") == "false"
            and _visible_count(page, ADMIN_HREFS) == 0,
            f"open={group.get_attribute('data-admin-open')} admin_links={_visible_count(page, ADMIN_HREFS)}",
        )
        results["business_visible"] = _ok(
            "业务/通知入口仍在",
            _visible_count(page, BUSINESS_HREFS) == len(BUSINESS_HREFS),
            f"count={_visible_count(page, BUSINESS_HREFS)}",
        )
        page.screenshot(path=str(SHOT_COLLAPSED), full_page=False)

        toggle.click()
        page.wait_for_selector("#sidebar-admin-items", timeout=5000)
        results["expand_shows_seven"] = _ok(
            "点击展开 7 项可见",
            group.get_attribute("data-admin-open") == "1"
            and _visible_count(page, ADMIN_HREFS) == len(ADMIN_HREFS),
            f"admin_links={_visible_count(page, ADMIN_HREFS)}",
        )
        page.screenshot(path=str(SHOT_EXPANDED), full_page=False)

        toggle.click()
        page.wait_for_timeout(200)
        stored = page.evaluate("() => localStorage.getItem('myfund_sidebar_admin_open')")
        results["collapse_again"] = _ok(
            "再点收起",
            group.get_attribute("data-admin-open") == "0"
            and _visible_count(page, ADMIN_HREFS) == 0
            and stored == "0",
            f"open={group.get_attribute('data-admin-open')} stored={stored}",
        )

        toggle.click()
        page.wait_for_selector("#sidebar-admin-items", timeout=5000)
        stored_open = page.evaluate("() => localStorage.getItem('myfund_sidebar_admin_open')")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector('[data-testid="sidebar-admin-group"]', timeout=20000)
        group_after = page.locator('[data-testid="sidebar-admin-group"]')
        stored_after = page.evaluate("() => localStorage.getItem('myfund_sidebar_admin_open')")
        results["persist_after_reload"] = _ok(
            "刷新后保持展开",
            stored_open == "1"
            and stored_after == "1"
            and group_after.get_attribute("data-admin-open") == "1"
            and _visible_count(page, ADMIN_HREFS) == len(ADMIN_HREFS),
            f"stored={stored_after} admin_links={_visible_count(page, ADMIN_HREFS)}",
        )

        watchlist = page.locator('.sidebar-nav a[href="/watchlist"]')
        automations = page.locator('.sidebar-nav a[href="/automations"]')
        results["regression_entries"] = _ok(
            "自选股/自动化入口可点",
            watchlist.count() == 1 and automations.count() == 1,
        )
        results["no_pageerror"] = _ok("无未捕获异常", len(page_errors) == 0, str(page_errors))
        browser.close()

    print(f"shot_collapsed={SHOT_COLLAPSED}", flush=True)
    print(f"shot_expanded={SHOT_EXPANDED}", flush=True)
    failed = [name for name, ok in results.items() if not ok]
    if failed:
        print("FAILED: " + ", ".join(failed), flush=True)
        return 1
    print("ALL PASS", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
