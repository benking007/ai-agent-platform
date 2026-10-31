#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Synergy Research Group 免费季度新闻稿
来源：https://www.srgresearch.com/articles
数据：云计算基础设施市场（IaaS/PaaS/Hosted Private Cloud）、超大规模数据中心、企业网络
注意：只爬免费摘要，不含 Synergy 付费数据库。
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import urljoin

from . import common

NAME = "Synergy"
LIST_URL = "https://www.srgresearch.com/articles"

SEGMENTS = {
    "cloud":       ("cloud infrastructure", "cloud service", "cloud market", "hyperscale"),
    "datacenter":  ("data center", "datacenter", "hyperscale", "colocation"),
    "network":     ("enterprise network", "network equipment", "ethernet switch", "wireless lan"),
    "all":         ("market", "quarterly", "q1", "q2", "q3", "q4"),
}

CLOUD_VENDORS = "Amazon|AWS|Microsoft|Azure|Google|Alibaba|Huawei|IBM|Oracle|Salesforce"


def _list_articles(limit=30):
    html = common.http_get_text(LIST_URL)
    if "Just a moment" in html or "cf-browser-verification" in html.lower():
        raise RuntimeError(f"Synergy Research 被 Cloudflare 拦截。请用浏览器打开 {LIST_URL}")
    found = []
    # 抓取文章链接
    for href, title in re.findall(
        r'href="(/articles/[^"?#]+)"[^>]*>\s*(?:<[^>]+>)*\s*([^<]{10,200})',
        html, flags=re.I | re.S,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if len(title) < 10:
            continue
        url = urljoin("https://www.srgresearch.com", href)
        found.append((url, title))
    seen = set()
    out = []
    for url, title in found:
        if url in seen:
            continue
        seen.add(url)
        out.append((url, title))
        if len(out) >= limit:
            break
    return out, html


def _parse_article(url):
    html = common.http_get_text(url)
    if "Just a moment" in html:
        raise RuntimeError("Cloudflare 拦截")
    text = common.strip_tags(html)
    # 市场规模
    market = None
    mm = re.search(
        r"(?:market|revenue|spending)[^.]*?\$([0-9][0-9.,]+)\s*billion",
        text, flags=re.I,
    )
    if mm:
        market = common.to_float(mm.group(1))
    # 同比
    yoy = None
    ym = re.search(
        r"(grew?|increased?|rose|declined?|fell|down|up)\s+(?:by\s*)?([0-9.]+)\s*%"
        r"(?:[^.]*?(?:year[- ]over[- ]year|YoY|y/y))?",
        text, flags=re.I,
    )
    if ym:
        yoy = common.to_float(ym.group(2))
        if ym.group(1).lower() in ("declined", "declined", "fell", "down"):
            yoy = -abs(yoy) if yoy is not None else None
    # 厂商市占
    vendors = []
    for m in re.finditer(rf"({CLOUD_VENDORS})", text, flags=re.I):
        win = text[m.end(): m.end() + 300]
        sm = re.search(r"([0-9.]+)\s*%\s*(?:market share|share|of the market)?", win, flags=re.I)
        if sm:
            vendors.append({"vendor": m.group(1), "share_pct": common.to_float(sm.group(1))})
    seen_v = set()
    uniq_v = []
    for v in vendors:
        k = v["vendor"].lower()
        if k not in seen_v and v["share_pct"] is not None:
            seen_v.add(k)
            uniq_v.append(v)
    return market, yoy, uniq_v


def quarterly(segment="cloud", limit=3):
    """从 Synergy Research Group 获取季度市场新闻稿。"""
    segment = segment.strip().lower()
    keys = SEGMENTS.get(segment, SEGMENTS["all"])
    articles, html = _list_articles(50)
    picked = []
    for url, title in articles:
        blob = title.lower()
        if any(k in blob for k in keys):
            picked.append((url, title))
        if len(picked) >= int(limit):
            break
    if not picked:
        listing = "\n".join(f"{title}\t{url}" for url, title in articles)
        return common.handoff_unparsed(
            html=html,
            text=listing,
            stem=f"synergy-{segment}-list",
            url=LIST_URL,
            reason=f"Synergy Research 近期无 '{segment}' 相关新闻稿，请阅读列表全文。",
        )
    rows = []
    for url, title in picked:
        q = None
        qm = re.search(r"Q([1-4])\s*(20\d{2})|(20\d{2})\s*Q([1-4])", title, flags=re.I)
        if qm:
            if qm.group(1):
                q = f"{qm.group(2)}Q{qm.group(1)}"
            else:
                q = f"{qm.group(3)}Q{qm.group(4)}"
        try:
            market, yoy, vendors = _parse_article(url)
        except Exception as e:
            rows.append({
                "source": "Synergy Research",
                "segment": segment,
                "quarter": q,
                "title": title,
                "url": url,
                "error": str(e),
            })
            continue
        base = {
            "source": "Synergy Research",
            "segment": segment,
            "quarter": q,
            "title": title,
            "url": url,
            "market_usd_bn": market,
            "yoy_pct": yoy,
        }
        if not vendors:
            rows.append({**base, "vendor": None, "share_pct": None})
        else:
            for v in vendors:
                rows.append({**base, "vendor": v["vendor"], "share_pct": v["share_pct"]})
    meta = {
        "endpoint": LIST_URL,
        "segment": segment,
        "note": (
            "Synergy Research Group 免费摘要。市场规模单位：十亿美元。"
            "cloud = IaaS/PaaS + Hosted Private Cloud。"
            "不含 Synergy Tracker 付费数据库。"
        ),
        "count": len(rows),
    }
    return rows, meta
