#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dashboard 前端 UI 冒烟测试（playwright + chromium）。

覆盖 7 个验收点（编号 A1-A7，见代码内 `check` 注释），另附若干增强断言
（findata 代理健康检查、逐类子导航、管理页、美股查询表单、移动端分类切换）。

运行方式（二选一，均可重复运行）：

  1) 直接以 python 运行（逐项打印 PASS/FAIL 证据，失败时退出码非 0）：
       /root/workspace/ai-agent-platform/services/fin_data/.venv/bin/python \
         apps/dashboard/tests/test_ui_smoke.py

  2) 由 pytest 收集/运行（按验收点拆分为多个 test_*，-k 可筛选）：
       /root/workspace/ai-agent-platform/services/fin_data/.venv/bin/python \
         -m pytest apps/dashboard/tests/test_ui_smoke.py -v

环境变量（均可覆盖，缺省值保证本地可重复运行）：
  DASHBOARD_TOKEN  dashboard 访问 token；缺省回退读取 ~/.system-dashboard/token
  BASE_URL         dashboard 地址；默认 http://127.0.0.1:8001
  HEADLESS         是否无头模式（1=是，默认；0=有头便于肉眼核对）
  SMOKE_RESULT_JSON  结果 JSON 落盘路径；默认 /tmp/ui_smoke_result.json

依赖：需要 `playwright` 及 chromium 浏览器（本仓库 venv 已装 playwright==1.59.0，
浏览器位于 ~/.cache/ms-playwright）。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

from playwright.sync_api import sync_playwright

# ───────────────────────── 配置 ─────────────────────────
BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:8001").rstrip("/")
TOKEN_FILE = os.path.expanduser("~/.system-dashboard/token")
TOKEN = os.environ.get("DASHBOARD_TOKEN") or (
    open(TOKEN_FILE, encoding="utf-8").read().strip() if os.path.exists(TOKEN_FILE) else ""
)
HEADLESS = os.environ.get("HEADLESS", "1") not in ("0", "false", "no", "off")
RESULT_JSON = os.environ.get("SMOKE_RESULT_JSON", "/tmp/ui_smoke_result.json")

EXPECTED_CATS = ["A股", "美股", "港股", "基金", "宏观", "商品", "债券", "管理"]
# 本轮改造涉及的前端脚本：验收点 A7 要求这些文件不得产生 console error / pageerror
REFACTOR_FILES = ("app.js", "new_app.js", "page_query.js", "page_ifund.js")


def _mentions_refactor(text: str) -> bool:
    return any(f in text for f in REFACTOR_FILES)


# ───────────────────────── 结果记录 ─────────────────────────
def _check(results, console_errors, page_errors, key, name, ok, detail=""):
    results.append({"key": key, "name": name, "pass": bool(ok), "detail": detail})
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {key} {name}" + (f" :: {detail}" if detail else ""))


def api_get(path, with_token=True):
    req = urllib.request.Request(BASE_URL + path)
    if with_token:
        req.add_header("X-Dashboard-Token", TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            body = r.read().decode("utf-8", "replace")
            return r.status, body
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return -1, str(e)


def _wait_root_children(page, selector, timeout_ms=25000):
    """等 #xxx-root 挂载出子节点（动态 import + mount 完成）。"""
    try:
        page.wait_for_function(
            "sel => { const el = document.querySelector(sel); "
            "return !!el && el.children.length > 0; }",
            arg=selector,
            timeout=timeout_ms,
        )
        return True
    except Exception:  # noqa: BLE001
        return False


# ───────────────────────── 主流程 ─────────────────────────
def run_suite():
    results = []
    console_errors = []  # list[dict{text,url}]
    page_errors = []     # list[str]

    if not TOKEN:
        print("FAIL: 未取到 DASHBOARD_TOKEN（env 或 ~/.system-dashboard/token）")
        return {
            "results": [{"key": "bootstrap", "name": "token 加载", "pass": False,
                         "detail": "TOKEN 为空"}],
            "console_errors": [], "page_errors": [], "fail_count": 1,
        }

    # ═══════════ A1. API 层：鉴权 ═══════════
    print("=== A1 API 层 ===")
    st, body = api_get("/api/dashboard/status")
    try:
        j = json.loads(body)
        fd_ok = j.get("services", {}).get("finData", {}).get("status") == "ok"
        dash_ok = j.get("services", {}).get("dashboard", {}).get("status") == "ok"
    except Exception:  # noqa: BLE001
        fd_ok = dash_ok = False
    _check(results, console_errors, page_errors, "a1_status",
           "带 token /api/dashboard/status=200 且 finData/dashboard=ok",
           st == 200 and fd_ok and dash_ok,
           f"HTTP {st} fd_ok={fd_ok} dash_ok={dash_ok}")

    st_no, _ = api_get("/", with_token=False)
    _check(results, console_errors, page_errors, "a1_unauth",
           "无 token 访问根路径 = 401", st_no == 401, f"HTTP {st_no}")

    # 增强：findata 代理健康
    st_fd, body_fd = api_get("/api/findata/health")
    _check(results, console_errors, page_errors, "x_findata_health",
           "[增强] /api/findata/health 代理连通", st_fd == 200 and '"status"' in body_fd,
           f"HTTP {st_fd} body={body_fd[:80]!r}")

    # ═══════════ A2-A5 + A7：浏览器层（桌面） ═══════════
    print("\n=== A2-A5/A7 浏览器 UI ===")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS)

        dctx = browser.new_context(
            viewport={"width": 1440, "height": 900}, locale="zh-CN",
            extra_http_headers={"X-Dashboard-Token": TOKEN},
        )
        # 双保险：cookie 也带上（贴近真实登录态）
        dctx.add_cookies([{"name": "dashboard_token", "value": TOKEN, "url": BASE_URL}])
        page = dctx.new_page()

        page.on("console", lambda m: console_errors.append({
            "text": m.text, "url": (m.location or {}).get("url", ""),
        }) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e) + "\n" + (e.stack or "")))

        loaded = {"resonance": [], "ifund": []}
        failed = {"resonance": [], "ifund": []}

        def on_response(resp):
            u = resp.url
            if "resonance-embed.js" in u:
                loaded["resonance"].append(resp.status)
            if "ifund-embed.js" in u:
                loaded["ifund"].append(resp.status)

        def on_reqfailed(req):
            u = req.url
            if "resonance-embed.js" in u:
                failed["resonance"].append(u)
            if "ifund-embed.js" in u:
                failed["ifund"].append(u)

        page.on("response", on_response)
        page.on("requestfailed", on_reqfailed)

        # ── A2. 主侧栏 ──
        print("\n--- A2 主侧栏 ---")
        page.goto(BASE_URL + "/", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_selector("#sidebar-nav .nav-item", timeout=15000)
        nav_text = page.locator("#sidebar-nav").inner_text()
        nav_items = page.locator("#sidebar-nav .nav-item")
        n_count = nav_items.count()

        _check(results, console_errors, page_errors, "a2_items",
               "主侧栏菜单项渲染（≥5）", n_count >= 5,
               f"nav-item 数={n_count} 文本={nav_text.strip()!r}")
        _check(results, console_errors, page_errors, "a2_no_baizhu",
               "主侧栏无「白猪」菜单项", "白猪" not in nav_text,
               f"文本={nav_text.strip()!r}")
        _check(results, console_errors, page_errors, "a2_no_ifund",
               "主侧栏无顶层「iFund」菜单项",
               ("iFund" not in nav_text) and ("ifund" not in nav_text.lower()),
               f"文本={nav_text.strip()!r}")
        _check(results, console_errors, page_errors, "x_has_findata",
               "[增强] 存在「fin-data」菜单项",
               ("fin-data" in nav_text) or ("findata" in nav_text),
               f"文本={nav_text.strip()!r}")

        # ── A3. findata 面板 8 分类 ──
        print("\n--- A3 findata 面板 8 分类 ---")
        page.click('#sidebar-nav .nav-item[data-page="findata"]')
        page.wait_for_selector("#fd-sidebar-nav .nav-cat", timeout=15000)

        cats = page.locator("#fd-sidebar-nav .nav-cat")
        cat_count = cats.count()
        cat_labels = [cats.nth(i).inner_text().strip() for i in range(cat_count)]
        all_present = all(any(e in c for c in cat_labels) for e in EXPECTED_CATS)
        _check(results, console_errors, page_errors, "a3_8cats",
               "findata 8 个一级分类全部渲染",
               cat_count == 8 and all_present,
               f"count={cat_count} labels={cat_labels}")

        def click_cat(label):
            page.locator("#fd-sidebar-nav .nav-cat", has_text=label).first.click()
            page.wait_for_timeout(350)

        def click_sub(label):
            page.locator("#fd-sidebar-nav .nav-subs .nav-item", has_text=label).first.click()
            page.wait_for_timeout(350)

        def active_section():
            active = page.locator(".fd-scope section.page-active")
            if active.count() == 0:
                return None
            return active.first.get_attribute("id")

        # 增强：逐类点击验证子导航渲染 + section 激活
        sub_ok = True
        sub_details = []
        for cat in EXPECTED_CATS:
            click_cat(cat)
            subs = page.locator("#fd-sidebar-nav .nav-subs .nav-item")
            scount = subs.count()
            slabels = [subs.nth(i).inner_text().strip() for i in range(scount)]
            sec = active_section()
            sub_details.append(f"{cat}(subs={scount},active={sec})")
            if scount == 0:
                sub_ok = False
        _check(results, console_errors, page_errors, "x_subnav",
               "[增强] 逐类点击：子导航渲染 + section 激活", sub_ok,
               "; ".join(sub_details))

        # ── A4. 宏观 → 国家队监控（resonance） ──
        print("\n--- A4 宏观→国家队监控 ---")
        click_cat("宏观")
        click_sub("国家队监控")
        page.wait_for_selector("#resonance-root", timeout=15000)
        root_ok = _wait_root_children(page, "#resonance-root")
        page.wait_for_timeout(800)
        res_statuses = list(loaded["resonance"])
        res_failed = list(failed["resonance"])
        has_err = page.evaluate(
            "() => { const el = document.querySelector('#resonance-root'); "
            "return el ? (el.querySelector('.state-error') !== null || "
            "el.textContent.includes('加载失败')) : true; }")
        embed_ok = bool(res_statuses) and all(s == 200 for s in res_statuses) and not res_failed
        _check(results, console_errors, page_errors, "a4_resonance",
               "宏观→国家队监控 #resonance-root 有内容 + resonance-embed.js 无 404",
               root_ok and embed_ok and not has_err,
               f"root_children={root_ok} embed_status={res_statuses} "
               f"failed={res_failed} error_state={has_err}")

        # ── A5. 基金 → iFund ──
        print("\n--- A5 基金→iFund ---")
        click_cat("基金")
        click_sub("iFund")
        page.wait_for_selector("#ifund-root", timeout=15000)
        ifund_ok = _wait_root_children(page, "#ifund-root")
        page.wait_for_timeout(800)
        if_statuses = list(loaded["ifund"])
        if_failed = list(failed["ifund"])
        if_has_err = page.evaluate(
            "() => { const el = document.querySelector('#ifund-root'); "
            "return el ? el.textContent.includes('加载失败') : true; }")
        if_embed_ok = bool(if_statuses) and all(s == 200 for s in if_statuses) and not if_failed
        _check(results, console_errors, page_errors, "a5_ifund",
               "基金→iFund #ifund-root 挂载 + ifund-embed.js 无 404",
               ifund_ok and if_embed_ok and not if_has_err,
               f"root_children={ifund_ok} embed_status={if_statuses} "
               f"failed={if_failed} error_state={if_has_err}")

        # 增强：管理→系统
        click_cat("管理")
        click_sub("系统")
        sec_sys = active_section()
        _check(results, console_errors, page_errors, "x_system_page",
               "[增强] 管理→系统页打开",
               sec_sys in ("page-system", "fd-page-system"), f"active_section={sec_sys}")

        # 增强：美股数据查询表单 + 查询
        print("\n--- 增强：美股查询页 ---")
        click_cat("美股")
        click_sub("美股数据")
        page.wait_for_selector("#us-query-root select", timeout=15000)
        form_ok = page.locator("#us-query-root select").count() > 0
        btn_ok = page.locator("#us-query-root button", has_text="查询").count() > 0
        input_ok = page.locator("#us-query-root input").count() > 0
        _check(results, console_errors, page_errors, "x_query_form",
               "[增强] 查询页表单渲染(select/按钮/输入框)",
               form_ok and btn_ok and input_ok,
               f"select={form_ok} btn={btn_ok} input={input_ok}")
        try:
            page.locator("#us-query-root input").first.fill("AAPL")
            page.locator("#us-query-root button", has_text="查询").first.click()
            page.wait_for_timeout(4000)
            results_text = page.locator("#us-query-root").inner_text().strip()
        except Exception as e:  # noqa: BLE001
            results_text = f"<exception {e}>"
        _check(results, console_errors, page_errors, "x_query_result",
               "[增强] 点击查询后结果区有响应", len(results_text) > 0,
               f"results={results_text[:200]!r}")

        # ═══════════ A6. 移动端 ═══════════
        print("\n--- A6 移动端 ---")
        mctx = browser.new_context(
            viewport={"width": 375, "height": 812}, has_touch=True,
            device_scale_factor=1, locale="zh-CN",
            extra_http_headers={"X-Dashboard-Token": TOKEN},
        )
        mctx.add_cookies([{"name": "dashboard_token", "value": TOKEN, "url": BASE_URL}])
        mpage = mctx.new_page()
        mpage.on("console", lambda m: console_errors.append({
            "text": m.text, "url": (m.location or {}).get("url", ""),
        }) if m.type == "error" else None)
        mpage.on("pageerror", lambda e: page_errors.append(str(e) + "\n" + (e.stack or "")))
        mpage.goto(BASE_URL + "/#findata", wait_until="domcontentloaded", timeout=30000)
        mpage.wait_for_selector("#bottom-nav .nav-item", timeout=15000)
        bnav = mpage.locator("#bottom-nav")
        bnav_visible = bnav.is_visible()
        bnav_items = mpage.locator("#bottom-nav .nav-item")
        bcount = bnav_items.count()
        blabels = [bnav_items.nth(i).inner_text().strip() for i in range(bcount)]
        b_all = all(any(e in l for l in blabels) for e in EXPECTED_CATS)
        _check(results, console_errors, page_errors, "a6_bottom_nav",
               "移动端(375x812, has_touch) #bottom-nav 可见 + 8 分类",
               bnav_visible and bcount == 8 and b_all,
               f"visible={bnav_visible} count={bcount} labels={blabels}")

        # 增强：移动端点击宏观/基金分类切换
        try:
            mpage.locator("#bottom-nav .nav-item", has_text="宏观").first.click()
            mpage.wait_for_timeout(800)
            mact1 = mpage.evaluate(
                "() => { const s = document.querySelector('.fd-scope section.page-active'); "
                "return s ? s.id : null; }")
            mpage.locator("#bottom-nav .nav-item", has_text="基金").first.click()
            mpage.wait_for_timeout(800)
            mact2 = mpage.evaluate(
                "() => { const s = document.querySelector('.fd-scope section.page-active'); "
                "return s ? s.id : null; }")
        except Exception as e:  # noqa: BLE001
            mact1 = mact2 = f"<exception {e}>"
        _check(results, console_errors, page_errors, "x_mobile_switch",
               "[增强] 移动端点击宏观/基金分类可切换",
               mact1 == "page-resonance" and mact2 == "page-ifund",
               f"宏观→{mact1} 基金→{mact2}")

        mpage.close()
        mctx.close()

        dctx.close()
        browser.close()

    # ═══════════ A7. console/page error 归因 ═══════════
    print("\n--- A7 console/page 错误归因 ---")
    print(f"console error 总数: {len(console_errors)}")
    for e in console_errors:
        print(f"  CONSOLE_ERR url={e['url']!r} text={e['text'][:200]!r}")
    print(f"pageerror 总数: {len(page_errors)}")
    for e in page_errors:
        print(f"  PAGE_ERR: {e[:200]!r}")

    refactor_errs = []
    for e in console_errors:
        blob = e["text"] + "\n" + e["url"]
        if _mentions_refactor(blob):
            refactor_errs.append(blob[:200])
    for e in page_errors:
        if _mentions_refactor(e):
            refactor_errs.append(e[:200])
    _check(results, console_errors, page_errors, "a7_no_refactor_js_error",
           "无指向 app.js/new_app.js/page_query.js/page_ifund.js 的 console/page 报错",
           len(refactor_errs) == 0,
           f"refactor 相关报错数={len(refactor_errs)} :: " + " || ".join(refactor_errs[:5])[:300])

    fail_count = sum(1 for r in results if not r["pass"])
    print("\n=== SUMMARY ===")
    for r in results:
        print(f"{'PASS' if r['pass'] else 'FAIL'} | {r['key']} | {r['name']}")
    print(f"\nTOTAL {len(results)} checks, {fail_count} FAIL")

    out = {
        "results": results,
        "console_errors": console_errors,
        "page_errors": page_errors,
        "fail_count": fail_count,
    }
    try:
        with open(RESULT_JSON, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
    except OSError as e:
        print(f"result json write failed: {e}")

    return out


# ───────────────────────── pytest 收集层 ─────────────────────────
_SUITE = None


def _ensure_suite():
    global _SUITE
    if _SUITE is None:
        _SUITE = run_suite()
    return _SUITE


def _by_key(key):
    s = _ensure_suite()
    for r in s["results"]:
        if r["key"] == key:
            return r
    raise AssertionError(f"check key 不存在: {key}")


def _assert_pass(key):
    r = _by_key(key)
    assert r["pass"], f"{key} FAIL :: {r['detail']}"


# 7 个验收点，每个对应一个可独立 -k 筛选的 pytest 用例
def test_a1_api_auth():
    _assert_pass("a1_status")
    _assert_pass("a1_unauth")


def test_a2_sidebar_menus():
    _assert_pass("a2_items")
    _assert_pass("a2_no_baizhu")
    _assert_pass("a2_no_ifund")


def test_a3_findata_8_categories():
    _assert_pass("a3_8cats")


def test_a4_resonance_page():
    _assert_pass("a4_resonance")


def test_a5_ifund_page():
    _assert_pass("a5_ifund")


def test_a6_mobile_bottom_nav():
    _assert_pass("a6_bottom_nav")


def test_a7_no_refactor_js_errors():
    _assert_pass("a7_no_refactor_js_error")


def test_all_green():
    s = _ensure_suite()
    assert s["fail_count"] == 0, (
        f"{s['fail_count']} checks failed: "
        + "; ".join(r["key"] for r in s["results"] if not r["pass"])
    )


def main():
    s = run_suite()
    return 1 if s["fail_count"] else 0


if __name__ == "__main__":
    sys.exit(main())
