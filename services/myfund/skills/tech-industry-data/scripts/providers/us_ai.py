#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
美国 AI 链公司数据，全部来自 SEC EDGAR：
  rpo    云厂商剩余履约义务（XBRL 时点值，在手合同积压，领先收入）
  chip   半导体和设备公司单季营收、毛利率、库存与库存天数（XBRL）
  nvda   英伟达业绩稿：数据中心营收和下季度营收指引（8-K 项目 2.02 的新闻稿）
  cloud  谷歌云、AWS、微软云单季收入（8-K 业绩稿，XBRL 里这三个分部是维度数据，companyconcept 取不到）
"""

from __future__ import annotations

import re

from . import common
from . import sec

NAME = "US-AI"

CLOUD_RPO = {
    "MSFT": ("0000789019", "Microsoft"),
    "ORCL": ("0001341439", "Oracle"),
    "GOOGL": ("0001652044", "Alphabet"),
}

REV = "RevenueFromContractWithCustomerExcludingAssessedTax"
# ticker -> (cik, 营收标签, 营业成本标签, 名称)；标签逐家核对过，没有通用标签
CHIPS = {
    "NVDA": ("0001045810", "Revenues", "CostOfRevenue", "NVIDIA"),
    "AMD": ("0000002488", REV, "CostOfGoodsAndServicesSold", "AMD"),
    "AVGO": ("0001730168", REV, "CostOfRevenue", "Broadcom"),
    "MU": ("0000723125", REV, "CostOfGoodsAndServicesSold", "Micron"),
    "INTC": ("0000050863", REV, "CostOfGoodsAndServicesSold", "Intel"),
    "AMAT": ("0000006951", REV, "CostOfGoodsAndServicesSold", "Applied Materials"),
    "KLAC": ("0000319201", REV, "CostOfRevenue", "KLA"),
}

EX99 = r"ex(?:hibit)?[-_]?99"
CLOUD_SEGMENTS = {
    "gcp": ("GOOGL", "0001652044", "Alphabet", "Google Cloud"),
    "aws": ("AMZN", "0001018724", "Amazon", "AWS"),
    "msft": ("MSFT", "0000789019", "Microsoft", "Microsoft Cloud"),
}


def _pick(who, table, label):
    who = (who or "all").upper()
    if who == "ALL":
        return list(table)
    if who not in table:
        raise SystemExit(f"[错误] --who 为 all|{'|'.join(table)}（{label}）")
    return [who]


def rpo(who="all", limit=8):
    rows = []
    for t in _pick(who, CLOUD_RPO, "云厂商"):
        cik, name = CLOUD_RPO[t]
        series = sec.yoy_pct(sec.instants(cik, "RevenueRemainingPerformanceObligation"))
        for r in series[-int(limit):]:
            rows.append({
                "source": "SEC EDGAR XBRL",
                "ticker": t,
                "vendor": name,
                "calendar_q": sec.quarter_of(r["end"]),
                "period_end": r["end"],
                "rpo_usd_bn": round(r["value"] / 1e9, 1),
                "yoy_pct": r["yoy_pct"],
                "form": r["form"],
                "filed": r["filed"],
            })
    rows.sort(key=lambda r: (r["calendar_q"], r["ticker"]), reverse=True)
    return rows, {
        "note": (
            "剩余履约义务是已签约、未确认收入的合同金额，领先收入。"
            "含全部产品线，不只是 AI；微软为全公司口径，业绩稿里的商业口径更小。"
            ""
            "甲骨文财年截至 5 月，按期间中点归季（8 月底归 Q3）。"
        ),
        "count": len(rows),
    }


def chip(who="all", limit=8):
    rows = []
    for t in _pick(who, CHIPS, "半导体公司"):
        cik, rev_tag, cogs_tag, name = CHIPS[t]
        rev = sec.yoy_pct(sec.quarterly_flows(cik, rev_tag))
        cogs = {r["end"]: r["value"] for r in sec.quarterly_flows(cik, cogs_tag)}
        inv = {r["end"]: r["value"] for r in sec.instants(cik, "InventoryNet")}
        for r in rev[-int(limit):]:
            c, i = cogs.get(r["end"]), inv.get(r["end"])
            rows.append({
                "source": "SEC EDGAR XBRL",
                "ticker": t,
                "vendor": name,
                "calendar_q": sec.quarter_of(r["end"]),
                "period_end": r["end"],
                "revenue_usd_bn": round(r["value"] / 1e9, 3),
                "revenue_yoy_pct": r["yoy_pct"],
                "gross_margin_pct": None if c is None else round((1 - c / r["value"]) * 100, 1),
                "inventory_usd_bn": None if i is None else round(i / 1e9, 3),
                "inventory_days": None if i is None or not c else round(i / c * 91.25, 0),
                "form": r["form"],
                "filed": r["filed"],
            })
    rows.sort(key=lambda r: (r["period_end"], r["ticker"]), reverse=True)
    return rows, {
        "note": (
            "公司口径，不是行业。库存天数 = 期末库存 / 当季营业成本 × 91.25，本脚本自行计算。"
            "calendar_q 按期间中点归季，财年不同的公司以 period_end 为准（博通 8 月初结束的季度归 Q2）。"
            "美光的毛利率和库存是存储价格的财报印证，不是现货价。"
        ),
        "count": len(rows),
    }


_MONTHS = {m: i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], start=1)}


def _sign(word, num):
    return -float(num) if word in ("down", "decreased") else float(num)


def nvda(limit=4):
    docs = sec.earnings_exhibit_texts("0001045810", r"q\dfy\d{2}pr\.htm", limit)
    rows = []
    for filed, url, text in docs:
        rev = re.search(
            r"revenue for the \w+ quarter ended ([A-Z][a-z]+) (\d{1,2}), (\d{4}), of \$([\d.]+) billion, "
            r"(up|down) (\d+)% from the previous quarter and (up|down) (\d+)% from a year ago", text)
        dc = re.search(
            r"Data Center revenue of \$([\d.]+) billion,(?: (?:up|down) \d+% from Q\d and)? "
            r"(up|down) (\d+)% from a year ago", text)
        guide = re.search(r"Revenue is expected to be \$([\d.]+) billion, plus or minus (\d+)%", text)
        if not (rev and dc):
            continue
        end = f"{rev.group(3)}-{_MONTHS[rev.group(1)]:02d}-{int(rev.group(2)):02d}"
        rows.append({
            "source": "NVIDIA 业绩稿（SEC 8-K）",
            "calendar_q": sec.quarter_of(end),
            "period_end": end,
            "revenue_usd_bn": float(rev.group(4)),
            "revenue_qoq_pct": _sign(rev.group(5), rev.group(6)),
            "revenue_yoy_pct": _sign(rev.group(7), rev.group(8)),
            "datacenter_usd_bn": float(dc.group(1)),
            "datacenter_yoy_pct": _sign(dc.group(2), dc.group(3)),
            "next_q_revenue_guide_usd_bn": float(guide.group(1)) if guide else None,
            "guide_range_pct": float(guide.group(2)) if guide else None,
            "filed": filed,
            "url": url,
        })
    if not rows:
        if docs:
            return common.handoff_unparsed(
                text=docs[0][2], stem="nvda-earnings", url=docs[0][1],
                reason="英伟达业绩稿正则未抽出数据中心营收，请阅读全文。")
        raise RuntimeError("未找到英伟达业绩 8-K（文件名 qNfyNNpr.htm）")
    return rows, {
        "note": (
            "数据中心营收含计算和网络，是英伟达自己的分部口径。"
            "next_q_revenue_guide 是管理层对下一季总营收的指引，是少数公开的前瞻数。"
            "财年截至 1 月，calendar_q 按期间中点归季。"
            "2027 财年第一季起英伟达调整了分部披露（数据中心与边缘计算），跨该节点比较以稿件原文为准。"
        ),
        "count": len(rows),
    }


def _cloud_gcp(text):
    m = re.search(r"Google Cloud[^$]{0,200}?revenues (increased|decreased) (\d+)% to \$([\d.]+) billion", text)
    return m and {"revenue_usd_bn": float(m.group(3)), "yoy_pct": _sign(m.group(1), m.group(2))}


def _cloud_aws(text):
    m = re.search(r"AWS segment sales (increased|decreased) (\d+)% year-over-year to \$([\d.]+) billion", text)
    return m and {"revenue_usd_bn": float(m.group(3)), "yoy_pct": _sign(m.group(1), m.group(2))}


def _cloud_msft(text):
    m = re.search(r"Microsoft Cloud revenue (?:was|of) \$([\d.]+) billion and (increased|decreased) (\d+)%", text)
    if not m:
        return None
    out = {"revenue_usd_bn": float(m.group(1)),
           "yoy_pct": _sign(m.group(2), m.group(3))}
    az = re.search(r"Azure and other cloud services revenue (increased|grew) (\d+)%", text)
    rp = re.search(r"commercial remaining performance obligation (?:increased|grew) (\d+)% to \$([\d.]+) billion", text)
    out["azure_yoy_pct"] = float(az.group(2)) if az else None
    out["commercial_rpo_usd_bn"] = float(rp.group(2)) if rp else None
    return out


_CLOUD_PARSERS = {"gcp": _cloud_gcp, "aws": _cloud_aws, "msft": _cloud_msft}


def cloud(who="all", limit=4):
    who = (who or "all").lower()
    keys = list(CLOUD_SEGMENTS) if who in ("all", "us") else [who]
    if any(k not in CLOUD_SEGMENTS for k in keys):
        raise SystemExit("[错误] ai cloud --who 美国侧为 us|aws|gcp|msft")
    rows = []
    for k in keys:
        ticker, cik, vendor, segment = CLOUD_SEGMENTS[k]
        docs = sec.earnings_exhibit_texts(cik, EX99, limit)
        got = 0
        for filed, url, text in docs:
            parsed = _CLOUD_PARSERS[k](text)
            if not parsed:
                continue
            got += 1
            end = sec.last_quarter_end(filed)
            rows.append({
                "source": f"{vendor} 业绩稿（SEC 8-K）",
                "ticker": ticker,
                "vendor": vendor,
                "segment": segment,
                "calendar_q": sec.quarter_of(end),
                "period_end": end,
                **parsed,
                "filed": filed,
                "url": url,
            })
        if not got:
            if docs:
                return common.handoff_unparsed(
                    text=docs[0][2], stem=f"us-cloud-{k}", url=docs[0][1],
                    reason=f"{vendor} 业绩稿正则未抽出云收入，请阅读全文。")
            raise RuntimeError(f"未找到 {vendor} 业绩 8-K")
    rows.sort(key=lambda r: (r["calendar_q"], r["ticker"]), reverse=True)
    return rows, {
        "note": (
            "三家都是分部口径：谷歌云、AWS 分部销售、微软云（含 Microsoft 365 商业云，不等于 Azure）。"
            "微软 Azure 只披露增速，不披露金额。三家美元口径，可并述，不要当成同一产品范围。"
            "calendar_q 由业绩稿申报日推出，三家都是自然季。"
        ),
        "count": len(rows),
    }

