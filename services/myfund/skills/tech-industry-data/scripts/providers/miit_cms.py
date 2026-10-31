#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工信部栏目列表。页面本身不含稿件链接，列表在 jpaas build/unit 接口里。"""

from __future__ import annotations

import json
import re
from html import unescape
from urllib.parse import urlencode

from . import common

UNIT = "https://www.miit.gov.cn/api-gateway/jpaas-publish-server/front/page/build/unit"


def column_articles(column_url, title_contains, limit=12):
    html = common.http_get_text(column_url)
    m = re.search(r'queryData="(\{[^"]+\})"', html)
    if not m:
        return []
    params = json.loads(m.group(1).replace("'", '"'))
    raw = common.http_get_text(
        UNIT + "?" + urlencode(params),
        headers={"Referer": column_url},
    )
    body = json.loads(raw)["data"]["html"]
    items = []
    seen = set()
    for href, title in re.findall(r'href="([^"]+)"[^>]*title="([^"]+)"', body):
        title = unescape(title).strip()
        if title_contains not in title:
            continue
        url = href if href.startswith("http") else "https://www.miit.gov.cn" + href
        if url in seen:
            continue
        seen.add(url)
        items.append({"url": url, "title": title})
        if len(items) >= int(limit):
            break
    return items
