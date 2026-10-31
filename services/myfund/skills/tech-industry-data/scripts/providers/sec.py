#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SEC EDGAR 公共函数：companyconcept 事实、单季拆分、瞬时值、业绩稿（8-K 项目 2.02）定位。

日历季一律按「期间中点所在季」归入：quarter_of(期末日 - 45 天)。
这与 SEC frame 的归季一致，也让非日历财年（美光、博通、甲骨文等）落在实际覆盖最多的自然季。
"""

from __future__ import annotations

import json
import re
import time
from datetime import date, timedelta

from . import common

SEC_UA = "tech-industry-data/1.0 (research contact: research@local)"
SLEEP = 0.4
FORMS = ("10-Q", "10-K")


def _d(s):
    y, m, d = s.split("-")
    return date(int(y), int(m), int(d))


def quarter_of(end):
    """期末日 → 日历季，如 2026-06-30 → 2026Q2。"""
    mid = _d(end) - timedelta(days=45)
    return f"{mid.year}Q{(mid.month - 1) // 3 + 1}"


def sec_json(url, host="data.sec.gov"):
    time.sleep(SLEEP)
    raw, _, _ = common.http_get(
        url, headers={"User-Agent": SEC_UA, "Accept": "application/json", "Host": host},
    )
    return json.loads(raw.decode("utf-8"))


def _facts(cik, tag):
    """(start, end) → 最新申报的 USD 事实。后申报的值覆盖前期（含重述）。"""
    data = sec_json(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{tag}.json")
    best = {}
    for it in data["units"]["USD"]:
        if it.get("form") not in FORMS:
            continue
        key = (it.get("start"), it["end"])
        if key not in best or it["filed"] >= best[key]["filed"]:
            best[key] = it
    if not best:
        raise RuntimeError(f"SEC XBRL 无 {cik} / {tag} 的 10-Q/10-K USD 记录")
    return best


def quarterly_flows(cik, tag):
    """现金流量/利润表项目的单季值（美元）。

    3 个月事实直接用；累计事实（半年、九个月、全年）减去同起点的上一段，
    所以第四季（10-K 全年减九个月）也能拿到。
    """
    best = _facts(cik, tag)
    out = {}
    for (start, end), it in best.items():
        if start is None:
            continue
        days = (_d(end) - _d(start)).days
        if 80 <= days <= 105:
            out[end] = {"end": end, "value": it["val"], "basis": "单季申报",
                        "form": it["form"], "filed": it["filed"]}
    for (start, end), it in best.items():
        if start is None or end in out:
            continue
        days = (_d(end) - _d(start)).days
        if days <= 105 or days > 400:
            continue
        prev = next((p for (s2, e2), p in best.items()
                     if s2 == start and 80 <= (_d(end) - _d(e2)).days <= 105), None)
        if prev is None:
            continue
        label = "全年减九个月累计" if days > 300 else "累计减上一段累计"
        out[end] = {"end": end, "value": it["val"] - prev["val"], "basis": label,
                    "form": it["form"], "filed": it["filed"]}
    return sorted(out.values(), key=lambda r: r["end"])


def instants(cik, tag):
    """资产负债表/积压订单等时点值（美元），按期末日升序。"""
    best = _facts(cik, tag)
    rows = [{"end": end, "value": it["val"], "form": it["form"], "filed": it["filed"]}
            for (start, end), it in best.items() if start is None]
    return sorted(rows, key=lambda r: r["end"])


def yoy_pct(rows, key="value"):
    """按期末日相差约一年的两行算同比，写回 yoy_pct。rows 须按期末日升序。"""
    for r in rows:
        prev = next((p for p in rows
                     if 355 <= (_d(r["end"]) - _d(p["end"])).days <= 375), None)
        r["yoy_pct"] = None
        if prev and prev[key]:
            r["yoy_pct"] = round((r[key] / prev[key] - 1.0) * 100.0, 1)
    return rows


def earnings_exhibit_texts(cik, name_re, limit):
    """最近 limit 份业绩 8-K（项目 2.02）里文件名匹配 name_re 的最大一份，返回 [(申报日, URL, 正文)]。"""
    sub = sec_json(f"https://data.sec.gov/submissions/CIK{cik}.json")
    rec = sub["filings"]["recent"]
    accs = [(rec["accessionNumber"][i], rec["filingDate"][i])
            for i, form in enumerate(rec["form"])
            if form == "8-K" and "2.02" in (rec["items"][i] or "")]
    out = []
    for acc, filed in accs[: int(limit)]:
        base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}"
        items = sec_json(f"{base}/index.json", host="www.sec.gov")["directory"]["item"]
        cands = [it for it in items if re.search(name_re, it["name"], re.I)]
        if not cands:
            continue
        pick = max(cands, key=lambda it: int(it.get("size") or 0))
        url = f"{base}/{pick['name']}"
        time.sleep(SLEEP)
        raw, _, _ = common.http_get(url, headers={"User-Agent": SEC_UA}, timeout=90)
        out.append((filed, url, common.strip_tags(raw.decode("utf-8", "replace"))))
    return out


def last_quarter_end(filed):
    """业绩稿申报日 → 之前最近一个自然季末（仅用于自然季财年的公司）。"""
    d = _d(filed)
    q_start_month = 3 * ((d.month - 1) // 3) + 1
    return (date(d.year, q_start_month, 1) - timedelta(days=1)).isoformat()
