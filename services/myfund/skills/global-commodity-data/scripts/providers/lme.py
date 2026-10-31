#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LME 库存月度汇总 Excel（stocks-summary）。Chrome 新窗口过验证，与 OPEC 同一套。"""

from __future__ import annotations

import os
import re
from urllib.parse import urljoin

from . import common

NAME = "lme"
PAGE = "https://www.lme.com/en/market-data/reports-and-data/warehouse-and-stocks-reports/stocks-summary"
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
FILE_RE = re.compile(r"stocks-(" + "|".join(MONTHS) + r")-(\d{4})\.xlsx", re.I)


def _files(html):
    found = {}
    for h in re.findall(r'href="([^"]+)"', html, flags=re.I):
        m = FILE_RE.search(h)
        if m:
            found[(int(m.group(2)), MONTHS.index(m.group(1).lower()))] = urljoin(
                "https://www.lme.com", h.replace("&amp;", "&")
            )
    return found


def stocks(out_dir=None, file_path=None):
    if file_path:
        rows = common.read_workbook_grids(file_path)
        return rows, {"file": file_path, "mode": "local", "sheets": [r["sheet"] for r in rows]}
    if not out_dir:
        raise SystemExit("[错误] lme stocks 必须 --out 或 --file")
    picked = {}

    def pick_url(html):
        files = _files(html)
        if not files:
            return None
        year, month = max(files)
        picked["year"], picked["month"], picked["url"] = year, month, files[(year, month)]
        return picked["url"]

    html, dest, url = common.chrome_list_download(PAGE, out_dir, pick_url)
    if not dest:
        return common.handoff_unparsed(
            html=html,
            stem="lme-stocks-list",
            url=PAGE,
            reason="LME stocks-summary 页未找到 stocks-<月>-<年>.xlsx，请阅读页面全文定位下载口。",
        )
    common.assert_xlsx(dest, url)
    rows = common.read_workbook_grids(dest)
    return rows, {
        "url": url,
        "file": dest,
        "period": f"{picked['year']}-{picked['month'] + 1:02d}",
        "sheets": [r["sheet"] for r in rows],
    }
