#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jon Peddie Research 免费新闻稿：PC 独立显卡（AIB）出货与市占；文中若写 data center GPU boards 一并抽出。
列表：https://www.jonpeddie.com/news/
注意：JPR 主体是 PC 显卡，不是训练用加速卡完整序列。
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import urljoin

from . import common

NAME = "JPR"
LIST = "https://www.jonpeddie.com/news/"


_TITLE_KEYS = ("gpu", "aib", "graphics", "ai processor", "aip", "accelerator")


def _want(title):
    t = title.lower()
    return any(k in t for k in _TITLE_KEYS)


def _list(limit=20):
    html = common.http_get_text(LIST)
    found = []
    for href, title in re.findall(
        r'href="(https?://www\.jonpeddie\.com/news/[^"#?]+)"[^>]*>\s*([^<]{12,200})',
        html, flags=re.I,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if _want(title) or _want(href):
            found.append((href, title if len(title) > 8 else href.rsplit("/", 1)[-1]))
    for href, title in re.findall(
        r'href="(/news/[^"#?]+)"[^>]*>\s*([^<]{12,200})',
        html, flags=re.I,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if _want(title) or _want(href):
            found.append((urljoin("https://www.jonpeddie.com", href), title if len(title) > 8 else href))
    for title, href in re.findall(
        r"<h2[^>]*>(.*?)</h2>[\s\S]{0,400}?href=\"(https?://www\.jonpeddie\.com/news/[^\"#?]+)\"",
        html, flags=re.I,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if _want(title):
            found.append((href, title))
    for href, title in re.findall(
        r'href="(https?://www\.jonpeddie\.com/news/[^"#?]+)"[^>]*>\s*<h2[^>]*>(.*?)</h2>',
        html, flags=re.I | re.S,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if _want(title):
            found.append((href, title))
    seen, out = set(), []
    for url, title in found:
        if url in seen:
            continue
        seen.add(url)
        out.append((url, title))
        if len(out) >= int(limit):
            break
    return out, html


def news(limit=4):
    picked, html = _list(max(12, int(limit) * 3))
    picked = picked[: int(limit)]
    if not picked:
        return common.handoff_unparsed(
            html=html,
            stem="jpr-gpu-list",
            url=LIST,
            reason="Jon Peddie /news 正则未抽出 GPU/AIB 稿，请阅读列表全文。",
        )
    rows = []
    for url, title in picked:
        html = common.http_get_text(url)
        text = common.strip_tags(html)
        q = None
        qm = re.search(r"Q([1-4])[’']?(20\d{2}|\d{2})", title + " " + text, flags=re.I)
        if qm:
            y = qm.group(2)
            if len(y) == 2:
                y = "20" + y
            q = f"{y}Q{qm.group(1)}"
        ship = None
        sm = re.search(
            r"([0-9][0-9.,]*)\s*million\s+units",
            text, flags=re.I,
        )
        if sm:
            ship = common.to_float(sm.group(1))
        dc = None
        dm = re.search(
            r"data center GPU boards?[^.]{0,40}?"
            r"([0-9.]+)\s*%",
            text, flags=re.I,
        )
        if dm:
            dc = common.to_float(dm.group(1))
        vendors = []
        for name in ("Nvidia", "NVIDIA", "AMD", "Intel"):
            for m in re.finditer(rf"{name}[^.]{{0,80}}?([0-9.]+)\s*%", text, flags=re.I):
                vendors.append({"vendor": name.upper() if name.lower() != "amd" else "AMD",
                                "share_pct": common.to_float(m.group(1))})
                break
        base = {
            "source": "Jon Peddie Research",
            "quarter": q,
            "title": title,
            "url": url,
            "aib_shipments_mn": ship,
            "datacenter_gpu_board_qoq_pct": dc,
        }
        if not vendors:
            rows.append({**base, "vendor": None, "share_pct": None})
        else:
            seen_v = set()
            for v in vendors:
                if v["vendor"] in seen_v:
                    continue
                seen_v.add(v["vendor"])
                rows.append({**base, "vendor": v["vendor"], "share_pct": v["share_pct"]})
    if not any(r.get("aib_shipments_mn") is not None or r.get("share_pct") is not None for r in rows):
        url, title = picked[0]
        html = common.http_get_text(url)
        return common.handoff_unparsed(
            html=html,
            stem="jpr-gpu",
            url=url,
            reason="Jon Peddie 稿正则未抽出出货/市占，请阅读全文。",
        )
    meta = {
        "endpoint": LIST,
        "note": (
            "JPR 免费 news：PC AIB 或 AI Processor 稿里的出货/市占。"
            "不是 Omdia/IDC 训练加速卡完整序列。"
        ),
        "count": len(rows),
    }
    return rows, meta
