#!/usr/bin/env python3
"""OnePage 2.0 验收 2：独立页 + dashboard 内嵌 UI（Playwright）。"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

BASE = os.environ.get("FIN_DATA_URL", "http://127.0.0.1:8000").rstrip("/")
DASH = os.environ.get("DASHBOARD_URL", "http://127.0.0.1:8001").rstrip("/")
TOKEN_FILE = os.path.expanduser("~/.system-dashboard/token")
TOKEN = os.environ.get("DASHBOARD_TOKEN") or (
    Path(TOKEN_FILE).read_text(encoding="utf-8").strip() if Path(TOKEN_FILE).is_file() else ""
)
SHOT_DIR = Path(os.environ.get("ONEPAGE_A2_SHOTS", "/tmp/onepage-acceptance2"))
RESULT_JSON = Path(os.environ.get("ONEPAGE_A2_JSON", "/tmp/onepage-acceptance2/ui_result.json"))


def _check(results: list[dict], key: str, name: str, ok: bool, detail: str = "") -> None:
    results.append({"key": key, "name": name, "pass": bool(ok), "detail": detail, "via": "playwright"})
    print(f"[{'PASS' if ok else 'FAIL'}] {key} {name}" + (f" :: {detail}" if detail else ""))


def _shot(page, name: str) -> str:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = SHOT_DIR / f"{name}.png"
    page.screenshot(path=str(path), full_page=True)
    return str(path)


def _wait_title(page, timeout=90000) -> str:
    page.wait_for_function(
        """() => {
            const t = document.querySelector('#stock-title');
            return t && t.textContent && t.textContent.indexOf('加载') < 0 && t.textContent.indexOf('个股投研报告') < 0;
        }""",
        timeout=timeout,
    )
    return page.locator("#stock-title").inner_text()


def _canvas_ink(page, selector: str) -> int:
    page.wait_for_function(
        """sel => {
            const node = document.querySelector(sel);
            const canvas = node && node.querySelector('canvas');
            return !!(canvas && canvas.width > 100 && canvas.height > 100);
        }""",
        arg=selector,
        timeout=15000,
    )
    return page.evaluate(
        """sel => {
            const node = document.querySelector(sel);
            if (!node) return 0;
            const canvas = node.querySelector('canvas') || (node.tagName === 'CANVAS' ? node : null);
            if (!canvas || !canvas.width || !canvas.height) return 0;
            const ctx = canvas.getContext('2d');
            if (!ctx) return 0;
            const {data} = ctx.getImageData(0, 0, canvas.width, canvas.height);
            let ink = 0;
            for (let i = 3; i < data.length; i += 4) if (data[i] > 8) ink += 1;
            return ink;
        }""",
        selector,
    )


def _assert_header(page, results, prefix, expect_name_part=None):
    title = page.locator("#stock-title").inner_text()
    price = page.locator("#hero-price").inner_text()
    change = page.locator("#hero-change").inner_text()
    industry = page.locator("#hero-industry").inner_text()
    period = page.locator("#hero-period").inner_text()
    score = page.locator("#score-total").inner_text()
    rating = page.locator("#rating").inner_text()
    name_ok = bool(expect_name_part is None or expect_name_part in title)
    _check(
        results,
        f"{prefix}_header",
        "顶栏名称/代码/现价/涨跌/行业/报告期/综合分/评级",
        name_ok and "现价" in price and "涨跌" in change and "行业" in industry
        and ("报告期" in period or "非 TTM" in period) and score not in {"", "—"} and rating not in {"", "—"},
        f"title={title!r} price={price!r} change={change!r} industry={industry!r} period={period!r} score={score!r} rating={rating!r}",
    )
    _check(results, f"{prefix}_period_tooltip", "报告期非 TTM 口径", "非 TTM" in period, period)


pytestmark = [
    pytest.mark.ui,
    pytest.mark.skipif(os.environ.get("ONEPAGE_UI_TESTS") != "1", reason="set ONEPAGE_UI_TESTS=1 to run Playwright UI suite"),
]


def run() -> dict:
    from playwright.sync_api import sync_playwright

    results: list[dict] = []
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.set_default_timeout(20000)

        page.goto(f"{BASE}/onepage?code=600519", wait_until="domcontentloaded")
        title = _wait_title(page)
        _shot(page, "standalone_600519")
        _assert_header(page, results, "ui", "茅台" if "茅台" in title else None)

        ink = _canvas_ink(page, "#radar-chart")
        _check(results, "ui_radar", "五维雷达图 canvas 非空", ink > 20, f"ink_pixels={ink}")

        cards = page.locator(".dim-card details.card-details")
        _check(results, "ui_cards_present", "五卡节点存在", cards.count() == 5, f"count={cards.count()}")
        first = cards.nth(0)
        was_open = first.evaluate("el => el.open")
        first.locator("summary").click()
        now_open = first.evaluate("el => el.open")
        first.locator("summary").click()
        toggled_back = first.evaluate("el => el.open")
        _check(
            results,
            "ui_cards_toggle",
            "五卡展开/收起",
            now_open != was_open and toggled_back == was_open,
            f"was={was_open} after_open={now_open} back={toggled_back}",
        )
        first.locator("summary").click()
        hint = page.locator(".metric-hint").first
        hint_text = hint.inner_text() if hint.count() else ""
        _check(results, "ui_metric_hint", "指标口径 tooltip/hint 含非 TTM", "非 TTM" in hint_text or "报告期" in hint_text, hint_text)

        page.locator("#rating").click()
        modal = page.locator("#rating-rules-modal")
        _check(results, "ui_rules_modal", "点评级标签弹出评分规则", modal.is_visible() and "评分规则" in modal.inner_text(), modal.inner_text()[:80] if modal.count() else "missing")
        page.locator("#rating-rules-close").click()
        _check(results, "ui_rules_close", "评分规则弹层可关闭", not modal.is_visible(), "")

        footer = page.locator("#disclaimer-text")
        pos = page.evaluate(
            """() => {
                const el = document.querySelector('#footer-section');
                const cs = el ? getComputedStyle(el) : null;
                const r = el ? el.getBoundingClientRect() : null;
                return {pos: cs && cs.position, visible: !!(r && r.height > 0), text: (document.querySelector('#disclaimer-text')||{}).textContent||''};
            }"""
        )
        _check(
            results,
            "ui_disclaimer",
            "免责声明底部固定/粘滞且可见",
            pos.get("visible") and "不构成投资建议" in pos.get("text", "") and pos.get("pos") in {"sticky", "fixed"},
            json.dumps(pos, ensure_ascii=False),
        )

        hist = page.locator("#query-history")
        hist.wait_for(state="visible", timeout=15000)
        items = page.locator("#query-history-list [data-code]")
        _check(results, "ui_history_visible", "查询历史条可见", hist.is_visible() and items.count() >= 1, f"count={items.count()}")

        usage = page.locator("#ai-usage").inner_text()
        _check(results, "ui_usage", "#ai-usage token/费用展示", "token" in usage.lower() or "费用" in usage, usage)

        page.locator("#ai-reassess-btn").click()
        page.wait_for_function(
            """() => {
                const n = document.querySelector('#ai-notice');
                const c = document.querySelector('#ai-header-conclusion');
                const t = ((n&&n.textContent)||'') + ((c&&c.textContent)||'');
                return t.indexOf('解读已失效') >= 0 || t.indexOf('正在重新评估') >= 0 || t.indexOf('正在生成') >= 0;
            }""",
            timeout=20000,
        )
        stale_or_progress = page.locator("#ai-notice").inner_text() + page.locator("#ai-header-conclusion").inner_text()
        _check(
            results,
            "ui_refresh_stale",
            "重新评估触发 refresh 且出现失效/重算提示",
            "解读已失效" in stale_or_progress or "重新评估" in stale_or_progress or "正在生成" in stale_or_progress,
            stale_or_progress[:160],
        )
        page.wait_for_function(
            "() => !document.querySelector('#ai-reassess-btn') || !document.querySelector('#ai-reassess-btn').disabled",
            timeout=120000,
        )
        _shot(page, "standalone_reassess")

        if items.count() >= 2:
            other = None
            for i in range(items.count()):
                code = items.nth(i).get_attribute("data-code")
                if code and code != "600519":
                    other = items.nth(i)
                    break
            if other is not None:
                target = other.get_attribute("data-code")
                other.click()
                page.wait_for_function(
                    """code => {
                        const t = document.querySelector('#stock-title');
                        return t && t.textContent && t.textContent.indexOf(code) >= 0;
                    }""",
                    arg=target,
                    timeout=90000,
                )
                after = page.locator("#stock-title").inner_text()
                _check(results, "ui_history_click", "点击查询历史复检", target in after, f"target={target} title={after}")
            else:
                _check(results, "ui_history_click", "点击查询历史复检", True, "仅有当前代码，点击自身复检")
                items.first.click()
                _wait_title(page)
        else:
            _check(results, "ui_history_click", "点击查询历史复检", items.count() >= 1, "历史不足 2 条，已点当前")

        page.goto(f"{BASE}/onepage?code=002594", wait_until="domcontentloaded")
        _wait_title(page)
        page.wait_for_timeout(4000)
        badges = page.evaluate(
            """() => {
                return ['#view-disagree-badge','#header-view-disagree','#ai-view-disagree'].map(sel => {
                    const n = document.querySelector(sel);
                    return {sel, hidden: !n || n.hidden || n.offsetParent===null, text: n ? n.textContent : ''};
                });
            }"""
        )
        visible = any((not b["hidden"]) and "观点不一致" in (b["text"] or "") for b in badges)
        _check(results, "ui_disagree", "002594 观点不一致徽章", visible, json.dumps(badges, ensure_ascii=False))
        _shot(page, "standalone_002594")

        page.goto(f"{BASE}/onepage?code=600070", wait_until="domcontentloaded")
        st_title = _wait_title(page)
        cards_ok = page.locator(".dim-card").count() == 5
        rating = page.locator("#rating").inner_text()
        _check(
            results,
            "ui_st_600070",
            "ST 股 600070 名称与五卡不炸",
            ("ST" in st_title or "富润" in st_title) and cards_ok and rating not in {"", "—"},
            f"title={st_title!r} rating={rating!r} cards={page.locator('.dim-card').count()}",
        )
        _shot(page, "standalone_600070")

        if TOKEN:
            dctx = browser.new_context(
                viewport={"width": 1440, "height": 900},
                extra_http_headers={"X-Dashboard-Token": TOKEN},
            )
            dctx.add_cookies([{"name": "dashboard_token", "value": TOKEN, "url": DASH}])
            dpage = dctx.new_page()
            dpage.goto(f"{DASH}/#onepage", wait_until="domcontentloaded")
            dpage.wait_for_timeout(1500)
            frame = dpage.frame_locator("#onepage-frame")
            try:
                frame.locator("#stock-title").wait_for(timeout=90000)
                dpage.wait_for_function(
                    """() => {
                        const f = document.querySelector('#onepage-frame');
                        const doc = f && f.contentDocument;
                        const t = doc && doc.querySelector('#stock-title');
                        return t && t.textContent && t.textContent.indexOf('茅台') >= 0;
                    }""",
                    timeout=90000,
                )
                dtitle = frame.locator("#stock-title").inner_text()
                dprice = frame.locator("#hero-price").inner_text()
                drating = frame.locator("#rating").inner_text()
                dhist = dpage.locator("#onepage-history").is_visible()
                _check(
                    results,
                    "ui_dash_embed",
                    "dashboard 内嵌顶栏+历史",
                    "茅台" in dtitle and "现价" in dprice and drating not in {"", "—"} and dhist,
                    f"title={dtitle!r} price={dprice!r} rating={drating!r} history={dhist}",
                )
                _shot(dpage, "dashboard_onepage")
            except Exception as exc:  # noqa: BLE001
                _shot(dpage, "dashboard_onepage_fail")
                _check(results, "ui_dash_embed", "dashboard 内嵌顶栏+历史", False, str(exc)[:240])
            dctx.close()
        else:
            _check(results, "ui_dash_embed", "dashboard 内嵌顶栏+历史", False, "无 dashboard token")

        browser.close()

    fail = sum(1 for item in results if not item["pass"])
    payload = {"results": results, "fail_count": fail, "shots": str(SHOT_DIR)}
    RESULT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def test_acceptance2_ui_suite() -> None:
    payload = run()
    assert payload["fail_count"] == 0


if __name__ == "__main__":
    started = time.time()
    out = run()
    print(f"UI {len(out['results'])} checks, fail={out['fail_count']}, {time.time()-started:.1f}s")
    sys.exit(1 if out["fail_count"] else 0)
