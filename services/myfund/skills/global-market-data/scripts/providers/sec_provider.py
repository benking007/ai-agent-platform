#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SEC EDGAR 数据源（官方免费，无 key，需 User-Agent）：公司文件列表 / 内部人交易(Form 4) / 机构持仓(13F-HR)
文档：https://www.sec.gov/search-filings/edgar-application-programming-interfaces"""

import json
import re
import xml.etree.ElementTree as ET

from .common import http_get_json, http_get_text, to_float

NAME = "sec_edgar"
PRIORITY = 1
BASE = "https://data.sec.gov"
ARCH = "https://www.sec.gov/Archives/edgar/data"
HEADERS = {"User-Agent": "Research contact@example.com"}

# 常用报告类型
FORM_MAP = {
    "10-k": "10-K", "10k": "10-K", "10-q": "10-Q", "10q": "10-Q", "8-k": "8-K", "8k": "8-K",
    "annual": "10-K", "quarterly": "10-Q", "4": "4", "form4": "4", "13f": "13F-HR", "13f-hr": "13F-HR",
    "def14a": "DEF 14A", "proxy": "DEF 14A", "sc13d": "SC 13D", "sc13g": "SC 13G", "s-1": "S-1",
}


def _cik_json():
    return http_get_json("https://www.sec.gov/files/company_tickers.json", headers=HEADERS)


def get_cik(symbol):
    """ticker → CIK（10 位零填充字符串）"""
    data = _cik_json()
    sym = str(symbol).upper()
    for v in data.values():
        if v.get("ticker") == sym:
            return str(v["cik_str"]).zfill(10), v.get("title", "")
    # 允许输入 CIK 数字本身
    if sym.isdigit():
        return sym.zfill(10), sym
    raise RuntimeError(f"SEC 未找到 ticker: {symbol}（可用数字 CIK 直接查询）")


def _submissions(cik):
    return http_get_json(f"{BASE}/submissions/CIK{cik}.json", headers=HEADERS)


def _recent_filings(sub):
    """SEC API 2026 改版后文件列表位于 filings.recent；兼容旧结构"""
    filings = sub.get("filings") or {}
    recent = filings.get("recent") or sub.get("recent") or {}
    if not recent:
        # 新结构可能用 'data' 键包裹（部分账号/公司）再兜底一次
        recent = filings.get("data") or {}
    return recent


def list_filings(symbol, form_type=None, limit=10):
    cik, name = get_cik(symbol)
    sub = _submissions(cik)
    recent = _recent_filings(sub)
    accs = recent.get("accessionNumber", [])
    forms = recent.get("form", [])
    dates = recent.get("filingDate", [])
    docs = recent.get("primaryDocument", [])
    rdates = recent.get("reportDate", [])
    rows = []
    for i, form in enumerate(forms):
        f = form.strip().upper()
        if form_type:
            want = FORM_MAP.get(str(form_type).strip().lower(), str(form_type).upper())
            if f != want and not f.startswith(want + "/"):
                continue
        rows.append({
            "form": f,
            "filing_date": dates[i] if i < len(dates) else "",
            "report_date": rdates[i] if i < len(rdates) else "",
            "accession": accs[i] if i < len(accs) else "",
            "document": docs[i] if i < len(docs) else "",
            "url": _filing_url(cik, accs[i] if i < len(accs) else "", docs[i] if i < len(docs) else ""),
        })
        if len(rows) >= int(limit):
            break
    if not rows:
        raise RuntimeError(f"SEC 无 {form_type or '任何'} 文件: {symbol}")
    return rows, f"{name} (CIK {cik})"


def _filing_url(cik, accession, doc):
    acc_clean = accession.replace("-", "")
    return f"{ARCH}/{int(cik)}/{acc_clean}/{doc}"


def _index_items(cik, accession):
    acc_clean = accession.replace("-", "")
    data = http_get_json(f"{ARCH}/{int(cik)}/{acc_clean}/index.json", headers=HEADERS)
    return data.get("directory", {}).get("item", [])


def _find_xml(cik, accession, hint="xml"):
    items = _index_items(cik, accession)
    for it in items:
        n = it.get("name", "")
        if n.lower().endswith(".xml") and (hint in n.lower() or hint == "xml"):
            return f"{ARCH}/{int(cik)}/{accession.replace('-', '')}/{n}"
    return None


def _local(tag):
    """去命名空间取 localname"""
    return tag.rsplit("}", 1)[-1]


def insider(symbol, limit=10):
    """公司内部人 Form 4 交易（SEC 官方，无 key）"""
    cik, name = get_cik(symbol)
    sub = _submissions(cik)
    recent = _recent_filings(sub)
    accs, forms, docs, dates = recent.get("accessionNumber", []), recent.get("form", []), recent.get("primaryDocument", []), recent.get("filingDate", [])
    count = 0
    rows = []
    for i, f in enumerate(forms):
        fu = f.strip().upper()
        if fu != "4" and not fu.startswith("4/"):
            continue
        acc, doc = accs[i], docs[i] if i < len(docs) else ""
        # primaryDocument 可能是 XSL 渲染路径（返回 HTML），优先用 index.json 定位原始 XML
        url = _find_xml(cik, acc)
        if not url and doc:
            url = _filing_url(cik, acc, doc)
        try:
            tr = _parse_form4(url)
        except Exception:
            tr = []
        for t in tr:
            t["filing_date"] = dates[i] if i < len(dates) else ""
            rows.append(t)
        count += 1
        if count >= int(limit) * 2 or len(rows) >= int(limit):
            break
    if not rows:
        raise RuntimeError(f"SEC 无 Form 4 交易: {symbol}（新上市公司可能暂无内部人交易）")
    return rows[: int(limit)], f"{name} (CIK {cik})"


def _parse_form4(xml_url):
    if not xml_url:
        return []
    try:
        text = http_get_text(xml_url, headers=HEADERS)
        root = ET.fromstring(text)
    except Exception:
        return []
    owner = root.find(".//{*}reportingOwner/{*}reportingOwnerId")
    owner_name = ""
    if owner is not None:
        n = owner.find("{*}rptOwnerName")
        owner_name = n.text if n is not None and n.text else ""
    rows = []
    for tx in root.findall(".//{*}nonDerivativeTable/{*}nonDerivativeTransaction"):
        row = {"owner": owner_name, "kind": "non-derivative"}
        _fill_tx(row, tx)
        if row.get("shares") is not None:
            rows.append(row)
    for tx in root.findall(".//{*}derivativeTable/{*}derivativeTransaction"):
        row = {"owner": owner_name, "kind": "derivative"}
        _fill_tx(row, tx)
        if row.get("shares") is not None:
            rows.append(row)
    return rows


def _fill_tx(row, tx):
    d = tx.find("{*}transactionDate/{*}value")
    row["transaction_date"] = d.text if d is not None and d.text else None
    code = tx.find("{*}transactionCoding/{*}transactionCode")
    row["transaction_code"] = code.text if code is not None and code.text else None
    amt = tx.find("{*}transactionAmounts")
    if amt is not None:
        sh = amt.find("{*}transactionShares/{*}value")
        px = amt.find("{*}transactionPricePerShare/{*}value")
        acq = amt.find("{*}transactionAcquiredDisposedCode/{*}value")
        row["shares"] = to_float(sh.text) if sh is not None and sh.text else None
        row["price"] = to_float(px.text) if px is not None and px.text else None
        row["acquired_disposed"] = acq.text if acq is not None and acq.text else None
    post = tx.find("{*}postTransactionAmounts/{*}sharesOwnedFollowingTransaction/{*}value")
    row["shares_after"] = to_float(post.text) if post is not None and post.text else None
    sec = tx.find("{*}securityTitle/{*}value")
    row["security"] = sec.text if sec is not None and sec.text else None


def holdings13f(cik, limit=10):
    """机构 13F-HR 持仓（按机构 CIK）"""
    cik = str(cik).zfill(10)
    sub = _submissions(cik)
    name = sub.get("name", f"CIK {cik}")
    recent = _recent_filings(sub)
    accs, forms, docs, dates = recent.get("accessionNumber", []), recent.get("form", []), recent.get("primaryDocument", []), recent.get("filingDate", [])
    target = None
    for i, f in enumerate(forms):
        fu = f.strip().upper()
        if fu == "13F-HR" or fu.startswith("13F-HR/"):
            target = (accs[i], docs[i] if i < len(docs) else None, dates[i] if i < len(dates) else "")
            break
    if not target:
        raise RuntimeError(f"该机构（CIK {cik}）无 13F-HR 持仓文件")
    acc, doc, fdate = target
    xml_url = None
    items = _index_items(cik, acc)
    xml_candidates = [it["name"] for it in items if it.get("name", "").lower().endswith(".xml")]
    # 1) 优先按文件名找 infotable
    for n in xml_candidates:
        if "infotable" in n.lower():
            xml_url = f"{ARCH}/{int(cik)}/{acc.replace('-', '')}/{n}"
            break
    # 2) 否则内容探测：下载前 300 字节，找 informationTable 根元素
    if not xml_url:
        for n in xml_candidates:
            probe = f"{ARCH}/{int(cik)}/{acc.replace('-', '')}/{n}"
            try:
                text = http_get_text(probe, headers=HEADERS, timeout=30)[:300]
                if "<informationTable" in text:
                    xml_url = probe
                    break
            except Exception:
                continue
    if not xml_url:
        xml_url = _find_xml(cik, acc)
    rows = []
    if xml_url:
        try:
            text = http_get_text(xml_url, headers=HEADERS)
            root = ET.fromstring(text)
            for e in root.findall(".//{*}infoTable"):
                rows.append({
                    "name_of_issuer": _tag_text(e, "nameOfIssuer"),
                    "title_of_class": _tag_text(e, "titleOfClass"),
                    "cusip": _tag_text(e, "cusip"),
                    "value_1000usd": to_float(_tag_text(e, "value")),
                    "shares": to_float(_tag_text(e, "sshPrnamt")),
                    "put_call": _tag_text(e, "putCall"),
                    "discretion": _tag_text(e, "investmentDiscretion"),
                })
        except Exception as ex:
            rows = [{"error": f"13F XML 解析失败: {ex}", "filing_date": fdate}]
    if not rows:
        raise RuntimeError(f"13F 解析无数据（CIK {cik}）")
    return rows[: int(limit)], f"{name} (13F-HR @ {fdate})"


def _tag_text(elem, tag):
    """递归查找后代标签文本（13F 中 sshPrnamt/putCall 嵌套在 shrsOrPrnAmt 下）"""
    el = elem.find(f".//{{*}}{tag}")
    return el.text if el is not None and el.text else None


_STATEMENT_CONCEPTS = {
    "income": (
        ("revenue", ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet")),
        ("cost_of_revenue", ("CostOfRevenue", "CostOfGoodsAndServicesSold")),
        ("gross_profit", ("GrossProfit",)),
        ("operating_income", ("OperatingIncomeLoss",)),
        ("net_income", ("NetIncomeLoss",)),
        ("eps_diluted", ("EarningsPerShareDiluted",)),
    ),
    "balance": (
        ("assets", ("Assets",)),
        ("current_assets", ("AssetsCurrent",)),
        ("liabilities", ("Liabilities",)),
        ("equity", ("StockholdersEquity",)),
        ("cash", ("CashAndCashEquivalentsAtCarryingValue",)),
    ),
    "cash": (
        ("cfo", ("NetCashProvidedByUsedInOperatingActivities",)),
        ("cfi", ("NetCashProvidedByUsedInInvestingActivities",)),
        ("cff", ("NetCashProvidedByUsedInFinancingActivities",)),
    ),
}


def _concept_obs(facts, names, annual):
    gaap = ((facts.get("facts") or {}).get("us-gaap")) or {}
    for name in names:
        node = gaap.get(name) or {}
        units = node.get("units") or {}
        series = units.get("USD") or units.get("USD/shares") or []
        if not series:
            continue
        want = {"10-K", "10-K/A"} if annual else {"10-Q", "10-Q/A"}
        out = []
        for rec in series:
            if rec.get("form") not in want:
                continue
            val = to_float(rec.get("val"))
            if val is None:
                continue
            out.append({"end": rec.get("end"), "val": val, "fy": rec.get("fy"), "fp": rec.get("fp")})
        if out:
            return out
    return []


def financials(symbol, statement="income", period="annual", limit=5):
    """SEC companyfacts 关键科目，不是完整三表。无 key。"""
    stmt = str(statement).lower()
    concepts = _STATEMENT_CONCEPTS.get(stmt)
    if not concepts:
        raise RuntimeError("SEC financials 仅 income/balance/cash")
    cik, name = get_cik(symbol)
    payload = http_get_json(f"{BASE}/api/xbrl/companyfacts/CIK{cik}.json", headers=HEADERS, timeout=90)
    annual = str(period).lower() != "quarterly"
    by_end = {}
    for field, names in concepts:
        for rec in _concept_obs(payload, names, annual):
            row = by_end.setdefault(rec["end"], {"fiscal_date": rec["end"], "fy": rec["fy"], "fp": rec["fp"]})
            if field not in row:
                row[field] = rec["val"]
    rows = [by_end[k] for k in sorted(by_end, reverse=True)]
    rows = rows[: int(limit or 5)]
    if not rows:
        raise RuntimeError(f"SEC companyfacts 无{statement}关键科目: {symbol}")
    return rows, f"{name} companyfacts"
