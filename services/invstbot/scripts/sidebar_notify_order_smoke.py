#!/usr/bin/env python3
"""侧栏顺序：业务 → 消息通知 → 管理；通知可点；管理折叠持久化无回归。"""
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
SHOT = ROOT / "sidebar_notify_order.png"
ADMIN_HREFS = (
    "/templates",
    "/admin/models",
    "/admin/agents-files",
    "/admin/hard-rules",
    "/admin/index-files",
    "/admin/guides",
    "/admin/users",
)
EXPECTED_TOP = ["新任务", "自选股", "自动化", "产物", "消息通知", "管理"]
EXPECTED_ADMIN = [
    "模板管理",
    "模型管理",
    "Agent 约束",
    "硬约束",
    "数据索引",
    "分析框架",
    "用户管理",
]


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


def _top_labels(page) -> list[str]:
    return page.evaluate(
        """() => {
          const nav = document.querySelector('.sidebar-nav');
          if (!nav) return [];
          const out = [];
          for (const el of nav.children) {
            if (el.classList.contains('sidebar-item')) {
              out.push((el.textContent || '').trim());
            } else if (el.classList.contains('sidebar-admin')) {
              const toggle = el.querySelector('.sidebar-admin-toggle');
              const text = (toggle?.textContent || '').replace('›', '').trim();
              out.push(text);
            }
          }
          return out;
        }"""
    )


def _admin_labels(page) -> list[str]:
    return page.evaluate(
        """() => Array.from(
          document.querySelectorAll('#sidebar-admin-items a.sidebar-item')
        ).map((el) => (el.textContent || '').trim())"""
    )


def _inject(page, token: str, role: str) -> None:
    user = {
        "id": 3,
        "username": "atester",
        "display_name": "atester",
        "role": role,
        "balance": 0,
        "preferences": {"theme": "light", "language": "zh", "agent_persona": ""},
    }
    page.add_init_script(
        "localStorage.setItem('myfund_token', %s); localStorage.setItem('myfund_user', %s);"
        % (json.dumps(token), json.dumps(json.dumps(user, ensure_ascii=False)))
    )


def main() -> int:
    token = _token()
    results: dict[str, bool] = {}
    page_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        _inject(page, token, "admin")
        page.goto(f"{BASE}/chat", wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_selector('[data-testid="sidebar-admin-toggle"]', timeout=20000)
        except PlaywrightTimeout:
            page.screenshot(path=str(ROOT / "sidebar_notify_order_debug.png"), full_page=True)
            print(f"debug url={page.url} shot={ROOT / 'sidebar_notify_order_debug.png'}", flush=True)
            raise

        top = _top_labels(page)
        results["order_collapsed"] = _ok(
            "收起时顺序 新任务→自选股→自动化→产物→消息通知→管理",
            top == EXPECTED_TOP,
            f"got={top}",
        )
        results["notify_visible"] = _ok(
            "消息通知入口存在",
            page.locator('.sidebar-nav > a.sidebar-item[href="/settings"]').count() == 1,
        )

        toggle = page.locator('[data-testid="sidebar-admin-toggle"]')
        group = page.locator('[data-testid="sidebar-admin-group"]')
        results["admin_default_collapsed"] = _ok(
            "管理默认收起",
            group.get_attribute("data-admin-open") == "0"
            and _visible_count(page, ADMIN_HREFS) == 0,
            f"open={group.get_attribute('data-admin-open')}",
        )

        toggle.click()
        page.wait_for_selector("#sidebar-admin-items", timeout=5000)
        admin = _admin_labels(page)
        results["admin_seven"] = _ok(
            "展开后 7 管理项顺序",
            admin == EXPECTED_ADMIN and _visible_count(page, ADMIN_HREFS) == 7,
            f"admin={admin}",
        )
        top_expanded = _top_labels(page)
        results["order_expanded"] = _ok(
            "展开后顶层仍是 业务→通知→管理",
            top_expanded == EXPECTED_TOP,
            f"got={top_expanded}",
        )
        page.screenshot(path=str(SHOT), full_page=False)

        notify = page.locator('.sidebar-nav > a.sidebar-item[href="/settings"]')
        notify.click()
        page.wait_for_url("**/settings**", timeout=10000)
        results["notify_clickable"] = _ok(
            "消息通知可点",
            "/settings" in page.url,
            f"url={page.url}",
        )

        stored_open = page.evaluate("() => localStorage.getItem('myfund_sidebar_admin_open')")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector('[data-testid="sidebar-admin-group"]', timeout=20000)
        stored_after = page.evaluate("() => localStorage.getItem('myfund_sidebar_admin_open')")
        group_after = page.locator('[data-testid="sidebar-admin-group"]')
        results["admin_persist"] = _ok(
            "刷新后管理展开持久化",
            stored_open == "1"
            and stored_after == "1"
            and group_after.get_attribute("data-admin-open") == "1"
            and _visible_count(page, ADMIN_HREFS) == 7,
            f"stored={stored_after} admin_links={_visible_count(page, ADMIN_HREFS)}",
        )

        toggle.click()
        page.wait_for_timeout(200)
        stored_closed = page.evaluate("() => localStorage.getItem('myfund_sidebar_admin_open')")
        results["admin_collapse"] = _ok(
            "再点收起并写入 localStorage",
            group_after.get_attribute("data-admin-open") == "0" and stored_closed == "0",
            f"open={group_after.get_attribute('data-admin-open')} stored={stored_closed}",
        )

        user_ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        user_page = user_ctx.new_page()
        user_payload = {
            "id": 3,
            "username": "atester",
            "display_name": "atester",
            "role": "user",
            "balance": 0,
            "preferences": {"theme": "light", "language": "zh"},
        }
        _inject(user_page, token, "user")
        user_page.route(
            "**/api/user/me",
            lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(user_payload)),
        )
        user_page.route(
            "**/api/auth/me",
            lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(user_payload)),
        )
        user_page.goto(f"{BASE}/chat", wait_until="domcontentloaded", timeout=30000)
        user_page.wait_for_selector('.sidebar-nav a[href="/settings"]', timeout=20000)
        user_has_admin = user_page.locator('[data-testid="sidebar-admin-group"]').count()
        user_notify = user_page.locator('.sidebar-nav > a.sidebar-item[href="/settings"]').count()
        user_top = _top_labels(user_page)
        results["non_admin_notify"] = _ok(
            "非 admin 仍可见消息通知且无管理组",
            user_notify == 1 and user_has_admin == 0 and user_top == EXPECTED_TOP[:-1],
            f"top={user_top} admin={user_has_admin}",
        )
        user_ctx.close()

        results["no_pageerror"] = _ok("无未捕获异常", len(page_errors) == 0, str(page_errors))
        browser.close()

    print(f"shot={SHOT}", flush=True)
    failed = [name for name, ok in results.items() if not ok]
    if failed:
        print("FAILED: " + ", ".join(failed), flush=True)
        return 1
    print("ALL PASS", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
