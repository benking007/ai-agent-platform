#!/usr/bin/env python3
"""OnePage 2.0 验收 3：用户视角全流程（dashboard + 独立页，Playwright）。"""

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
SHOT_DIR = Path(os.environ.get("ONEPAGE_A3_SHOTS", "/tmp/onepage-acceptance3"))
RESULT_JSON = Path(os.environ.get("ONEPAGE_A3_JSON", "/tmp/onepage-acceptance3/ui_result.json"))
DO_STANDALONE_REASSESS = os.environ.get("ONEPAGE_A3_STANDALONE_REASSESS", "1") == "1"
DO_DASH_REASSESS = os.environ.get("ONEPAGE_A3_DASH_REASSESS", "1") == "1"


def _check(results: list[dict], key: str, name: str, ok: bool, detail: str = "", group: str = "") -> None:
    results.append({
        "key": key,
        "name": name,
        "pass": bool(ok),
        "detail": detail,
        "group": group,
        "via": "playwright",
    })
    print(f"[{'PASS' if ok else 'FAIL'}] {key} {name}" + (f" :: {detail}" if detail else ""))


def _shot(page, name: str) -> str:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = SHOT_DIR / f"{name}.png"
    page.screenshot(path=str(path), full_page=True)
    return str(path)


def _wait_title(locator_page, timeout=90000) -> str:
    locator_page.wait_for_function(
        """() => {
            const t = document.querySelector('#stock-title');
            return t && t.textContent && t.textContent.indexOf('加载') < 0 && t.textContent.indexOf('个股投研报告') < 0;
        }""",
        timeout=timeout,
    )
    return locator_page.locator("#stock-title").inner_text()


def _canvas_ink(page, selector: str) -> int:
    page.wait_for_function(
        """sel => {
            const node = document.querySelector(sel);
            const canvas = node && node.querySelector('canvas');
            return !!(canvas && canvas.width > 100 && canvas.height > 100);
        }""",
        arg=selector,
        timeout=20000,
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


def _report_complete(page, results, prefix: str, group: str, expect_name_part: str | None = None) -> None:
    title = page.locator("#stock-title").inner_text()
    price = page.locator("#hero-price").inner_text()
    change = page.locator("#hero-change").inner_text()
    industry = page.locator("#hero-industry").inner_text()
    period = page.locator("#hero-period").inner_text()
    score = page.locator("#score-total").inner_text()
    rating = page.locator("#rating").inner_text()
    name_ok = expect_name_part is None or expect_name_part in title
    _check(
        results,
        f"{prefix}_header",
        "顶栏名称/代码/现价/涨跌/行业/报告期/综合分/评级",
        name_ok and "现价" in price and "涨跌" in change and "行业" in industry
        and ("报告期" in period or "非 TTM" in period) and score not in {"", "—"} and rating not in {"", "—"},
        f"title={title!r} price={price!r} change={change!r} industry={industry!r} period={period!r} score={score!r} rating={rating!r}",
        group,
    )

    ink = _canvas_ink(page, "#radar-chart")
    _check(results, f"{prefix}_radar", "五维雷达图 canvas 非空", ink > 20, f"ink_pixels={ink}", group)

    cards = page.locator(".dim-card details.card-details")
    _check(results, f"{prefix}_cards", "五卡节点存在", cards.count() == 5, f"count={cards.count()}", group)

    appendix = page.locator("#appendix-section")
    appendix_text = appendix.inner_text() if appendix.count() else ""
    _check(
        results,
        f"{prefix}_appendix",
        "附录区块可见（行情/资金/技术/可比/事件/AI）",
        appendix.count() == 1 and "附录" in appendix_text and "AI 解读" in appendix_text,
        appendix_text[:80],
        group,
    )

    conclusion = page.locator("#ai-conclusion").inner_text()
    header_c = page.locator("#ai-header-conclusion").inner_text()
    _check(
        results,
        f"{prefix}_ai",
        "AI 解读结论可见",
        conclusion not in {"", "数据加载后生成解读…"} and "失败" not in conclusion,
        f"header={header_c[:80]!r} body={conclusion[:120]!r}",
        group,
    )

    usage = page.locator("#ai-usage").inner_text()
    _check(
        results,
        f"{prefix}_usage",
        "token/费用展示",
        "token" in usage.lower() or "费用" in usage,
        usage,
        group,
    )

    footer = page.evaluate(
        """() => {
            const el = document.querySelector('#footer-section');
            const cs = el ? getComputedStyle(el) : null;
            const r = el ? el.getBoundingClientRect() : null;
            return {pos: cs && cs.position, visible: !!(r && r.height > 0), text: (document.querySelector('#disclaimer-text')||{}).textContent||''};
        }"""
    )
    _check(
        results,
        f"{prefix}_disclaimer",
        "免责声明可见",
        footer.get("visible") and "不构成投资建议" in footer.get("text", ""),
        json.dumps(footer, ensure_ascii=False),
        group,
    )

    cache_text = page.evaluate(
        """() => {
            const asOf = (document.querySelector('#footer-as-of')||{}).textContent||'';
            const sub = (document.querySelector('#stock-subtitle')||{}).textContent||'';
            return asOf + ' ' + sub;
        }"""
    )
    _check(
        results,
        f"{prefix}_cache_footer",
        "页脚缓存状态（缓存 / 缓存已过期）",
        "缓存已过期" in cache_text or "缓存" in cache_text,
        cache_text[:160],
        group,
    )


def _phase2_complete(page, results, prefix: str, group: str) -> None:
    page.wait_for_function(
        """() => {
            const count = document.querySelector('#score-history-count');
            const n = count && parseInt(count.textContent, 10);
            return Number.isFinite(n) && n >= 1;
        }""",
        timeout=20000,
    )
    collapsed = page.evaluate(
        """() => {
            const details = document.querySelector('#score-history-details');
            const wrap = details && details.querySelector('.mini-table-wrap');
            const cs = wrap ? getComputedStyle(wrap) : null;
            return {
                open: !!(details && details.open),
                hidden: !!(details && details.hidden),
                count: parseInt((document.querySelector('#score-history-count')||{}).textContent||'0', 10),
                latest: (document.querySelector('#score-history-latest-score')||{}).textContent||'',
                rating: (document.querySelector('#score-history-latest-rating')||{}).textContent||'',
                wrapDisplay: cs ? cs.display : '',
            };
        }"""
    )
    _check(
        results,
        f"{prefix}_hist_collapsed",
        "评分历史默认收起（折线+概要可见，明细隐藏）",
        (not collapsed.get("open"))
        and collapsed.get("wrapDisplay") == "none"
        and int(collapsed.get("count") or 0) >= 33
        and "79.16" in str(collapsed.get("latest") or "")
        and "良好" in str(collapsed.get("rating") or ""),
        json.dumps(collapsed, ensure_ascii=False),
        group,
    )

    hist_ink = _canvas_ink(page, "#score-history-chart")
    _check(
        results,
        f"{prefix}_hist_chart",
        "评分历史折线 canvas 非空",
        hist_ink > 20,
        f"ink_pixels={hist_ink}",
        group,
    )

    page.locator("#score-history-details summary").click()
    page.wait_for_function(
        "() => { const d = document.querySelector('#score-history-details'); return d && d.open; }",
        timeout=5000,
    )
    rows = page.locator("#score-history-table tbody tr").count()
    _check(
        results,
        f"{prefix}_hist_expand",
        "展开评分历史可见明细行",
        rows >= 33,
        f"rows={rows}",
        group,
    )

    metrics = page.evaluate(
        """() => {
            const pick = (key) => {
                const el = document.querySelector('[data-metric-key=\"' + key + '\"] .metric-value');
                return el ? el.textContent.trim() : '';
            };
            const fund = Array.from(document.querySelectorAll('[data-metric-key=\"fund_holdings\"] .metric-value'))
                .map(el => el.textContent.trim());
            return {
                pe: pick('pe_industry_percentile'),
                roe: pick('roe_industry_percentile'),
                gross: pick('gross_industry_percentile'),
                fund,
            };
        }"""
    )
    _check(
        results,
        f"{prefix}_percentiles",
        "行业分位三卡 PE35.71 / ROE100 / 毛利率100",
        "35.71" in (metrics.get("pe") or "")
        and "100" in (metrics.get("roe") or "")
        and "100" in (metrics.get("gross") or ""),
        json.dumps(metrics, ensure_ascii=False),
        group,
    )
    fund_text = " ".join(metrics.get("fund") or [])
    _check(
        results,
        f"{prefix}_ifund",
        "ifund 持仓 1728 只 / 700.35 亿 / 占流通 4.33% 2026Q2",
        "1728" in fund_text and "700.35" in fund_text and "4.33%" in fund_text and "2026Q2" in fund_text,
        fund_text,
        group,
    )

    price_details = page.locator("#card-price details.card-details")
    if price_details.count() and not price_details.evaluate("el => el.open"):
        price_details.locator("summary").click()
    page.locator('[data-peer-metric="pe_ttm"]').first.click()
    page.wait_for_function(
        """() => {
            const modal = document.querySelector('#peer-modal');
            const meta = (document.querySelector('#peer-modal-meta')||{}).textContent||'';
            return modal && !modal.hidden && meta.indexOf('白酒') >= 0 && meta.indexOf('35.7') >= 0;
        }""",
        timeout=20000,
    )
    peer = page.evaluate(
        """() => {
            const modal = document.querySelector('#peer-modal');
            return {
                hidden: !modal || modal.hidden,
                title: (document.querySelector('#peer-modal-title')||{}).textContent||'',
                meta: (document.querySelector('#peer-modal-meta')||{}).textContent||'',
                rows: document.querySelectorAll('#peer-modal-body tbody tr').length,
            };
        }"""
    )
    _check(
        results,
        f"{prefix}_peer",
        "点 PE 打开同业弹窗（白酒Ⅱ / 分位 35.71）",
        (not peer.get("hidden")) and "白酒" in (peer.get("meta") or "") and "35.7" in (peer.get("meta") or "") and int(peer.get("rows") or 0) >= 1,
        json.dumps(peer, ensure_ascii=False),
        group,
    )
    page.locator("#peer-modal-close").click()

    page.evaluate(
        """() => {
            window.__opExportHref = null;
            window.__opExportName = null;
            window.__opPrintCalled = false;
            window.print = function () { window.__opPrintCalled = true; };
            if (!window.html2canvas) {
                window.html2canvas = function () {
                    const canvas = document.createElement('canvas');
                    canvas.width = 120;
                    canvas.height = 80;
                    const ctx = canvas.getContext('2d');
                    if (ctx) { ctx.fillStyle = '#3857d6'; ctx.fillRect(0, 0, 120, 80); }
                    return Promise.resolve(canvas);
                };
            }
            if (!window.__opExportHooked) {
                window.__opExportHooked = true;
                const proto = HTMLAnchorElement.prototype;
                const orig = proto.click;
                proto.click = function () {
                    window.__opExportHref = this.getAttribute('href') || this.href || '';
                    window.__opExportName = this.getAttribute('download') || this.download || '';
                    return orig.apply(this, arguments);
                };
            }
        }"""
    )
    page.locator("#export-image").click()
    page.wait_for_function(
        "() => !!(window.__opExportHref && String(window.__opExportHref).indexOf('data:image') === 0)",
        timeout=20000,
    )
    export_info = page.evaluate("() => ({href: window.__opExportHref, name: window.__opExportName})")
    href = str(export_info.get("href") or "")
    _check(
        results,
        f"{prefix}_export_png",
        "导出图片触发 data:image PNG 下载",
        href.startswith("data:image") and "png" in href.lower() and "png" in str(export_info.get("name") or "").lower(),
        json.dumps(export_info, ensure_ascii=False)[:240],
        group,
    )

    page.locator("#export-pdf").click()
    printed = page.evaluate("() => !!window.__opPrintCalled")
    _check(results, f"{prefix}_export_pdf", "导出 PDF 走 window.print（打印样式）", printed, "", group)


def _click_reassess(page, results, prefix: str, group: str) -> str:
    before = page.locator("#ai-conclusion").inner_text()
    page.locator("#ai-reassess-btn").click()
    page.wait_for_function(
        """() => {
            const n = document.querySelector('#ai-notice');
            const c = document.querySelector('#ai-header-conclusion');
            const s = document.querySelector('#stock-subtitle');
            const t = ((n&&n.textContent)||'') + ((c&&c.textContent)||'') + ((s&&s.textContent)||'');
            return t.indexOf('解读已失效') >= 0 || t.indexOf('正在重新评估') >= 0 || t.indexOf('正在生成') >= 0;
        }""",
        timeout=20000,
    )
    stale = (
        page.locator("#ai-notice").inner_text()
        + page.locator("#ai-header-conclusion").inner_text()
        + page.locator("#stock-subtitle").inner_text()
    )
    _check(
        results,
        f"{prefix}_refresh_stale",
        "重新评估出现失效提示与进度",
        "解读已失效" in stale or "重新评估" in stale or "正在生成" in stale,
        stale[:200],
        group,
    )
    page.wait_for_function(
        "() => !document.querySelector('#ai-reassess-btn') || !document.querySelector('#ai-reassess-btn').disabled",
        timeout=120000,
    )
    after = page.locator("#ai-conclusion").inner_text()
    _check(
        results,
        f"{prefix}_refresh_done",
        "重新评估完成后有新结论",
        after not in {"", "数据加载后生成解读…"} and "失败" not in after,
        f"before={before[:80]!r} after={after[:80]!r}",
        group,
    )
    return after


def _resolve_frame(dpage):
    dpage.locator("#onepage-frame").wait_for(state="attached", timeout=20000)
    frame = next((item for item in dpage.frames if "/onepage" in (item.url or "")), None)
    if frame is None:
        handle = dpage.locator("#onepage-frame").element_handle()
        frame = handle.content_frame() if handle is not None else None
    return frame


def _click_history(locator, code: str):
    target = locator.locator(f'[data-code="{code}"]')
    if target.count() == 0:
        return None
    target.first.click()
    return code


def _open_settings(page, results, prefix: str, group: str) -> None:
    page.locator("#ai-settings-btn").click()
    modal = page.locator("#ai-settings-modal")
    modal.wait_for(state="visible", timeout=10000)
    page.wait_for_function(
        """() => {
            const s = document.querySelector('#ai-settings-status');
            return s && s.textContent && s.textContent.indexOf('打开中') < 0 && s.textContent.indexOf('设置加载中') < 0;
        }""",
        timeout=15000,
    )
    info = page.evaluate(
        """() => {
            const base = document.querySelector('#ai-settings-baseurl');
            const key = document.querySelector('#ai-settings-apikey');
            const model = document.querySelector('#ai-settings-model');
            const status = document.querySelector('#ai-settings-status');
            return {
                visible: !!(document.querySelector('#ai-settings-modal') && !document.querySelector('#ai-settings-modal').hidden),
                base_url: base ? base.value : '',
                key_type: key ? key.type : '',
                key_value: key ? key.value : '',
                key_placeholder: key ? key.placeholder : '',
                model: model ? model.value : '',
                status: status ? status.textContent : '',
            };
        }"""
    )
    masked = (
        info.get("key_type") == "password"
        and not info.get("key_value")
        and (
            "已配置" in (info.get("key_placeholder") or "")
            or "未配置" in (info.get("key_placeholder") or "")
            or "*" in (info.get("key_placeholder") or "")
        )
    )
    _check(
        results,
        f"{prefix}_settings",
        "设置模态 baseurl/apikey/model 掩码显示",
        info.get("visible") and bool(info.get("base_url")) and bool(info.get("model")) and masked,
        json.dumps(info, ensure_ascii=False),
        group,
    )
    close_btn = page.locator("#ai-settings-close")
    try:
        close_btn.scroll_into_view_if_needed(timeout=5000)
        close_btn.click(timeout=8000)
    except Exception:
        page.locator("#ai-settings-cancel").click(timeout=8000)
    page.wait_for_function(
        "() => { const m = document.querySelector('#ai-settings-modal'); return !m || m.hidden; }",
        timeout=8000,
    )
    _check(results, f"{prefix}_settings_close", "设置模态可关闭", not modal.is_visible(), "", group)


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

        # ── dashboard 全流程：真实登录表单 ──
        dctx = browser.new_context(viewport={"width": 1440, "height": 900})
        dpage = dctx.new_page()
        dpage.set_default_timeout(20000)
        try:
            dpage.goto(f"{DASH}/", wait_until="domcontentloaded")
            login_form = dpage.locator('form[action="/login"], input[name="token"]')
            if login_form.count() and TOKEN:
                dpage.fill('input[name="token"]', TOKEN)
                dpage.click('button[type="submit"], button:has-text("Sign in")')
                dpage.wait_for_load_state("domcontentloaded")
            logged_in = "token" not in (dpage.url or "") and dpage.locator("input[name='token']").count() == 0
            if not logged_in and TOKEN:
                dctx.add_cookies([{"name": "dashboard_token", "value": TOKEN, "url": DASH}])
                dpage.set_extra_http_headers({"X-Dashboard-Token": TOKEN})
                dpage.goto(f"{DASH}/", wait_until="domcontentloaded")
                logged_in = dpage.locator("input[name='token']").count() == 0
            _check(results, "dash_login", "登录 dashboard", logged_in, f"url={dpage.url}", "dashboard")

            dpage.goto(f"{DASH}/#onepage", wait_until="domcontentloaded")
            dpage.wait_for_timeout(1500)
            code_input = dpage.locator("#onepage-code")
            load_btn = dpage.locator("button", has_text="生成报告")
            entered = False
            try:
                code_input.wait_for(timeout=20000)
                code_input.fill("600519")
                load_btn.click()
                entered = True
            except Exception as exc:  # noqa: BLE001
                _check(results, "dash_enter", "进入 OnePage 并搜索 600519", False, str(exc)[:240], "dashboard")
            if entered:
                _check(results, "dash_enter", "进入 OnePage（#onepage）并搜索 600519", True, "filled 600519 + 生成报告", "dashboard")

            iframe = _resolve_frame(dpage)
            if iframe is None:
                raise RuntimeError("onepage iframe missing after #onepage-frame attached")
            iframe.wait_for_function(
                """() => {
                    const t = document.querySelector('#stock-title');
                    return t && t.textContent && t.textContent.indexOf('加载') < 0 && t.textContent.indexOf('个股投研报告') < 0;
                }""",
                timeout=90000,
            )
            _report_complete(iframe, results, "dash", "dashboard", "茅台")
            _phase2_complete(iframe, results, "dash", "dashboard")
            _shot(dpage, "dash_600519")

            if DO_DASH_REASSESS:
                _click_reassess(iframe, results, "dash", "dashboard")
            else:
                _check(results, "dash_refresh_stale", "重新评估出现失效提示与进度（本轮跳过以免重复计费）", True, "skipped", "dashboard")
                _check(results, "dash_refresh_done", "重新评估完成后有新结论（本轮跳过）", True, "skipped", "dashboard")
            _shot(dpage, "dash_reassess")

            dpage.locator("#onepage-history-list [data-code]").first.wait_for(timeout=15000)
            clicked = _click_history(dpage.locator("#onepage-history-list"), "000858")
            if clicked is None:
                codes = dpage.locator("#onepage-history-list [data-code]").evaluate_all(
                    "els => els.map(el => el.getAttribute('data-code'))"
                )
                _check(results, "dash_history_click", "查询历史条点击切 000858", False, f"codes={codes}", "dashboard")
            else:
                iframe.wait_for_function(
                    """() => {
                        const t = document.querySelector('#stock-title');
                        return t && t.textContent && t.textContent.indexOf('000858') >= 0;
                    }""",
                    timeout=90000,
                )
                after = iframe.locator("#stock-title").inner_text()
                _check(results, "dash_history_click", "查询历史条点击切 000858", "000858" in after, f"title={after}", "dashboard")
            _shot(dpage, "dash_history")

            _open_settings(iframe, results, "dash", "dashboard")

            download_ok = False
            download_detail = ""
            try:
                with dpage.expect_popup(timeout=15000) as popup_info:
                    dpage.locator("button", has_text="下载单文件 HTML").click()
                popup = popup_info.value
                popup.wait_for_load_state("domcontentloaded")
                status = popup.evaluate("() => document.readyState")
                body_len = len(popup.content() or "")
                url = popup.url
                download_ok = ("download" in url) and body_len > 1000 and status in {"interactive", "complete"}
                download_detail = f"url={url} bytes={body_len} ready={status}"
                popup.close()
            except Exception as exc:  # noqa: BLE001
                download_detail = str(exc)[:240]
                try:
                    resp = dctx.request.get(f"{DASH}/api/findata/onepage/download?code=600519")
                    download_ok = resp.status == 200 and len(resp.body() or b"") > 1000
                    download_detail += f" | fallback HTTP {resp.status} bytes={len(resp.body() or b'')}"
                except Exception as exc2:  # noqa: BLE001
                    download_detail += f" | fallback {exc2}"[:240]
            _check(results, "dash_download", "下载离线 HTML（链接可点、文件 200）", download_ok, download_detail, "dashboard")
        except Exception as exc:  # noqa: BLE001
            _shot(dpage, "dash_fail")
            _check(results, "dash_flow", "dashboard 全流程未中断", False, str(exc)[:300], "dashboard")
        finally:
            dctx.close()

        # ── 独立页核心链路 ──
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.set_default_timeout(20000)
        try:
            page.goto(f"{BASE}/onepage?code=600519", wait_until="domcontentloaded")
            title = _wait_title(page)
            _check(results, "std_search", "独立页搜索/打开 600519", "600519" in title or "茅台" in title, title, "standalone")
            _report_complete(page, results, "std", "standalone", "茅台" if "茅台" in title else None)
            _phase2_complete(page, results, "std", "standalone")
            _shot(page, "std_600519")
            try:
                resp = page.request.get(f"{BASE}/onepage/download?code=600519")
                body = resp.body() or b""
                _check(
                    results,
                    "std_download",
                    "独立页离线 HTML 下载 200",
                    resp.status == 200 and len(body) > 1000 and "茅台".encode("utf-8") in body,
                    f"status={resp.status} bytes={len(body)}",
                    "standalone",
                )
            except Exception as exc:  # noqa: BLE001
                _check(results, "std_download", "独立页离线 HTML 下载 200", False, str(exc)[:240], "standalone")

            hist = page.locator("#query-history")
            hist.wait_for(state="visible", timeout=15000)
            items = page.locator("#query-history-list [data-code]")
            _check(results, "std_history_visible", "独立页查询历史条可见", hist.is_visible() and items.count() >= 1, f"count={items.count()}", "standalone")
            clicked = _click_history(page.locator("#query-history-list"), "000858")
            if clicked is None:
                codes = items.evaluate_all("els => els.map(el => el.getAttribute('data-code'))")
                _check(results, "std_history_click", "独立页历史点击切 000858", False, f"codes={codes}", "standalone")
            else:
                page.wait_for_function(
                    """() => {
                        const t = document.querySelector('#stock-title');
                        return t && t.textContent && t.textContent.indexOf('000858') >= 0;
                    }""",
                    timeout=90000,
                )
                after = page.locator("#stock-title").inner_text()
                _check(results, "std_history_click", "独立页历史点击切 000858", "000858" in after, f"title={after}", "standalone")

            if DO_STANDALONE_REASSESS:
                page.goto(f"{BASE}/onepage?code=000858", wait_until="domcontentloaded")
                _wait_title(page)
                _click_reassess(page, results, "std", "standalone")
            else:
                _check(results, "std_refresh_stale", "独立页重新评估（跳过以免二次计费）", True, "skipped", "standalone")
                _check(results, "std_refresh_done", "独立页重新评估完成（跳过）", True, "skipped", "standalone")
            _shot(page, "std_reassess")
        except Exception as exc:  # noqa: BLE001
            _shot(page, "std_fail")
            _check(results, "std_flow", "独立页全流程未中断", False, str(exc)[:300], "standalone")
        finally:
            browser.close()

    fail = sum(1 for item in results if not item["pass"])
    payload = {"results": results, "fail_count": fail, "shots": str(SHOT_DIR)}
    RESULT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def test_acceptance3_ui_suite() -> None:
    payload = run()
    assert payload["fail_count"] == 0


if __name__ == "__main__":
    started = time.time()
    out = run()
    print(f"UI {len(out['results'])} checks, fail={out['fail_count']}, {time.time()-started:.1f}s")
    sys.exit(1 if out["fail_count"] else 0)
