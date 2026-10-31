#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
面板/显示行业出货量免费新闻稿
来源：
  - TrendForce DisplayPanels presscenter（面板出货量、价格）
  - Omdia Display PR（电视/显示器出货）
  - DSCC（Display Supply Chain Consultants，免费摘要）
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import urljoin

from . import common

NAME = "panel"

TF_LIST = "https://www.trendforce.com/presscenter/news/Display"
OMDIA_LIST = "https://omdia.tech.informa.com/pr"

# TrendForce 面板相关关键词
TF_SEGMENTS = {
    "tv":      ("tv", "television", "large-size", "tv panel"),
    "monitor": ("monitor", "it panel", "notebook panel"),
    "mobile":  ("smartphone panel", "mobile panel", "oled", "foldable"),
    "all":     ("panel", "display", "shipment", "lcd", "oled"),
}

VENDORS_DISPLAY = (
    "BOE|CSOT|AUO|Innolux|LG Display|Samsung Display|Sharp|Tianma|Visionox|"
    "EDO|HKC|CHOT|TCL CSOT"
)


def _tf_list(limit=30):
    html = common.http_get_text(TF_LIST)
    found = []
    # 先抓 URL，再从相邻 <strong> 提取标题
    for href in re.findall(r'href="(/presscenter/news/\d{8}-\d+\.html)"', html, flags=re.I):
        # 在 href 之后的 200 字符内找 <strong>标题
        pos = html.find(href)
        snippet = html[pos: pos + 300]
        sm = re.search(r'<strong>(.*?)</strong>', snippet, flags=re.I | re.S)
        title = common.strip_tags(unescape(sm.group(1))).strip() if sm else ""
        if len(title) < 8:
            continue
        found.append(("https://www.trendforce.com" + href, title))
    seen = set()
    out = []
    for url, title in found:
        if url in seen:
            continue
        seen.add(url)
        out.append((url, title))
        if len(out) >= int(limit):
            break
    return out, html


def _parse_tf_article(url, title):
    html = common.http_get_text(url)
    text = common.strip_tags(html)
    # 提取出货量
    total = None
    tm = re.search(
        r"(?:shipments?|total)[^.]*?([0-9][0-9.,]+)\s*million\s*(?:units?|pieces?)",
        text, flags=re.I,
    )
    if tm:
        total = common.to_float(tm.group(1))
    # 同比
    yoy = None
    ym = re.search(
        r"(?:grew|increased|rose|fell|declined|decreased|down|up)\s*(?:by\s*)?"
        r"([0-9.]+)\s*%\s*(?:year[- ]over[- ]year|YoY|y/y)",
        text, flags=re.I,
    )
    if ym:
        yoy = common.to_float(ym.group(1))
        if re.search(r"\b(?:fell|declined|decreased|down)\b", text[max(0, ym.start()-30):ym.start()], re.I):
            yoy = -abs(yoy) if yoy is not None else None
    # 季度期次
    q = None
    qm = re.search(r"([1-4]Q\s*20\d{2}|Q[1-4]\s*20\d{2}|20\d{2}\s*Q[1-4])", title + " " + text[:500])
    if qm:
        q = re.sub(r"\s+", "", qm.group(1))
    # 发布日期
    dm = re.search(r"/presscenter/news/(\d{8})-", url)
    published = dm.group(1) if dm else None
    # 厂商市占
    vendors = []
    for m in re.finditer(rf"({VENDORS_DISPLAY})", text, flags=re.I):
        window = text[m.end(): m.end() + 400]
        sm = re.search(r"(?:market share|share)[^\d]{0,30}([0-9.]+)\s*%", window, flags=re.I)
        if sm:
            vendors.append({"vendor": m.group(1), "share_pct": common.to_float(sm.group(1))})
    # 去重
    seen_v = set()
    uniq_v = []
    for v in vendors:
        k = v["vendor"].lower()
        if k not in seen_v and v["share_pct"] is not None:
            seen_v.add(k)
            uniq_v.append(v)
    return {
        "quarter": q,
        "published": published,
        "title": title,
        "url": url,
        "total_shipments_mn": total,
        "yoy_pct": yoy,
        "vendors": uniq_v,
    }


def trendforce(segment="all", limit=4):
    """从 TrendForce presscenter 获取面板出货新闻稿。"""
    keys = TF_SEGMENTS.get(segment.lower(), TF_SEGMENTS["all"])
    articles, html = _tf_list(40)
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
            stem=f"panel-tf-{segment}-list",
            url=TF_LIST,
            reason=f"TrendForce DisplayPanels 近页无 '{segment}' 面板出货新闻稿，请阅读列表全文。",
        )
    rows = []
    for url, title in picked:
        parsed = _parse_tf_article(url, title)
        if parsed["vendors"]:
            for v in parsed["vendors"]:
                rows.append({
                    "source": "TrendForce",
                    "segment": segment,
                    **{k: parsed[k] for k in ("quarter", "published", "title", "url",
                                               "total_shipments_mn", "yoy_pct")},
                    "vendor": v["vendor"],
                    "share_pct": v["share_pct"],
                })
        else:
            rows.append({
                "source": "TrendForce",
                "segment": segment,
                **{k: parsed[k] for k in ("quarter", "published", "title", "url",
                                           "total_shipments_mn", "yoy_pct")},
                "vendor": None,
                "share_pct": None,
            })
    meta = {
        "endpoint": TF_LIST,
        "segment": segment,
        "note": "TrendForce DisplayPanels 免费新闻稿，不含付费 Research 报告。出货量单位：百万片/台。",
        "count": len(rows),
    }
    return rows, meta


def omdia(segment="tv", limit=3):
    """从 Omdia newsroom 获取显示/TV 出货新闻稿。"""
    html = common.http_get_text(OMDIA_LIST)
    if "Just a moment" in html or "cf-browser-verification" in html.lower():
        raise RuntimeError(
            f"Omdia newsroom 被 Cloudflare 拦截。请用浏览器打开 {OMDIA_LIST}"
        )
    seg_keys = {
        "tv": ("tv", "television", "display"),
        "monitor": ("monitor", "display monitor"),
        "smartphone": ("smartphone", "mobile display", "oled"),
    }.get(segment.lower(), ("display",))

    found = []
    for href, title in re.findall(
        r'href="(/pr/\d{4}/[^"]+)"[^>]*>\s*([^<]{10,200})', html, flags=re.I
    ):
        title = unescape(common.strip_tags(title)).strip()
        if any(k in title.lower() for k in seg_keys):
            url = urljoin("https://omdia.tech.informa.com", href)
            found.append((url, title))
        if len(found) >= int(limit):
            break
    if not found:
        return common.handoff_unparsed(
            html=html,
            stem=f"panel-omdia-{segment}-list",
            url=OMDIA_LIST,
            reason=f"Omdia /pr 近页无 '{segment}' 显示相关新闻稿，请阅读列表全文。",
        )
    rows = []
    for url, title in found:
        try:
            detail = common.http_get_text(url)
            if "Just a moment" in detail:
                raise RuntimeError("Cloudflare 拦截")
            text = common.strip_tags(detail)
        except Exception as e:
            rows.append({
                "source": "Omdia",
                "segment": segment,
                "title": title,
                "url": url,
                "error": str(e),
            })
            continue
        total, yoy = None, None
        tm = re.search(r"([0-9][0-9.,]+)\s*million\s*(?:units?|sets?)", text, flags=re.I)
        if tm:
            total = common.to_float(tm.group(1))
        ym = re.search(r"(grew|declined|fell|rose)[^.]*?([0-9.]+)\s*%", text, flags=re.I)
        if ym:
            yoy = common.to_float(ym.group(2))
            if ym.group(1).lower() in ("declined", "fell"):
                yoy = -abs(yoy) if yoy else None
        q = None
        qm = re.search(r"([1-4]Q\s*20\d{2}|Q[1-4]\s*20\d{2})", title + " " + text[:400])
        if qm:
            q = re.sub(r"\s+", "", qm.group(1))
        rows.append({
            "source": "Omdia",
            "segment": segment,
            "quarter": q,
            "title": title,
            "url": url,
            "total_shipments_mn": total,
            "yoy_pct": yoy,
        })
    meta = {
        "endpoint": OMDIA_LIST,
        "segment": segment,
        "note": "Omdia 免费新闻稿。Canalys 已并入 Omdia。不含付费 Tracker 库。",
        "count": len(rows),
    }
    return rows, meta
