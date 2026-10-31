#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Yole Intelligence 免费新闻稿
来源：https://www.yolegroup.com/press-releases/
数据：光模块/CPO、功率半导体（SiC/GaN）、先进封装（CoWoS/Fan-Out）、MEMS、传感器

Cloudflare 保护处理：
  1. 先另存 HTML：
       python scripts/tech.py yole save --url https://www.yolegroup.com/press-releases/ --out downloads/yole_pr.html
  2. 再解析：
       python scripts/tech.py yole optical --file downloads/yole_pr.html --limit 4
"""

from __future__ import annotations

import os
import re
from html import unescape
from urllib.parse import urljoin

from . import common

NAME = "Yole"
PR_LIST = "https://www.yolegroup.com/press-releases/"
NEWS_LIST = "https://www.yolegroup.com/news/"

SEGMENTS = {
    "optical":    ("optical", "cpo", "silicon photonics", "photonic", "transceiver",
                   "optical module", "datacom", "ofc"),
    "power":      ("sic", "gan", "power semiconductor", "power device", "power electronics",
                   "wide bandgap", "wbg", "igbt"),
    "packaging":  ("advanced packaging", "cowos", "fan-out", "chiplet", "heterogeneous",
                   "3d ic", "2.5d", "hbm"),
    "mems":       ("mems", "sensor", "lidar", "radar", "inertial", "pressure sensor"),
    "compound":   ("compound semiconductor", "gaas", "inp", "rf", "rf semiconductor"),
    "all":        ("market", "billion", "forecast", "revenue", "cagr"),
}

_CF_HINT = (
    "Yole 网站被 Cloudflare 拦截。请先另存 HTML：\n"
    f"  python scripts/tech.py yole save --url {PR_LIST} --out downloads/yole_pr.html\n"
    "然后用 --file 解析：\n"
    "  python scripts/tech.py yole optical --file downloads/yole_pr.html"
)


def save(url=None, out_path=None):
    """用本机 Chrome 另存 Yole PR 列表页 HTML。"""
    url = url or PR_LIST
    if not out_path:
        out_path = os.path.join(common.SKILL_DIR, "downloads", "yole_pr.html")
    info = common.save_html_chrome(url, out_path)
    return [info], {
        "url": url,
        "note": "Playwright 调本机 Chrome 另存 HTML；解析用 yole <segment> --file",
    }


def _load(url=None, file_path=None):
    if file_path:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(), file_path
    if not url:
        url = PR_LIST
    try:
        html = common.http_get_text(url)
    except Exception as e:
        raise RuntimeError(f"{_CF_HINT}\n(原始错误: {e})") from e
    if "Just a moment" in html or "cf-browser-verification" in html.lower():
        raise RuntimeError(_CF_HINT)
    return html, url


def _extract_articles(html, base_url="https://www.yolegroup.com", limit=60):
    found = []
    for href, title in re.findall(
        r'href="(https?://www\.yolegroup\.com/(?:press-releases?|news|strategy-of-the-month|market-news)/[^"?#]+)"'
        r'[^>]*>\s*(?:<[^>]+>)*\s*([^<]{10,250})',
        html, flags=re.I | re.S,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if len(title) >= 10:
            found.append((href, title))

    for href, title in re.findall(
        r'href="(/(?:press-releases?|news|strategy-of-the-month)/[^"?#]+)"'
        r'[^>]*>\s*(?:<[^>]+>)*\s*([^<]{10,250})',
        html, flags=re.I | re.S,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if len(title) >= 10:
            found.append((urljoin(base_url, href), title))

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

    market_mn = None
    if market_bn is None:
        mm2 = re.search(r"\$\s*([0-9][0-9.,]+)\s*million", text, flags=re.I)
        if mm2:
            market_mn = common.to_float(mm2.group(1))

    cagr = None
    cm = re.search(r"CAGR\s+of\s+([0-9.]+)\s*%|([0-9.]+)\s*%\s+CAGR", text, flags=re.I)
    if cm:
        cagr = common.to_float(cm.group(1) or cm.group(2))

    years = re.findall(r"\b(20[2-4]\d)\b", text[:2000])
    base_year = years[0] if years else None
    target_year = years[-1] if len(years) > 1 else None

    paragraphs = [p.strip() for p in text.split("\n") if len(p.strip()) > 80]
    summary = paragraphs[0][:300] if paragraphs else ""

    return {
        "market_usd_bn": market_bn,
        "market_usd_mn": market_mn,
        "cagr_pct": cagr,
        "base_year": base_year,
        "target_year": target_year,
        "summary": summary,
    }


def press_releases(segment="optical", limit=4, file_path=None):
    """从 Yole Intelligence 获取指定细分市场的免费新闻稿。
    segment: optical | power | packaging | mems | compound | all
    file_path: 已另存的 HTML 文件路径（绕过 Cloudflare）
    """
    segment = segment.strip().lower()
    keys = SEGMENTS.get(segment, SEGMENTS["all"])

    html, src = _load(file_path=file_path)

    articles = _extract_articles(html)
    if not articles:
        return common.handoff_unparsed(
            html=html,
            stem="yole-list",
            url=src,
            reason="Yole 列表页正则未抽出文章链接，请阅读全文。",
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
            stem=f"yole-{segment}-list",
            url=src,
            reason=f"Yole 近期无 '{segment}' 相关新闻稿（共扫描 {len(articles)} 篇），请阅读列表全文。",
        )

    rows = []
    for url, title in picked:
        parsed = _parse_article(url)
        rows.append({
            "source": "Yole Intelligence",
            "segment": segment,
            "title": title,
            "url": url,
            **parsed,
        })

    meta = {
        "endpoint": src,
        "segment": segment,
        "note": (
            "Yole Intelligence 官方免费新闻稿摘要。"
            "market_usd_bn = 市场规模（十亿美元）；cagr_pct = 年复合增长率。"
            "被 CF 拦截时：先 yole save --out downloads/yole_pr.html，再加 --file 参数。"
        ),
        "count": len(rows),
    }
    return rows, meta
