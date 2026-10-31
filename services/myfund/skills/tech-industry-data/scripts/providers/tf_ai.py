#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TrendForce presscenter 免费稿：液冷渗透、CoWoS 产能、HBM 供需、PCB 产值。
列表：https://www.trendforce.com/presscenter/news/Semiconductors
只解析 /presscenter/ 免费稿，不是付费 Research。
"""

from __future__ import annotations

import re
from html import unescape

from . import common

NAME = "TrendForce-AI"
LISTS = (
    "https://www.trendforce.com/presscenter/news/Semiconductors",
    "https://www.trendforce.com/presscenter/news/Semiconductors?page=2",
    "https://www.trendforce.com/presscenter/news/Semiconductors?page=3",
    "https://www.trendforce.com/presscenter/news/Semiconductors?page=4",
    "https://www.trendforce.com/presscenter/",
    "https://www.trendforce.com/news/",
    "https://www.trendforce.com/news/page/2/",
    "https://www.trendforce.com/news/page/3/",
)

SEGMENTS = {
    "cooling": ("liquid cooling", "liquid-cooled", "cold plate", "cdu"),
    "cowos": ("cowos", "co-wos", "co-pos", "advanced packaging"),
    "hbm": ("hbm", "hbm3", "hbm4", "high bandwidth memory"),
    "pcb": ("pcb", "hdi", "substrate", "abf", "copper clad"),
}


def _list(limit=80):
    found = []
    for list_url in LISTS:
        html = common.http_get_text(list_url)
        for href in re.findall(
            r'href="((?:https://www\.trendforce\.com)?/(?:presscenter/news|news)/\d{4}[-/]\d{2}[-/]\d{2}[^"]+)"',
            html, flags=re.I,
        ):
            url = href if href.startswith("http") else "https://www.trendforce.com" + href
            pos = html.find(href)
            snippet = html[pos: pos + 500]
            sm = re.search(r"<strong>(.*?)</strong>", snippet, flags=re.I | re.S)
            if not sm:
                sm = re.search(r">([^<]{16,180})</a>", snippet, flags=re.I)
            title = common.strip_tags(unescape(sm.group(1))).strip() if sm else ""
            if len(title) < 8:
                title = url.rsplit("/", 1)[-1]
            found.append((url.split("?")[0], title))
        for href in re.findall(r'href="(/presscenter/news/\d{8}-\d+\.html)"', html, flags=re.I):
            pos = html.find(href)
            snippet = html[pos: pos + 400]
            sm = re.search(r"<strong>(.*?)</strong>", snippet, flags=re.I | re.S)
            title = common.strip_tags(unescape(sm.group(1))).strip() if sm else href
            found.append(("https://www.trendforce.com" + href, title))
        for href in re.findall(
            r'href="(https://www\.trendforce\.com/news/20\d{2}/\d{2}/\d{2}/[^"?#]+)"',
            html, flags=re.I,
        ):
            slug = href.rstrip("/").rsplit("/", 1)[-1].replace("news-", "").replace("-", " ")
            found.append((href.split("?")[0], slug))
    seen, out = set(), []
    for url, title in found:
        if url in seen:
            continue
        seen.add(url)
        out.append((url, title))
        if len(out) >= int(limit):
            break
    return out


def _published(url, text):
    m = re.search(r"/presscenter/news/(20\d{2})(\d{2})(\d{2})-", url)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.search(r"/news/(20\d{2})/(\d{2})/(\d{2})/", url)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.search(r"(\d{1,2}\s+\w+\s+20\d{2})", text)
    return m.group(1) if m else None


def _metrics(segment, text):
    items = []
    if segment == "cooling":
        for m in re.finditer(
            r"liquid cooling penetration[^.]{0,80}?([0-9.]+)\s*%"
            r"[^.]{0,40}?(20\d{2})",
            text, flags=re.I,
        ):
            items.append({
                "metric": "liquid_cooling_penetration_pct",
                "year": m.group(2),
                "value": common.to_float(m.group(1)),
                "unit": "%",
                "snippet": m.group(0)[:180],
            })
        for m in re.finditer(
            r"(?:projected to reach|reach|approach)\s+([0-9.]+)\s*%\s+in\s+(20\d{2})",
            text, flags=re.I,
        ):
            if not re.search(r"liquid cooling|penetration", text[max(0, m.start() - 120): m.start()], re.I):
                continue
            items.append({
                "metric": "liquid_cooling_penetration_pct",
                "year": m.group(2),
                "value": common.to_float(m.group(1)),
                "unit": "%",
                "snippet": m.group(0)[:180],
            })
        for m in re.finditer(
            r"(?:increase|rise) from (?:approximately\s*)?([0-9.]+)\s*% in (20\d{2})"
            r" to ([0-9.]+)\s*% in (20\d{2})",
            text, flags=re.I,
        ):
            items.append({
                "metric": "liquid_cooling_penetration_pct",
                "year": m.group(2),
                "value": common.to_float(m.group(1)),
                "unit": "%",
                "snippet": m.group(0)[:180],
            })
            items.append({
                "metric": "liquid_cooling_penetration_pct",
                "year": m.group(4),
                "value": common.to_float(m.group(3)),
                "unit": "%",
                "snippet": m.group(0)[:180],
            })
    elif segment == "cowos":
        for m in re.finditer(
            r"(?:TSMC[’']?s?\s+)?(?:monthly\s+)?CoWoS capacity[^.]{0,60}?"
            r"([0-9][0-9,]*)\s*(?:to|-|–)\s*([0-9][0-9,]*)\s*wafers",
            text, flags=re.I,
        ):
            items.append({
                "metric": "tsmc_cowos_wafers_per_month",
                "year": None,
                "value_low": common.to_float(m.group(1)),
                "value_high": common.to_float(m.group(2)),
                "unit": "wafers/month",
                "snippet": m.group(0)[:180],
            })
        for m in re.finditer(
            r"OSAT[^.]{0,50}?([0-9][0-9,]*)\s*(?:to|-|–)\s*([0-9][0-9,]*)\s*wafers",
            text, flags=re.I,
        ):
            items.append({
                "metric": "osat_cowos_wafers_per_month",
                "year": None,
                "value_low": common.to_float(m.group(1)),
                "value_high": common.to_float(m.group(2)),
                "unit": "wafers/month",
                "snippet": m.group(0)[:180],
            })
        for m in re.finditer(
            r"supply[- ]demand gap[^.]{0,40}?([0-9.]+)\s*%"
            r"[^.]{0,40}?([0-9.]+)\s*%",
            text, flags=re.I,
        ):
            items.append({
                "metric": "cowos_supply_demand_gap_pct",
                "year": None,
                "value": common.to_float(m.group(1)),
                "value_to": common.to_float(m.group(2)),
                "unit": "%",
                "snippet": m.group(0)[:180],
            })
        for m in re.finditer(
            r"industry capacity[^.]{0,40}?([0-9][0-9,]*)\s*wafers",
            text, flags=re.I,
        ):
            items.append({
                "metric": "industry_cowos_wafers_per_month",
                "year": None,
                "value": common.to_float(m.group(1)),
                "unit": "wafers/month",
                "snippet": m.group(0)[:180],
            })
        for m in re.finditer(
            r"CoWoS[^.]{0,50}?(?:expand|growth|grow|surge|double)[^.]{0,40}?"
            r"(?:by\s+)?(?:over\s+)?([0-9.]+)\s*%[^.]{0,20}?(20\d{2})?",
            text, flags=re.I,
        ):
            items.append({
                "metric": "cowos_capacity_change_pct",
                "year": m.group(2),
                "value": common.to_float(m.group(1)),
                "unit": "%",
                "snippet": m.group(0)[:180],
            })
        for m in re.finditer(
            r"CoWoS[^.]{0,40}?double[^.]{0,20}?(20\d{2})",
            text, flags=re.I,
        ):
            items.append({
                "metric": "cowos_capacity_double_by",
                "year": m.group(1),
                "value": 2.0,
                "unit": "multiple",
                "snippet": m.group(0)[:180],
            })
    elif segment == "hbm":
        for m in re.finditer(
            r"HBM wafer input[^.]{0,80}?([0-9.]+)\s*%[^.]{0,40}?(20\d{2})",
            text, flags=re.I,
        ):
            items.append({
                "metric": "hbm_share_of_dram_wafer_pct",
                "year": m.group(2),
                "value": common.to_float(m.group(1)),
                "unit": "%",
                "snippet": m.group(0)[:180],
            })
        for m in re.finditer(
            r"HBM bit (?:supply|shipments?)[^.]{0,80}?"
            r"([0-9.]+)\s*%[^.]{0,30}?(20\d{2}|YoY|yoy)",
            text, flags=re.I,
        ):
            items.append({
                "metric": "hbm_bit_supply_or_yoy",
                "year": m.group(2) if m.group(2).startswith("20") else None,
                "value": common.to_float(m.group(1)),
                "unit": "%",
                "snippet": m.group(0)[:180],
            })
        for m in re.finditer(
            r"HBM bit shipments are projected to grow by ([0-9.]+)\s*(?:–|-|to)\s*([0-9.]+)\s*%",
            text, flags=re.I,
        ):
            items.append({
                "metric": "hbm_bit_shipment_yoy_pct",
                "year": None,
                "value_low": common.to_float(m.group(1)),
                "value_high": common.to_float(m.group(2)),
                "unit": "%",
                "snippet": m.group(0)[:180],
            })
    elif segment == "pcb":
        for m in re.finditer(
            r"(?:global )?PCB (?:market|revenue|industry)[^.]{0,60}?"
            r"(?:US\$|USD|\$)\s*([0-9][0-9.]*)\s*billion",
            text, flags=re.I,
        ):
            items.append({
                "metric": "pcb_market_usd_bn",
                "year": None,
                "value": common.to_float(m.group(1)),
                "unit": "USD bn",
                "snippet": m.group(0)[:180],
            })
        for m in re.finditer(
            r"(HDI|substrate|high-layer|18[- ]layer)[^.]{0,50}?"
            r"(CAGR|grow)[^.]{0,30}?([0-9.]+)\s*%",
            text, flags=re.I,
        ):
            items.append({
                "metric": "pcb_subsegment_cagr_pct",
                "year": None,
                "value": common.to_float(m.group(3)),
                "unit": "%",
                "subsegment": m.group(1),
                "snippet": m.group(0)[:180],
            })
    return items


def press(segment="cooling", limit=4):
    segment = (segment or "cooling").lower()
    keys = SEGMENTS.get(segment)
    if not keys:
        raise SystemExit("[错误] 子命令为 cooling | cowos | hbm | pcb")
    articles = _list(80)
    picked = []
    for url, title in articles:
        blob = f"{title} {url}".lower()
        if any(k in blob for k in keys):
            picked.append((url, title))
        if len(picked) >= int(limit):
            break
    if not picked:
        listing = "\n".join(f"{title}\t{url}" for url, title in articles)
        html = common.http_get_text(LISTS[0])
        return common.handoff_unparsed(
            html=html,
            text=listing,
            stem=f"tf-ai-{segment}-list",
            url=LISTS[0],
            reason=f"TrendForce 近页无 {segment} 新闻稿，请阅读列表全文判断。",
        )

    rows = []
    for url, title in picked:
        if not title or len(title) < 8:
            title = url.rstrip("/").rsplit("/", 1)[-1].replace("news-", "").replace("-", " ")
        html = common.http_get_text(url)
        text = common.strip_tags(html)
        pub = _published(url, text)
        items = _metrics(segment, text)
        if not items:
            continue
        for it in items:
            rows.append({
                "source": "TrendForce presscenter",
                "segment": segment,
                "published": pub,
                "title": title,
                "url": url,
                **it,
            })
    seen, uniq = set(), []
    for r in rows:
        k = (r.get("metric"), r.get("year"), r.get("value"), r.get("value_low"), r.get("url"))
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    rows = uniq
    if not rows:
        url, title = picked[0]
        html = common.http_get_text(url)
        return common.handoff_unparsed(
            html=html,
            stem=f"tf-ai-{segment}",
            url=url,
            reason=f"TrendForce {segment} 稿正则未抽出数字，请阅读全文。",
        )
    meta = {
        "endpoint": LISTS[0],
        "segment": segment,
        "note": (
            "TrendForce 免费 presscenter，不是付费 Research。"
            "液冷渗透是 AI 芯片口径；CoWoS 是晶圆月产能；HBM 是晶圆投入/位元供给占比。"
            ""
        ),
        "count": len(rows),
    }
    return rows, meta
