#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dell'Oro Group 免费季度新闻稿
来源：https://www.delloro.com/news/
数据：电信设备（RAN/核心网/传输）、企业网络（以太网交换机/无线LAN）、数据中心网络
注意：只爬免费摘要 press release，不含 Dell'Oro 付费数据库。
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import urljoin

from . import common

NAME = "Dell'Oro"
LIST_URL = "https://www.delloro.com/news/"

SEGMENTS = {
    "telecom":   ("telecom", "ran", "radio access", "core network", "5g", "mobile core"),
    "network":   ("ethernet switch", "enterprise network", "wireless lan", "wlan", "wi-fi"),
    "datacenter":("data center", "datacenter", "400g", "800g", "optical"),
    "switch":    ("ethernet switch", "data center switch", "800g", "1.6t",
                  "infiniband", "infini band", "ai networking"),
    "all":       ("market", "quarterly", "revenue", "q1", "q2", "q3", "q4"),
}

VENDORS_TELECOM = (
    "Ericsson|Nokia|Huawei|ZTE|Samsung|Cisco|Juniper|Arista|HPE|Dell|"
    "Extreme|Commscope|Mavenir|Rakuten|NEC"
)


def _list_articles(limit=30):
    html = common.http_get_text(LIST_URL)
    if "Just a moment" in html or "cf-browser-verification" in html.lower():
        raise RuntimeError(
            "Dell'Oro 被 Cloudflare 拦截。不要用浏览器标识重试。"
            "在技能根目录执行：python scripts/tech.py ai save "
            f"--url {LIST_URL} --out downloads/delloro_news.html，然后阅读该 HTML。"
        )
    found = []
    for href, title in re.findall(
        r'href="(https?://www\.delloro\.com/news/[^"?#]+)"[^>]*>\s*([^<]{10,200})',
        html, flags=re.I | re.S,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if len(title) < 8:
            continue
        found.append((href, title))
    # 也匹配相对路径
    for href, title in re.findall(
        r'href="(/news/[^"?#]+)"[^>]*>\s*([^<]{10,200})',
        html, flags=re.I | re.S,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if len(title) < 8:
            continue
        found.append((urljoin("https://www.delloro.com", href), title))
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
        r"(?:market|revenue|spending|total)[^.]*?\$([0-9][0-9.,]+)\s*billion",
        text, flags=re.I,
    )
    if mm:
        market = common.to_float(mm.group(1))
    # 同比
    yoy = None
    ym = re.search(
        r"(grew?|increased?|rose|declined?|fell|contracted?|up|down)\s+(?:by\s*)?([0-9.]+)\s*%",
        text, flags=re.I,
    )
    if ym:
        yoy = common.to_float(ym.group(2))
        if ym.group(1).lower() in ("declined", "fell", "contracted", "down"):
            yoy = -abs(yoy) if yoy is not None else None
    # 厂商市占
    vendors = []
    for m in re.finditer(rf"({VENDORS_TELECOM})", text, flags=re.I):
        win = text[m.end(): m.end() + 300]
        sm = re.search(r"([0-9.]+)\s*%", win, flags=re.I)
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


def quarterly(segment="telecom", limit=3):
    """从 Dell'Oro Group 获取季度市场新闻稿。"""
    segment = segment.strip().lower()
    keys = SEGMENTS.get(segment, SEGMENTS["all"])
    articles, html = _list_articles(60)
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
            stem=f"delloro-{segment}-list",
            url=LIST_URL,
            reason=f"Dell'Oro 近期无 '{segment}' 相关新闻稿，请阅读列表全文。",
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
                "source": "Dell'Oro Group",
                "segment": segment,
                "quarter": q,
                "title": title,
                "url": url,
                "error": str(e),
            })
            continue
        base = {
            "source": "Dell'Oro Group",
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
            "Dell'Oro Group 免费季度摘要。"
            "telecom = RAN+核心网+传输；network = 企业以太网+WLAN；"
            "switch = 数据中心交换/800G/InfiniBand 免费稿。"
            "不含 Dell'Oro 付费数据库。"
        ),
        "count": len(rows),
    }
    return rows, meta
