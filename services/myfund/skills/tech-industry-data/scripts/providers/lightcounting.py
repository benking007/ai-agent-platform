#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LightCounting 光模块市场免费新闻稿
来源：https://www.lightcounting.com/ 首页列出的 Research Notes（/research-note/）。
旧的 /news/、/insights/、/our-research-notes 已下线，页面正文是 "Page not found"。

Cloudflare 保护处理：
  1. 先另存 HTML：
       python scripts/tech.py lightcounting save --url https://www.lightcounting.com/ --out downloads/lc_news.html
  2. 再解析：
       python scripts/tech.py lightcounting transceiver --file downloads/lc_news.html
"""

from __future__ import annotations

import os
import re
from html import unescape
from urllib.parse import urljoin

from . import common

NAME = "LightCounting"
LIST_URL = "https://www.lightcounting.com/"

SEGMENTS = {
    "transceiver": ("transceiver", "optical module", "pluggable", "400g", "800g", "1.6t"),
    "datacenter":  ("data center", "datacenter", "hyperscale", "ai", "gpu interconnect"),
    "cpo":         ("cpo", "co-packaged optics", "silicon photonics", "photonic"),
    "telecom":     ("telecom", "5g fronthaul", "midhaul", "coherent"),
    "speed":       ("800g", "1.6t", "1.6 t", "400g", "200g"),
    "all":         ("market", "billion", "forecast", "optical"),
}

_CF_HINT = (
    "LightCounting 被 Cloudflare 拦截。请先另存 HTML：\n"
    f"  python scripts/tech.py lightcounting save --url {LIST_URL} --out downloads/lc_news.html\n"
    "然后用 --file 解析：\n"
    "  python scripts/tech.py lightcounting transceiver --file downloads/lc_news.html"
)


def save(url=None, out_path=None):
    """用本机 Chrome 另存 LightCounting news HTML。"""
    url = url or LIST_URL
    if not out_path:
        out_path = os.path.join(common.SKILL_DIR, "downloads", "lc_news.html")
    info = common.save_html_chrome(url, out_path)
    return [info], {
        "url": url,
        "note": "Playwright 调本机 Chrome 另存 HTML；解析用 lightcounting <segment> --file",
    }


def _load(url=None, file_path=None):
    if file_path:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(), file_path
    url = url or LIST_URL
    try:
        html = common.http_get_text(url)
    except Exception as e:
        raise RuntimeError(f"{_CF_HINT}\n(原始错误: {e})") from e
    if "Just a moment" in html or "cf-browser-verification" in html.lower():
        raise RuntimeError(_CF_HINT)
    return html, url


def _extract_articles(html, base_url="https://www.lightcounting.com", limit=60):
    found = []
    for href, title in re.findall(
        r'href="(https?://www\.lightcounting\.com/research-note/[^"?#]+)"'
        r'[^>]*>\s*(?:<[^>]+>)*\s*([^<]{10,200})',
        html, flags=re.I | re.S,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if len(title) > 8:
            found.append((href, title))

    for href, title in re.findall(
        r'href="(/research-note/[^"?#]+)"'
        r'[^>]*>\s*(?:<[^>]+>)*\s*([^<]{10,200})',
        html, flags=re.I | re.S,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if len(title) > 8:
            found.append((urljoin(base_url, href), title))

    seen = set()
    out = []
    for url, title in found:
        if url in seen:
            continue
        seen.add(url)
        out.append((url, title))
        if len(out) >= limit:
            break
    return out


def _article_text(html):
    """取正文栏。整页 strip 会先扫到导航，正则和摘要都会落在导航上。"""
    m = re.search(r'<div class="col-8 col-12-medium">(.*)', html, flags=re.S)
    chunk = m.group(1) if m else html
    chunk = re.split(r'id="footer-wrapper"', chunk, maxsplit=1)[0]
    text = common.strip_tags(chunk)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def _parse_article(url):
    try:
        html = common.http_get_text(url)
    except Exception as e:
        return {"error": str(e)}
    if "Just a moment" in html:
        return {"error": "Cloudflare 拦截，详情页需手动另存"}

    text = _article_text(html)

    market_bn = None
    market_sentence = None
    mm = re.search(r".{0,120}\$\s*([0-9][0-9.,]+)\s*billion.{0,120}", text, flags=re.I | re.S)
    if mm:
        market_bn = common.to_float(mm.group(1))
        market_sentence = re.sub(r"\s+", " ", mm.group(0)).strip()

    cagr = None
    cm = re.search(r"CAGR\s+of\s+([0-9.]+)\s*%|([0-9.]+)\s*%\s+CAGR", text, flags=re.I)
    if cm:
        cagr = common.to_float(cm.group(1) or cm.group(2))

    forecast_year = None
    fy = re.search(r"by\s+(20[2-4]\d)", text, flags=re.I)
    if fy:
        forecast_year = fy.group(1)

    speeds = []
    for label, pat in (
        ("800G", r"800\s*G"),
        ("1.6T", r"1\.6\s*T"),
        ("400G", r"400\s*G"),
    ):
        for m in re.finditer(
            rf"{pat}[^.]{{0,90}}?\$([0-9][0-9.,]+)\s*billion|"
            rf"{pat}[^.]{{0,90}}?([0-9.]+)\s*%",
            text, flags=re.I,
        ):
            speeds.append({
                "speed": label,
                "usd_bn": common.to_float(m.group(1)) if m.group(1) else None,
                "pct": common.to_float(m.group(2)) if m.lastindex and m.group(2) else None,
                "snippet": m.group(0)[:160],
            })
            if len(speeds) >= 6:
                break

    cap = 20000
    return {
        "market_usd_bn": market_bn,
        "market_sentence": market_sentence,
        "cagr_pct": cagr,
        "forecast_year": forecast_year,
        "speeds": speeds,
        "text": text if len(text) <= cap else text[:cap] + "\n\n[正文已截断]",
    }


def news(segment="transceiver", limit=4, file_path=None):
    """从 LightCounting 获取光模块市场免费新闻稿。
    segment: transceiver | datacenter | cpo | telecom | speed | all
    file_path: 已另存的 HTML 文件路径（绕过 Cloudflare）
    """
    segment = segment.strip().lower()
    keys = SEGMENTS.get(segment, SEGMENTS["all"])

    html, src = _load(file_path=file_path)
    articles = _extract_articles(html)

    if not articles:
        return common.handoff_unparsed(
            html=html,
            stem="lc-list",
            url=src,
            reason="LightCounting 列表页正则未抽出文章链接，请阅读全文。",
        )

    picked = []
    seen = set()
    for url, title in articles:
        if url in seen:
            continue
        if any(k in title.lower() for k in keys):
            seen.add(url)
            picked.append((url, title))
        if len(picked) >= int(limit):
            break

    if not picked:
        listing = "\n".join(f"{title}\t{url}" for url, title in articles)
        return common.handoff_unparsed(
            html=html,
            text=listing,
            stem=f"lc-{segment}-list",
            url=src,
            reason=f"LightCounting 近期无 '{segment}' 相关新闻稿（共扫描 {len(articles)} 篇），请阅读列表全文。",
        )

    rows = []
    for url, title in picked:
        parsed = _parse_article(url)
        speeds = parsed.pop("speeds", []) or []
        if segment == "speed" and speeds:
            for sp in speeds:
                rows.append({
                    "source": "LightCounting",
                    "segment": segment,
                    "title": title,
                    "url": url,
                    "market_usd_bn": parsed.get("market_usd_bn"),
                    "cagr_pct": parsed.get("cagr_pct"),
                    "forecast_year": parsed.get("forecast_year"),
                    **sp,
                })
        else:
            rows.append({
                "source": "LightCounting",
                "segment": segment,
                "title": title,
                "url": url,
                **parsed,
                "speeds": speeds or None,
            })

    meta = {
        "endpoint": src,
        "segment": segment,
        "note": (
            "LightCounting Research Notes。每行 text 是正文。"
            "market_usd_bn 只是正文里第一处 $X billion，必须对照 market_sentence；原句不是市场规模就不要用这个字段，改从 text 里抽取。"
            "数字字段为空时，读 text，不要把空字段当成没有这个数。"
            "被 CF 拦截时：先 lightcounting save --out downloads/lc_news.html，再加 --file。"
        ),
        "count": len(rows),
    }
    return rows, meta
