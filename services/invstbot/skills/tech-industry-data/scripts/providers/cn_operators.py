#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三大运营商季度运营数据。2025 年起不再披露月度用户数。"""

from __future__ import annotations

import re
from datetime import date
from html import unescape

from . import common

NAME = "CN-Operators"
MOBILE_XLS = "https://www.chinamobileltd.com/sc/ir/operation/gen_excel_quarterly.php?year={year}"
TELECOM_URL = "https://www.chinatelecom-h.com/sc/ir/kpi_quarterly.php"
UNICOM_URL = "https://www.chinaunicom.com.hk/sc/ir/operating.php?year={year}"

_QMAP = {"第一季度": "Q1", "第二季度": "Q2", "第三季度": "Q3", "第四季度": "Q4"}
_MOBILE_FIELDS = {
    "移动客户总数（亿户）": "mobile_users_100mn",
    "5G网络客户数（亿户）": "5g_users_100mn",
    "宽带联网客户总数（亿户）": "broadband_users_100mn",
    "物联网卡连接数（亿）": "iot_links_100mn",
    "营运收入（人民币亿元）": "revenue_100mn",
}


def _quarter_label(cell):
    text = re.sub(r"\s+", "", str(cell or ""))
    m = re.search(r"(20\d{2})年(第[一二三四]季度)", text)
    if not m:
        return None
    return f"{m.group(1)}{_QMAP[m.group(2)]}"


def _mobile(limit):
    import xlrd

    rows = []
    for year in range(date.today().year, date.today().year - 6, -1):
        raw, _, _ = common.http_get(MOBILE_XLS.format(year=year))
        if not raw.startswith(b"\xd0\xcf"):
            break
        book = xlrd.open_workbook(file_contents=raw)
        sh = book.sheet_by_index(0)
        headers = [None] * sh.ncols
        for r in range(sh.nrows):
            label = str(sh.cell_value(r, 0) or "").strip()
            q0 = _quarter_label(sh.cell_value(r, 1)) if sh.ncols > 1 else None
            if q0:
                headers = [_quarter_label(sh.cell_value(r, c)) for c in range(sh.ncols)]
                continue
            field = None
            for key, name in _MOBILE_FIELDS.items():
                if key in label.replace(" ", ""):
                    field = name
                    break
            if not field:
                continue
            for c, q in enumerate(headers):
                if not q or c == 0:
                    continue
                val = sh.cell_value(r, c)
                if val == "":
                    continue
                rows.append({
                    "source": "China Mobile IR",
                    "vendor": "中国移动",
                    "ticker": "0941.HK",
                    "period": q,
                    "field": field,
                    "value": common.to_float(val),
                    "url": MOBILE_XLS.format(year=year),
                })
        periods = []
        for row in rows:
            if row["period"] not in periods:
                periods.append(row["period"])
        if len(periods) >= int(limit):
            break
    if not rows:
        return None
    periods = []
    for row in sorted(rows, key=lambda r: r["period"], reverse=True):
        if row["period"] not in periods:
            periods.append(row["period"])
    keep = set(periods[: int(limit)])
    return [r for r in rows if r["period"] in keep]


def _telecom(limit):
    html = common.http_get_text(TELECOM_URL)
    text = re.sub(r"\s+", " ", common.strip_tags(html))
    metrics = (
        "mobile_users_mn",
        "mobile_net_add_mn",
        "5g_users_mn",
        "5g_net_add_mn",
        "broadband_users_mn",
        "broadband_net_add_mn",
    )
    rows = []
    for m in re.finditer(
        r"(20\d{2})/Q([1-4])\s+"
        r"(\(?-?[0-9.]+\)?|N/A)\s+(\(?-?[0-9.]+\)?|N/A)\s+"
        r"(\(?-?[0-9.]+\)?|N/A)\s+(\(?-?[0-9.]+\)?|N/A)\s+"
        r"(\(?-?[0-9.]+\)?|N/A)\s+(\(?-?[0-9.]+\)?|N/A)",
        text,
    ):
        period = f"{m.group(1)}Q{m.group(2)}"
        for field, token in zip(metrics, m.groups()[2:]):
            if token == "N/A":
                value = None
            else:
                neg = token.startswith("(")
                value = common.to_float(token.strip("()"))
                if neg and value is not None:
                    value = -value
            rows.append({
                "source": "China Telecom IR",
                "vendor": "中国电信",
                "ticker": "0728.HK",
                "period": period,
                "field": field,
                "value": value,
                "unit_note": "百万户",
                "url": TELECOM_URL,
            })
    rows.sort(key=lambda r: r["period"], reverse=True)
    periods = []
    for r in rows:
        if r["period"] not in periods:
            periods.append(r["period"])
    keep = set(periods[: int(limit)])
    return [r for r in rows if r["period"] in keep], html


def _unicom_year(year):
    html = common.http_get_text(UNICOM_URL.format(year=year))
    rows = []
    for table in re.findall(r"<table[\s\S]*?</table>", html, flags=re.I):
        trs = re.findall(r"<tr[\s\S]*?</tr>", table, flags=re.I)
        parsed = []
        for tr in trs:
            cells = [
                re.sub(r"\s+", " ", unescape(common.strip_tags(c))).strip()
                for c in re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", tr, flags=re.I)
            ]
            cells = [c for c in cells if c]
            if cells:
                parsed.append(cells)
        if not parsed:
            continue
        header = parsed[0]
        months = []
        for cell in header:
            m = re.search(r"(\d{1,2})月", cell)
            if m:
                months.append(int(m.group(1)))
        if not months:
            continue
        for cells in parsed[1:]:
            label = cells[0]
            values = cells[1:]
            field = None
            if "5G" in label and "连接" not in label and "物联网" not in label:
                field = "5g_users_mn"
            elif "物联网" in label:
                field = "iot_links_mn"
            elif label.startswith("连接用户"):
                field = "connections_mn"
            elif "联通云" in label:
                field = "cloud_customers_mn"
            if not field:
                continue
            for month, token in zip(months, values):
                rows.append({
                    "source": "China Unicom IR",
                    "vendor": "中国联通",
                    "ticker": "0762.HK",
                    "period": f"{year}-{month:02d}",
                    "field": field,
                    "value": common.to_float(token.replace(",", "")),
                    "unit_note": "百万",
                    "url": UNICOM_URL.format(year=year),
                })
    return rows


def _unicom(limit):
    rows = []
    for year in range(date.today().year, date.today().year - 3, -1):
        rows.extend(_unicom_year(year))
        periods = []
        for r in rows:
            if r["period"] not in periods:
                periods.append(r["period"])
        if len(periods) >= int(limit):
            break
    rows.sort(key=lambda r: r["period"], reverse=True)
    periods = []
    for r in rows:
        if r["period"] not in periods:
            periods.append(r["period"])
    keep = set(periods[: int(limit)])
    return [r for r in rows if r["period"] in keep]


def quarterly(who="all", limit=8):
    who = (who or "all").strip().lower()
    if who not in ("all", "mobile", "telecom", "unicom"):
        raise SystemExit("[错误] cn operators --who 为 all|mobile|telecom|unicom")
    rows = []
    if who in ("all", "mobile"):
        mobile = _mobile(limit)
        if mobile:
            rows.extend(mobile)
    if who in ("all", "telecom"):
        telecom, html = _telecom(limit)
        if not telecom and who == "telecom":
            return common.handoff_unparsed(
                html=html,
                stem="cn-telecom-kpi",
                url=TELECOM_URL,
                reason="中国电信季度运营数据页未抽出，请阅读全文。",
            )
        rows.extend(telecom)
    if who in ("all", "unicom"):
        unicom = _unicom(limit)
        if not unicom and who == "unicom":
            html = common.http_get_text(UNICOM_URL.format(year=2026))
            return common.handoff_unparsed(
                html=html,
                stem="cn-unicom-kpi",
                url=UNICOM_URL.format(year=2026),
                reason="中国联通运营数据页未抽出，请阅读全文。",
            )
        rows.extend(unicom)
    if not rows:
        raise RuntimeError("运营商季度数据未取到")
    return rows, {
        "note": (
            "2025年起三大运营商停止月度用户披露，这里是公司 IR 的季度（联通为季度末到达数）。"
            "中国移动用户单位亿户、收入亿元；中国电信、中国联通用户单位百万。"
            "三家口径不同，不相加。"
        ),
        "count": len(rows),
    }
