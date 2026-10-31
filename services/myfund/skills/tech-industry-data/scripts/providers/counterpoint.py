#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Counterpoint Research 免费新闻稿
来源：https://www.counterpointresearch.com/press-release/ (WP REST)
数据：智能手机季度出货量与市占、折叠屏、XR等细分
注意：只爬免费 press-release，不含 Counterpoint Market Monitor 付费库。
"""

from __future__ import annotations

import re
from html import unescape

from . import common

NAME = "Counterpoint"

# Counterpoint 网站 WP REST 端点
CP_WP = "https://www.counterpointresearch.com/wp-json/wp/v2/posts"
CP_LIST = "https://www.counterpointresearch.com/press-release/"

SEGMENTS = {
    "smartphone": ("smartphone", "handset", "mobile phone"),
    "foldable":   ("foldable",),
    "xr":         ("xr", "ar", "vr", "headset", "vision pro"),
    "pc":         ("pc market", "personal computer", "laptop"),
    "wearable":   ("wearable", "smartwatch", "tws"),
    "all":        ("market",),
}

VENDORS_PHONE = (
    "Samsung|Apple|Xiaomi|OPPO|Vivo|Huawei|Motorola|Realme|OnePlus|Transsion|"
    "Nokia|Honor|Google|Sony|LG|TCL"
)


def _plain(html):
    return common.strip_tags(unescape(html or ""))


def _quarter(blob):
    m = re.search(r"\b([1-4])Q\s*(20\d{2}|\d{2})\b", blob, flags=re.I)
    if m:
        yr = m.group(2)
        if len(yr) == 2:
            yr = "20" + yr
        return f"{yr}Q{m.group(1)}"
    m = re.search(r"\bQ([1-4])\s*(20\d{2})\b", blob, flags=re.I)
    if m:
        return f"{m.group(2)}Q{m.group(1)}"
    return None


def _parse_article(html, title):
    text = _plain(html)
    # 总量
    total = None
    tm = re.search(
        r"(?:shipped?|sales?|shipments?)[^.]*?([0-9][0-9.,]+)\s*million\s*units?",
        text, flags=re.I,
    )
    if tm:
        total = common.to_float(tm.group(1))
    # 同比
    yoy = None
    ym = re.search(
        r"(grew|increased|declined|fell|dropped|up|down)\s+(?:by\s*)?([0-9.]+)\s*%"
        r"(?:\s*(?:year[- ]over[- ]year|YoY|y/y))?",
        text, flags=re.I,
    )
    if ym:
        yoy = common.to_float(ym.group(2))
        if ym.group(1).lower() in ("declined", "fell", "dropped", "down"):
            yoy = -abs(yoy) if yoy is not None else None
    # 厂商市占（从 HTML 表格或文本）
    vendors = []
    for table in re.findall(r"<table[\s\S]*?</table>", html, flags=re.I):
        blob = table.lower()
        if "share" not in blob and "shipment" not in blob:
            continue
        for tr in re.findall(r"<tr[\s\S]*?</tr>", table, flags=re.I):
            cells = [
                re.sub(r"\s+", " ", common.strip_tags(unescape(c)).replace("\xa0", " ")).strip()
                for c in re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", tr, flags=re.I)
            ]
            cells = [c for c in cells if c]
            if len(cells) < 2:
                continue
            name = cells[0].strip().lstrip("0123456789. ")
            low = name.lower()
            if low in ("brand", "oem", "vendor", "company", "others"):
                continue
            share = common.to_float(cells[-1]) if len(cells) >= 2 else None
            ship = common.to_float(cells[1]) if len(cells) >= 3 else None
            if name and share is not None:
                vendors.append({"vendor": name, "shipments_mn": ship, "share_pct": share})
        if vendors:
            break
    # 文本中提取
    if not vendors:
        for m in re.finditer(rf"({VENDORS_PHONE})", text, flags=re.I):
            win = text[m.end(): m.end() + 300]
            sm = re.search(r"(?:share|market share)[^\d]{0,20}([0-9.]+)\s*%", win, flags=re.I)
            if sm:
                vendors.append({"vendor": m.group(1), "share_pct": common.to_float(sm.group(1)),
                                "shipments_mn": None})
    seen = set()
    uniq = []
    for v in vendors:
        k = v["vendor"].lower()
        if k not in seen:
            seen.add(k)
            uniq.append(v)
    return total, yoy, uniq


def press_releases(segment="smartphone", limit=4):
    """从 Counterpoint Research 获取季度市场新闻稿。"""
    segment = segment.strip().lower()
    keys = SEGMENTS.get(segment, SEGMENTS["all"])

    # 先尝试 WP REST
    rows = []
    try:
        posts = common.http_get_json(
            CP_WP,
            params={
                "per_page": 50,
                "orderby": "date",
                "order": "desc",
                "_fields": "id,date,slug,link,title,content",
            },
        )
        if not isinstance(posts, list):
            raise RuntimeError("非列表")
    except Exception:
        posts = []

    picked = []
    for p in posts:
        title = unescape((p.get("title") or {}).get("rendered") or "")
        slug = p.get("slug") or ""
        blob = f"{title} {slug}".lower()
        if not any(k in blob for k in keys):
            continue
        if segment in ("smartphone", "pc") and "global" not in blob and "worldwide" not in blob:
            continue
        picked.append(p)
        if len(picked) >= int(limit):
            break

    if not picked:
        listing = "\n".join(
            unescape((p.get("title") or {}).get("rendered") or "") + "\t" + (p.get("link") or "")
            for p in posts[:50]
        )
        html = common.http_get_text(CP_LIST)
        return common.handoff_unparsed(
            html=html,
            text=listing,
            stem=f"cp-{segment}-list",
            url=CP_LIST,
            reason=f"Counterpoint 近期无全球 {segment} 市场新闻稿，请阅读列表全文。",
        )

    for p in picked:
        title = unescape((p.get("title") or {}).get("rendered") or "")
        html = (p.get("content") or {}).get("rendered") or ""
        total, yoy, vendors = _parse_article(html, title)
        q = _quarter(title + " " + common.strip_tags(html)[:500])
        base = {
            "source": "Counterpoint Research",
            "segment": segment,
            "quarter": q,
            "published": (p.get("date") or "")[:10] or None,
            "title": re.sub(r"\s+", " ", title).strip(),
            "url": p.get("link"),
            "market_mn": total,
            "yoy_pct": yoy,
        }
        if not vendors:
            rows.append({**base, "vendor": None, "shipments_mn": total, "share_pct": None})
        else:
            for v in vendors:
                rows.append({**base, "vendor": v["vendor"],
                             "shipments_mn": v.get("shipments_mn"), "share_pct": v["share_pct"]})

    meta = {
        "endpoint": CP_WP,
        "segment": segment,
        "note": (
            "Counterpoint Research 官方免费 press-release。"
            "出货量单位：百万台。不含 Market Monitor 付费库终值。"
        ),
        "count": len(rows),
    }
    return rows, meta
