#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SIA 月度全球半导体销售新闻稿（WSTS 编制，五区，3MMA）。"""

from __future__ import annotations

import re

from . import common

NAME = "sia"
WP = "https://www.semiconductors.org/wp-json/wp/v2/posts"
LIST = "https://www.semiconductors.org/policies/tax/market-data/"

REGIONS = ("Americas", "Europe", "Japan", "China", "Asia Pacific/All Other")


def _posts(search="Global Semiconductor Sales", per_page=20):
    payload = common.http_get_json(
        WP,
        params={"search": search, "per_page": int(per_page), "orderby": "date", "order": "desc"},
    )
    if not isinstance(payload, list):
        raise RuntimeError("SIA WordPress REST 未返回文章列表")
    return payload


def _plain(post):
    html = (post.get("content") or {}).get("rendered") or ""
    return common.strip_tags(html), html, (post.get("title") or {}).get("rendered") or "", post.get("link")


def _period_from_text(text, title):
    months = {
        "january": "01",
        "february": "02",
        "march": "03",
        "april": "04",
        "may": "05",
        "june": "06",
        "july": "07",
        "august": "08",
        "september": "09",
        "october": "10",
        "november": "11",
        "december": "12",
    }
    blob = title + " " + text
    m = re.search(
        r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{4})",
        blob,
        flags=re.I,
    )
    if not m:
        return None
    return f"{m.group(2)}-{months[m.group(1).lower()]}"


def _parse_post(post):
    text, html, title, link = _plain(post)
    period = _period_from_text(text, title)
    total = None
    m = re.search(r"global semiconductor sales were \$([0-9.]+)\s+billion", text, flags=re.I)
    if m:
        total = common.to_float(m.group(1))
    mom = None
    yoy = None
    mm = re.search(r"increase of ([0-9.]+)% compared to the", text, flags=re.I)
    if mm:
        mom = common.to_float(mm.group(1))
    yy = re.search(r"([0-9.]+)% more than the", text, flags=re.I)
    if yy:
        yoy = common.to_float(yy.group(1))
    pdfs = re.findall(r"https://www\.semiconductors\.org/wp-content/uploads/[^\"']+GSR[^\"']+\.pdf", html, flags=re.I)
    regions = []
    chunk = text.split("Regionally", 1)[1] if "Regionally" in text else ""
    chunk = chunk.split("For comprehensive")[0]
    yoy_chunk = chunk.split("Month-to-month")[0]
    mm_chunk = chunk.split("Month-to-month", 1)[1] if "Month-to-month" in chunk else ""
    for name in REGIONS:
        rec = {"region": name}
        ym = re.search(re.escape(name) + r" \(([0-9.]+)%\)", yoy_chunk)
        if ym:
            rec["yoy_pct"] = common.to_float(ym.group(1))
        nm = re.search(re.escape(name) + r" \(([0-9.]+)%\)", mm_chunk)
        if nm:
            rec["mom_pct"] = common.to_float(nm.group(1))
        if rec.get("yoy_pct") is not None or rec.get("mom_pct") is not None:
            regions.append(rec)
    return {
        "period": period,
        "title": common.strip_tags(title),
        "usd_bn": total,
        "mom_pct": mom,
        "yoy_pct": yoy,
        "regions": regions,
        "url": link,
        "pdf": pdfs[0] if pdfs else None,
        "basis": "3mma",
        "date": (post.get("date") or "")[:10],
    }


def latest_pdf_url():
    rows, _ = listing(1)
    pdf = rows[0].get("pdf") if rows else None
    if not pdf:
        raise RuntimeError("SIA 最新月度稿没有 GSR PDF")
    return pdf


def listing(limit=12):
    posts = _posts(per_page=max(int(limit), 10))
    rows = []
    for post in posts[: int(limit)]:
        parsed = _parse_post(post)
        rows.append(
            {
                "period": parsed["period"],
                "title": parsed["title"],
                "usd_bn": parsed["usd_bn"],
                "mom_pct": parsed["mom_pct"],
                "yoy_pct": parsed["yoy_pct"],
                "url": parsed["url"],
                "pdf": parsed["pdf"],
                "date": parsed["date"],
                "basis": "3mma",
            }
        )
    return rows, {"endpoint": WP, "count": len(rows)}


def monthly(period=None):
    posts = _posts(per_page=20)
    parsed_list = [_parse_post(p) for p in posts]
    hit = None
    if period:
        want = period.strip()
        if re.fullmatch(r"\d{4}-\d{2}", want):
            for p in parsed_list:
                if p["period"] == want:
                    hit = p
                    break
        if hit is None:
            raise RuntimeError(f"SIA 未找到 {period} 的月度销售稿")
    else:
        hit = parsed_list[0] if parsed_list else None
    if not hit or hit["usd_bn"] is None:
        post = posts[0] if posts else {}
        text, html, _, link = _plain(post) if post else ("", "", "", WP)
        return common.handoff_unparsed(
            html=html or None,
            text=text,
            stem="sia-monthly",
            url=link or WP,
            reason="SIA 新闻稿未解析出全球销售额，请阅读全文。",
        )
    rows = [
        {
            "period": hit["period"],
            "region": "World",
            "usd_bn": hit["usd_bn"],
            "mom_pct": hit["mom_pct"],
            "yoy_pct": hit["yoy_pct"],
            "basis": "3mma",
        }
    ]
    for r in hit["regions"]:
        rows.append(
            {
                "period": hit["period"],
                "region": r["region"],
                "usd_bn": None,
                "mom_pct": r.get("mom_pct"),
                "yoy_pct": r.get("yoy_pct"),
                "basis": "3mma",
            }
        )
    return rows, {
        "url": hit["url"],
        "pdf": hit["pdf"],
        "title": hit["title"],
        "basis": "3mma",
        "note": "SIA 月度数字是 WSTS 三月移动平均，五区（China 单列）",
        "count": len(rows),
    }
