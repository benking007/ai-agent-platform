#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GSMA Intelligence 免费报告/新闻稿
来源：https://www.gsma.com/newsroom/press-releases/

Cloudflare 保护处理：
  1. 先另存 HTML：
       python scripts/tech.py gsma save --url https://www.gsma.com/newsroom/press-releases/ --out downloads/gsma_news.html
  2. 再解析：
       python scripts/tech.py gsma 5g --file downloads/gsma_news.html
"""

from __future__ import annotations

import os
import re
from html import unescape
from urllib.parse import urljoin

from . import common

NAME = "GSMA"
NEWSROOM_URL = "https://www.gsma.com/newsroom/press-releases/"
ME_REPORT_URL = "https://www.gsma.com/solutions-and-impact/connectivity/gsma-intelligence/mobile-economy/"

SEGMENTS = {
    "5g":        ("5g", "fifth generation", "5g connections", "5g subscriptions"),
    "mobile":    ("mobile subscriber", "mobile connection", "total connection",
                  "mobile economy", "smartphone adoption"),
    "coverage":  ("network coverage", "population coverage", "5g coverage"),
    "all":       ("gsma", "mobile", "billion", "connection", "subscriber"),
}

_CF_HINT = (
    "GSMA newsroom 被 Cloudflare 拦截。请先另存 HTML：\n"
    f"  python scripts/tech.py gsma save --url {NEWSROOM_URL} --out downloads/gsma_news.html\n"
    "然后用 --file 解析：\n"
    "  python scripts/tech.py gsma 5g --file downloads/gsma_news.html"
)


def save(url=None, out_path=None):
    """用本机 Chrome 另存 GSMA newsroom HTML。"""
    url = url or NEWSROOM_URL
    if not out_path:
        out_path = os.path.join(common.SKILL_DIR, "downloads", "gsma_news.html")
    info = common.save_html_chrome(url, out_path)
    return [info], {
        "url": url,
        "note": "Playwright 调本机 Chrome 另存 HTML；解析用 gsma <segment> --file",
    }


def _load(url=None, file_path=None):
    if file_path:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(), file_path
    url = url or NEWSROOM_URL
    try:
        html = common.http_get_text(url)
    except Exception as e:
        raise RuntimeError(f"{_CF_HINT}\n(原始错误: {e})") from e
    if "Just a moment" in html or "cf-browser-verification" in html.lower():
        raise RuntimeError(_CF_HINT)
    return html, url


def _extract_articles(html, limit=60):
    found = []
    for href, title in re.findall(
        r'href="(https?://www\.gsma\.com/newsroom/press-releases/[^"?#]+)"'
        r'[^>]*>\s*(?:<[^>]+>)*\s*([^<]{10,250})',
        html, flags=re.I | re.S,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if len(title) >= 10:
            found.append((href, title))

    for href, title in re.findall(
        r'href="(/newsroom/press-releases/[^"?#]+)"'
        r'[^>]*>\s*(?:<[^>]+>)*\s*([^<]{10,250})',
        html, flags=re.I | re.S,
    ):
        title = unescape(common.strip_tags(title)).strip()
        if len(title) >= 10:
            found.append((urljoin("https://www.gsma.com", href), title))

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

    connections_bn = None
    cm = re.search(
        r"([0-9][0-9.,]+)\s*billion\s*(?:5G\s*)?(?:connections?|subscriptions?|subscribers?)",
        text, flags=re.I,
    )
    if cm:
        connections_bn = common.to_float(cm.group(1))

    forecast_year = None
    fy = re.search(r"by\s+(20[3-4]\d)", text, flags=re.I)
    if fy:
        forecast_year = fy.group(1)

    growth = None
    gm = re.search(r"(grew?|increased?|reached?)[^.]*?([0-9.]+)\s*%", text, flags=re.I)
    if gm:
        growth = common.to_float(gm.group(2))

    paras = [p.strip() for p in text.split("\n") if len(p.strip()) > 80]
    summary = paras[0][:300] if paras else ""

    return {
        "connections_bn": connections_bn,
        "forecast_year": forecast_year,
        "growth_pct": growth,
        "summary": summary,
    }


def reports(segment="5g", limit=4, file_path=None):
    """从 GSMA newsroom 获取5G/移动通信相关免费新闻稿。
    segment: 5g | mobile | coverage | all
    file_path: 已另存的 HTML 文件路径（绕过 Cloudflare）
    """
    segment = segment.strip().lower()
    keys = SEGMENTS.get(segment, SEGMENTS["all"])

    html, src = _load(file_path=file_path)
    articles = _extract_articles(html)
    if not articles:
        return common.handoff_unparsed(
            html=html,
            stem="gsma-list",
            url=src,
            reason="GSMA 列表页正则未抽出文章链接，请阅读全文。",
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
            stem=f"gsma-{segment}-list",
            url=src,
            reason=f"GSMA 近期无 '{segment}' 相关新闻稿（共扫描 {len(articles)} 篇），请阅读列表全文。",
        )

    rows = []
    for url, title in picked:
        parsed = _parse_article(url)
        rows.append({
            "source": "GSMA Intelligence",
            "segment": segment,
            "title": title,
            "url": url,
            **parsed,
        })

    meta = {
        "endpoint": src,
        "segment": segment,
        "note": (
            "GSMA 官方免费新闻稿摘要。"
            "connections_bn = 连接数（十亿）；forecast_year = 预测目标年。"
            "被 CF 拦截时：先 gsma save --out downloads/gsma_news.html，再加 --file 参数。"
        ),
        "count": len(rows),
    }
    return rows, meta
