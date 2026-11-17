#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gartner 免费新闻稿：全球半导体营收排名与预测。不是 WSTS。"""

from __future__ import annotations

import os
import re
from html import unescape

from . import common

NAME = "gartner"
NEWSROOM = "https://www.gartner.com/en/newsroom"


def _plain(html):
    return common.strip_tags(unescape(html or ""))


def _cf_hint(url):
    return (
        f"Gartner 被 Cloudflare 拦截。先另存 HTML：python scripts/tech.py semi gartner save --url {url} "
        f"--out downloads/<slug>.html ，再 ranking/forecast --file"
    )


def save(url=None, out_path=None):
    if not url:
        raise SystemExit("[错误] gartner save 需 --url")
    if not out_path:
        slug = url.rstrip("/").split("/")[-1]
        if not slug.endswith(".html"):
            slug += ".html"
        out_path = os.path.join(common.SKILL_DIR, "downloads", slug)
    info = common.save_html_chrome(url, out_path)
    return [info], {
        "url": url,
        "note": "Playwright 调本机 Chrome 另存 HTML；解析用 ranking/forecast --file",
    }


def _load(url=None, file_path=None):
    if file_path:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(), file_path
    if not url:
        raise SystemExit(
            "[错误] gartner 需 --url 或 --file。目录 https://www.gartner.com/en/newsroom ，"
            "标题含 Worldwide Semiconductor Revenue"
        )
    try:
        html = common.http_get_text(url)
    except RuntimeError as e:
        if "Cloudflare" in str(e):
            raise RuntimeError(_cf_hint(url)) from e
        raise
    if "Just a moment" in html or "cf-browser-verification" in html.lower():
        raise RuntimeError(_cf_hint(url))
    return html, url


def _cells(tr):
    return [
        re.sub(r"\s+", " ", common.strip_tags(unescape(c)).replace("\xa0", " ")).strip()
        for c in re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", tr, flags=re.I)
    ]


def _year_from(blob):
    m = re.search(r"\b(20\d{2})\b", blob)
    return m.group(1) if m else None


def ranking(url=None, file_path=None):
    html, src = _load(url, file_path)
    title_m = re.search(r"<h1[^>]*>(.*?)</h1>", html, flags=re.I | re.S)
    title = common.strip_tags(title_m.group(1)) if title_m else src
    if "forecast" in title.lower():
        raise RuntimeError("这是预测稿。请用 gartner forecast")
    text = _plain(html)
    year = None
    ym = re.search(r"in\s+(20\d{2})", title, flags=re.I)
    if ym:
        year = ym.group(1)
    total = None
    tm = re.search(r"totaled\s+\$([0-9.,]+)\s+billion", text, flags=re.I)
    if tm:
        total = common.to_float(tm.group(1))
    yoy = None
    gm = re.search(r"(?:increase|grew|growth|declined|decrease)\s+of\s+([0-9.]+)%|(?:up|down)\s+([0-9.]+)%", text, flags=re.I)
    if gm:
        yoy = common.to_float(gm.group(1) or gm.group(2))
        if re.search(r"declined|decrease|down", gm.group(0), flags=re.I) and yoy is not None:
            yoy = -abs(yoy)
    prelim = bool(re.search(r"preliminary", text, flags=re.I))
    rows = []
    for table in re.findall(r"<table[\s\S]*?</table>", html, flags=re.I):
        blob = table.lower()
        if "vendor" not in blob and "total market" not in blob:
            continue
        for tr in re.findall(r"<tr[\s\S]*?</tr>", table, flags=re.I):
            cells = [c for c in _cells(tr) if c]
            if len(cells) < 4:
                continue
            name = re.sub(r"^\d+\.\s*", "", cells[2] if cells[0].isdigit() and len(cells) > 2 else cells[0])
            low = name.lower()
            if low in ("vendor", "company") or "rank" in low:
                continue
            if "total" in low:
                rev = common.to_float(cells[-4] if len(cells) >= 4 else cells[1])
                share = common.to_float(cells[-3] if len(cells) >= 3 else None)
                prev = common.to_float(cells[-2] if len(cells) >= 2 else None)
                gy = common.to_float(cells[-1])
                rows.append(
                    {
                        "year": year,
                        "vendor": "Total Market",
                        "revenue_usd_mn": rev,
                        "share_pct": share,
                        "prev_revenue_usd_mn": prev,
                        "yoy_pct": gy,
                        "preliminary": prelim,
                        "title": title,
                        "url": src,
                    }
                )
                continue
            if not cells[0].isdigit() and "others" not in low:
                continue
            # Rank, PrevRank, Vendor, Rev, Share, PrevRev, Growth
            if cells[0].isdigit() and len(cells) >= 7:
                vendor, rev, share, prev, gy = cells[2], cells[3], cells[4], cells[5], cells[6]
            elif len(cells) >= 5:
                vendor, rev, share, prev, gy = name, cells[1], cells[2], cells[3], cells[4]
            else:
                continue
            rows.append(
                {
                    "year": year,
                    "vendor": vendor,
                    "revenue_usd_mn": common.to_float(rev),
                    "share_pct": common.to_float(share),
                    "prev_revenue_usd_mn": common.to_float(prev),
                    "yoy_pct": common.to_float(gy),
                    "preliminary": prelim,
                    "title": title,
                    "url": src,
                }
            )
        if rows:
            break
    if not rows and total is not None:
        rows.append(
            {
                "year": year,
                "vendor": "Total Market",
                "revenue_usd_mn": total * 1000 if total < 10000 else total,
                "share_pct": 100.0,
                "prev_revenue_usd_mn": None,
                "yoy_pct": yoy,
                "preliminary": prelim,
                "title": title,
                "url": src,
            }
        )
    if not rows:
        return common.handoff_unparsed(
            html=html,
            text=text,
            stem="gartner-ranking",
            url=src,
            reason="Gartner 排名稿未解析到厂商表或全球营收，请阅读全文。",
        )
    return rows, {
        "url": src,
        "note": "免费新闻稿，preliminary/final 以稿件为准；不可与 WSTS 拼接",
        "count": len(rows),
    }


def forecast(url=None, file_path=None):
    html, src = _load(url, file_path)
    title_m = re.search(r"<h1[^>]*>(.*?)</h1>", html, flags=re.I | re.S)
    title = common.strip_tags(title_m.group(1)) if title_m else src
    if "forecast" not in title.lower() and "forecast" not in _plain(html)[:800].lower():
        raise RuntimeError("这不是预测稿。请用 gartner ranking")
    rows = []
    years = []
    for table in re.findall(r"<table[\s\S]*?</table>", html, flags=re.I):
        blob = common.strip_tags(table)
        if "memory" not in blob.lower() or "total" not in blob.lower():
            continue
        header = None
        for tr in re.findall(r"<tr[\s\S]*?</tr>", table, flags=re.I):
            cells = [c for c in _cells(tr) if c]
            if not cells:
                continue
            if header is None:
                ys = [c for c in cells if re.fullmatch(r"20\d{2}", c)]
                if ys:
                    years = ys
                    header = cells
                continue
            name = cells[0]
            vals = cells[1:]
            if name.lower() in ("",) or not vals:
                continue
            for i, y in enumerate(years):
                if i >= len(vals):
                    break
                rows.append(
                    {
                        "year": y,
                        "item": name,
                        "usd_bn": common.to_float(vals[i]),
                        "title": title,
                        "url": src,
                    }
                )
        if rows:
            break
    if not rows:
        return common.handoff_unparsed(
            html=html,
            text=_plain(html),
            stem="gartner-forecast",
            url=src,
            reason="Gartner 预测稿未解析到 Memory/Nonmemory/Total 表，请阅读全文。",
        )
    return rows, {
        "url": src,
        "note": "Gartner 预测，不是 WSTS 预测，不可拼接",
        "count": len(rows),
    }
