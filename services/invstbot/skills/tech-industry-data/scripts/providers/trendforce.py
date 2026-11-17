#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TrendForce 官方 presscenter 免费新闻稿：代工/DRAM/NAND/HBM 市占。"""

from __future__ import annotations

import re

from . import common

NAME = "trendforce"
LIST = "https://www.trendforce.com/presscenter/news/Semiconductors"
RSS = "https://www.trendforce.com/feed/Semiconductors.html"
RSS_NEWS = "https://www.trendforce.com/feed/news.html"

# 选稿：标题必须像「环节市占/营收排名」，不要用邻近品类凑。
SEGMENT_RULES = {
    "foundry": {
        "need": ("foundry", "foundries"),
        "prefer": ("top 10 foundr", "top ten foundr", "foundry revenue", "foundries revenue", "wafer foundry"),
        "exclude": ("fabless", "ic design"),
    },
    "dram": {
        "need": ("dram",),
        "prefer": ("dram industry", "dram revenue", "dram ranking", "dram brand"),
        "exclude": ("nand flash brand", "enterprise ssd"),
    },
    "nand": {
        "need": ("nand flash", "nand industry"),
        "prefer": ("nand flash brand", "nand flash revenue", "nand ranking", "top five nand", "top 5 nand"),
        "exclude": ("enterprise ssd", "client ssd", "ssd vendor"),
    },
    "hbm": {
        "need": ("hbm",),
        "prefer": ("hbm market share", "hbm ranking", "hbm revenue", "hbm industry", "hbm supplier"),
        "exclude": ("cowos", "foundry revenue"),
    },
}

VENDORS = (
    ("TSMC", r"\bTSMC\b"),
    ("Samsung", r"\bSamsung\b"),
    ("SK hynix", r"\bSK[\s-]*hynix\b"),
    ("Micron", r"\bMicron\b"),
    ("SMIC", r"\bSMIC\b"),
    ("UMC", r"\bUMC\b"),
    ("GlobalFoundries", r"\bGlobalFoundries\b|\bGlobal Foundries\b"),
    ("Intel", r"\bIntel(?:\s+Foundry)?\b"),
    ("Kioxia", r"\bKioxia\b"),
    ("SanDisk", r"\bSanDisk\b"),
    ("Nanya", r"\bNanya\b"),
    ("Winbond", r"\bWinbond\b"),
    ("CXMT", r"\bCXMT\b"),
    ("PSMC", r"\bPSMC\b"),
    ("HuaHong", r"\bHuaHong\b|\bHua\s*Hong\b"),
    ("Nexchip", r"\bNexchip\b"),
    ("Tower", r"\bTower(?:\s+Semiconductor)?\b"),
    ("VIS", r"\bVIS\b"),
    ("Vanguard", r"\bVanguard\b"),
)

GROWTH = re.compile(
    r"(?:qoq|yoy|year[- ]on[- ]year|quarter[- ]on[- ]quarter|sequential)",
    re.I,
)


def _plain_title(raw):
    t = common.strip_tags(raw or "")
    return re.sub(r"\s+", " ", t).strip()


def _add_article(out, seen, url, title):
    if not url or url in seen:
        return
    if "/presscenter/news/" not in url:
        return
    if not re.search(r"/\d{8}-\d+\.html", url):
        return
    seen.add(url)
    out.append((url, _plain_title(title) or url))


def _list_urls(limit=40):
    found = []
    seen = set()
    try:
        html = common.http_get_text(LIST)
    except Exception:
        html = ""
    for href, title in re.findall(
        r'href="(/presscenter/news/\d{8}-\d+\.html)"[^>]*>\s*<strong>(.*?)</strong>',
        html,
        flags=re.I | re.S,
    ):
        _add_article(found, seen, "https://www.trendforce.com" + href, title)
    if len(found) < 8:
        for href, title in re.findall(
            r'href="(/presscenter/news/\d{8}-\d+\.html)"[^>]*>.*?([\w][^<]{20,180})',
            html,
            flags=re.I | re.S,
        ):
            _add_article(found, seen, "https://www.trendforce.com" + href, title)
    for rss in (RSS, RSS_NEWS):
        try:
            xml = common.http_get_text(rss)
        except Exception:
            continue
        for block in re.findall(r"<item\b[^>]*>(.*?)</item>", xml, flags=re.I | re.S):
            link = re.search(r"<link>\s*(https?://[^<\s]+)\s*</link>", block, flags=re.I)
            title = re.search(r"<title>(.*?)</title>", block, flags=re.I | re.S)
            if not link:
                continue
            _add_article(found, seen, link.group(1).strip(), title.group(1) if title else "")
    found = found[: max(int(limit), 40)]
    return found


def _title_score(segment, title):
    rules = SEGMENT_RULES[segment]
    t = (title or "").lower()
    if any(k in t for k in rules["exclude"]):
        return -100
    if not any(k in t for k in rules["need"]):
        return -1
    score = 1
    if any(k in t for k in rules["prefer"]):
        score += 8
    if any(k in t for k in ("market share", "ranking", "revenue", "top 10", "top ten", "top five", "top 5")):
        score += 4
    if "price" in t and "revenue" not in t and "brand" not in t:
        score -= 3
    return score


def _pick_articles(segment, limit):
    articles = _list_urls(60)
    listing = "\n".join(f"{title}\t{url}" for url, title in articles)
    ranked = []
    for url, title in articles:
        score = _title_score(segment, title)
        if score <= 0:
            continue
        ranked.append((score, url, title))
    ranked.sort(key=lambda x: -x[0])
    picked = [(url, title) for _, url, title in ranked[: int(limit)]]
    return picked, listing


def _share_from_window(window):
    if not window:
        return None
    cands = []
    for m in re.finditer(r"([0-9]+(?:\.[0-9]+)?)\s*%\s*(?:market\s+)?share", window, flags=re.I):
        cands.append((m.start(), common.to_float(m.group(1)), m.group(0)))
    for m in re.finditer(
        r"(?:market\s+)?share(?:\s+\w+){0,8}?\s+(?:of|at|to|further(?:\s+to)?|reached|was|is)?\s*"
        r"([0-9]+(?:\.[0-9]+)?)\s*%",
        window,
        flags=re.I,
    ):
        cands.append((m.start(), common.to_float(m.group(1)), m.group(0)))
    for m in re.finditer(r"capturing\s+a\s+([0-9]+(?:\.[0-9]+)?)\s*%\s*(?:market\s+)?share", window, flags=re.I):
        cands.append((m.start(), common.to_float(m.group(1)), m.group(0)))
    scored = []
    for pos, val, blob in cands:
        if val is None:
            continue
        around = window[max(0, pos - 24) : pos + len(blob) + 24]
        if GROWTH.search(around) and "share" not in around.lower():
            continue
        if val > 100:
            continue
        scored.append((pos, val))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0])
    return scored[0][1]


def _parse_table_shares(html):
    rows = []
    for table in re.findall(r"<table[\s\S]*?</table>", html, flags=re.I):
        blob = table.lower()
        if "market share" not in blob and "share" not in blob:
            continue
        for tr in re.findall(r"<tr[\s\S]*?</tr>", table, flags=re.I):
            cells = [
                re.sub(r"\s+", " ", common.strip_tags(c)).strip()
                for c in re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", tr, flags=re.I)
            ]
            cells = [c for c in cells if c]
            if len(cells) < 2:
                continue
            name = cells[1] if cells[0].isdigit() and len(cells) > 1 else cells[0]
            share = None
            for c in cells:
                if "%" in c:
                    share = common.to_float(c)
                    if share is not None:
                        break
            vendor = None
            for canon, pat in VENDORS:
                if re.search(pat, name, flags=re.I):
                    vendor = canon
                    break
            if vendor and share is not None:
                rows.append({"vendor": vendor, "share_pct": share})
        if rows:
            break
    return rows


def _article_body(text):
    for needle in (
        "TrendForce’s latest",
        "TrendForce's latest",
        "According to TrendForce",
        "TrendForce’s latest investigation",
        "TrendForce's latest investigation",
        "TrendForce’s latest research",
        "TrendForce's latest research",
        "TrendForce’s latest findings",
        "TrendForce's latest findings",
        "Among major foundries",
        "TSMC maintained",
        "TSMC benefited",
    ):
        i = text.find(needle)
        if i >= 200:
            return text[i:]
    return text


def _parse_shares(text, html=None):
    rows = []
    if html:
        rows.extend(_parse_table_shares(html))
    body = _article_body(text)
    for canon, pat in VENDORS:
        for m in re.finditer(pat, body, flags=re.I):
            window = body[m.end() : m.end() + 1400]
            share = None
            for size in (420, 800, 1400):
                share = _share_from_window(body[m.end() : m.end() + size])
                if share is not None:
                    break
            if share is None:
                continue
            rows.append({"vendor": canon, "share_pct": share})
            break
    seen = set()
    uniq = []
    for r in rows:
        k = r["vendor"].lower()
        if k in seen or r["share_pct"] is None:
            continue
        seen.add(k)
        uniq.append(r)
    uniq.sort(key=lambda r: r["share_pct"] or 0, reverse=True)
    return uniq


def share(segment="foundry", limit=4):
    key = segment.strip().lower()
    if key not in SEGMENT_RULES:
        raise SystemExit("[错误] share --segment 为 foundry|dram|nand|hbm")
    picked, listing = _pick_articles(key, limit)
    if not picked:
        return common.handoff_unparsed(
            text=listing or "(列表为空)",
            stem=f"tf-{key}-list",
            url=LIST,
            reason=f"近页无 {key} 市占/营收排名稿。请阅读列表判断是否有可打开的原文。",
        )
    rows = []
    handoff_all = []
    for url, title in picked:
        html = common.http_get_text(url)
        text = common.strip_tags(html)
        date_m = re.search(r"/presscenter/news/(\d{8})-", url)
        period = date_m.group(1) if date_m else None
        q = None
        qm = re.search(r"([1-4]Q2\d|2Q2\d|Q[1-4]\s*20\d{2})", title + " " + text)
        if qm:
            q = qm.group(1).replace(" ", "")
        shares = _parse_shares(text, html)
        revenue = None
        rm = re.search(r"(?:revenue|combined revenue)[^.]*?US\$([0-9.,]+)\s*billion", text, flags=re.I)
        if rm:
            revenue = common.to_float(rm.group(1))
        if not shares:
            recs, _ = common.handoff_unparsed(
                text=text,
                html=html,
                stem=f"tf-{key}-{period or 'na'}",
                url=url,
                reason=f"未抽出 {key} 市占，请阅读全文。标题: {title}",
            )
            handoff_all.extend(recs)
            continue
        for s in shares:
            rows.append(
                {
                    "segment": key,
                    "quarter": q,
                    "published": period,
                    "title": title,
                    "url": url,
                    "vendor": s["vendor"],
                    "share_pct": s["share_pct"],
                    "industry_usd_bn": revenue,
                }
            )
    if rows:
        return rows, {
            "page": LIST,
            "rss": RSS,
            "segment": key,
            "note": "免费新闻稿摘要，不是付费数据库；nand 不含 enterprise SSD 稿",
            "count": len(rows),
        }
    if handoff_all:
        return handoff_all, {
            "handoff": True,
            "parse": "failed",
            "file": handoff_all[0].get("file"),
            "segment": key,
            "note": common.HANDOFF_NOTE,
            "count": 0,
        }
    return common.handoff_unparsed(
        text=listing,
        stem=f"tf-{key}-list",
        url=LIST,
        reason=f"未抽出 {key} 市占",
    )
