#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Omdia 免费新闻稿 - 科技细分市场（光通信/AI基础设施/通信设备）
来源：https://omdia.tech.informa.com/pr

Cloudflare 保护处理：
  1. 先另存 HTML：
       python scripts/tech.py omdia save --url https://omdia.tech.informa.com/pr --out downloads/omdia_pr.html
  2. 再解析：
       python scripts/tech.py omdia optical --file downloads/omdia_pr.html
"""

from __future__ import annotations

import os
import re
from html import unescape
from urllib.parse import urljoin

from . import common

NAME = "Omdia-Tech"
LIST_URL = "https://omdia.tech.informa.com/pr"

SEGMENTS = {
    "optical":    ("optical", "transceiver", "photonic", "coherent", "datacom", "cpo"),
    "ai_infra":   ("ai", "artificial intelligence", "accelerator", "gpu", "llm",
                   "generative ai", "inferencing"),
    "telecom":    ("telecom", "5g", "ran", "network equipment", "oran",
                   "wireless", "mobile network"),
    "cloud":      ("cloud", "hyperscaler", "data center", "csp"),
    "smartphone": ("smartphone", "handset", "mobile phone"),
    "all":        ("market", "billion", "revenue", "shipment", "forecast"),
}

_CF_HINT = (
    "Omdia PR 被 Cloudflare 拦截。请先另存 HTML：\n"
    f"  python scripts/tech.py omdia save --url {LIST_URL} --out downloads/omdia_pr.html\n"
    "然后用 --file 解析：\n"
    "  python scripts/tech.py omdia optical --file downloads/omdia_pr.html"
)


def save(url=None, out_path=None):
    """用本机 Chrome 另存 Omdia PR 列表页 HTML。"""
    url = url or LIST_URL
    if not out_path:
        out_path = os.path.join(common.SKILL_DIR, "downloads", "omdia_pr.html")
    info = common.save_html_chrome(url, out_path)
    return [info], {
        "url": url,
        "note": "Playwright 调本机 Chrome 另存 HTML；解析用 omdia <segment> --file",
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


def _extract_articles(html, limit=80):
    found = []
    for href, title in re.findall(
        r'href="(/pr/\d{4}/[^"?#]+)"[^>]*>\s*([^<]{10,250})',
        html, flags=re.I,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if len(title) >= 10:
            found.append((urljoin("https://omdia.tech.informa.com", href), title))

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


def _parse_article(url):
    try:
        html = common.http_get_text(url)
    except Exception as e:
        return {"error": str(e)}
    if "Just a moment" in html:
        return {"error": "Cloudflare 拦截，详情页需手动另存"}

    text = common.strip_tags(html)

    market_bn = None
    mm = re.search(r"\$\s*([0-9][0-9.,]+)\s*billion", text, flags=re.I)
    if mm:
        market_bn = common.to_float(mm.group(1))

    shipments = None
    sm = re.search(r"([0-9][0-9.,]+)\s*million\s*(?:units?|devices?|shipments?)", text, flags=re.I)
    if sm:
        shipments = common.to_float(sm.group(1))

    yoy = None
    ym = re.search(
        r"(grew?|increased?|rose|declined?|fell|down|up)\s+(?:by\s*)?([0-9.]+)\s*%",
        text, flags=re.I,
    )
    if ym:
        yoy = common.to_float(ym.group(2))
        if ym.group(1).lower() in ("declined", "fell", "down"):
            yoy = -abs(yoy) if yoy else None

    cagr = None
    cm = re.search(r"CAGR\s+of\s+([0-9.]+)\s*%|([0-9.]+)\s*%\s+CAGR", text, flags=re.I)
    if cm:
        cagr = common.to_float(cm.group(1) or cm.group(2))

    q = None
    qm = re.search(r"([1-4]Q\s*20\d{2}|Q[1-4]\s*20\d{2}|20\d{2}\s*Q[1-4])", text[:500], flags=re.I)
    if qm:
        q = re.sub(r"\s+", "", qm.group(1))

    paras = [p.strip() for p in text.split("\n") if len(p.strip()) > 60]
    summary = paras[0][:300] if paras else ""

    return {
        "quarter": q,
        "market_usd_bn": market_bn,
        "shipments_mn": shipments,
        "yoy_pct": yoy,
        "cagr_pct": cagr,
        "summary": summary,
    }


def pr(segment="optical", limit=4, file_path=None):
    """从 Omdia 获取科技细分市场免费新闻稿。
    segment: optical | ai_infra | telecom | cloud | smartphone | all
    file_path: 已另存的 HTML 文件路径（绕过 Cloudflare）
    """
    segment = segment.strip().lower()
    keys = SEGMENTS.get(segment, SEGMENTS["all"])

    html, src = _load(file_path=file_path)
    articles = _extract_articles(html)

    if not articles:
        return common.handoff_unparsed(
            html=html,
            stem="omdia-list",
            url=src,
            reason="Omdia PR 列表页正则未抽出文章链接，请阅读全文。",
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
            stem=f"omdia-{segment}-list",
            url=src,
            reason=f"Omdia PR 近期无 '{segment}' 相关新闻稿（共扫描 {len(articles)} 篇），请阅读列表全文。",
        )

    rows = []
    for url, title in picked:
        parsed = _parse_article(url)
        rows.append({
            "source": "Omdia",
            "segment": segment,
            "title": title,
            "url": url,
            **parsed,
        })

    meta = {
        "endpoint": src,
        "segment": segment,
        "note": (
            "Omdia 官方免费新闻稿（Canalys 已并入 Omdia）。"
            "被 CF 拦截时：先 omdia save --out downloads/omdia_pr.html，再加 --file。"
        ),
        "count": len(rows),
    }
    return rows, meta
