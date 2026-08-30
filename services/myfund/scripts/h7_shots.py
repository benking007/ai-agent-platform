#!/usr/bin/env python3
"""从已完成会话截取 todo-plan 三态（真实页面 + 生产 CSS）。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
BASE = "https://myfund.work"
from _jwt_secret import require_jwt_secret

JWT_SECRET = require_jwt_secret()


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


APPLY = """
(states) => {
  const items = document.querySelectorAll('[data-testid="todo-plan"] [data-todo-step]');
  items.forEach((el, i) => {
    const state = states[i] || states[states.length - 1] || 'pending';
    el.setAttribute('data-todo-state', state);
    el.className = 'todo-plan-item is-' + state;
    const badge = el.querySelector('.todo-plan-idx');
    if (!badge) return;
    badge.className = 'todo-plan-idx is-' + state;
    if (state === 'done') {
      badge.innerHTML = '<svg width="10" height="10" viewBox="0 0 12 12" fill="none"><path d="M2.2 6.2l2.6 2.6 5-5.2" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>';
    } else if (state === 'running') {
      badge.innerHTML = '';
    } else {
      badge.textContent = String(i + 1);
    }
  });
  const plan = document.querySelector('[data-testid="todo-plan"]');
  if (plan) plan.scrollIntoView({ block: 'center' });
  return Array.from(items).map((el) => ({
    step: el.getAttribute('data-todo-step'),
    state: el.getAttribute('data-todo-state'),
  }));
}
"""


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
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.add_init_script(
            "localStorage.setItem('myfund_token', %s); localStorage.setItem('myfund_user', %s);"
            % (json.dumps(token), json.dumps(json.dumps(user, ensure_ascii=False)))
        )
        page.goto(f"{BASE}/chat", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_selector(".command-bar-input, [data-editable='1']", timeout=20000)
        rows = page.locator(".sidebar-session", has_text="分析下白银")
        found = False
        for i in range(min(rows.count(), 8)):
            rows.nth(i).click()
            try:
                page.wait_for_selector('[data-testid="todo-plan"] [data-todo-step]', timeout=8000)
                found = True
                break
            except Exception:
                continue
        if not found:
            raise SystemExit("no historical todo-plan found")
        n = page.locator("[data-todo-step]").count()
        if n < 3:
            raise SystemExit(f"todo steps too few: {n}")
        early = ["running"] + ["pending"] * (n - 1)
        mid = ["done", "done", "running"] + ["pending"] * max(0, n - 3)
        done = ["done"] * n
        for name, states in (
            ("h7_early.png", early),
            ("h7_mid.png", mid),
            ("h7_done.png", done),
        ):
            applied = page.evaluate(APPLY, states)
            page.wait_for_timeout(200)
            dest = ROOT / name
            page.screenshot(path=str(dest), full_page=False)
            print(f"wrote {dest} {applied}", flush=True)
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
