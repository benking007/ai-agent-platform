#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CSP 资本开支：美股走 SEC EDGAR XBRL，腾讯走官网 IR 业绩稿。
美股标签：
  MSFT/GOOGL/META/ORCL = PaymentsToAcquirePropertyPlantAndEquipment
阿里、百度不走 XBRL：阿里用官网业绩 PDF，百度用 SEC 6-K 业绩稿。
  AMZN = PaymentsToAcquireProductiveAssets
10-Q 为累计（YTD），由 sec.quarterly_flows 拆成单季（Q4 = 全年 − 前九个月），再按日历季加总北美四云。
腾讯口径是业绩稿里的 Capital expenditure（人民币），不和 SEC 美元现金 capex 混加。
"""

from __future__ import annotations

import json
import re
from collections import defaultdict

from . import common
from . import sec

NAME = "CSP-Capex"
SEC_DATA = "https://data.sec.gov"
SEC_UA = sec.SEC_UA

# ticker -> XBRL
US_CSP = {
    "MSFT": {
        "cik": "0000789019",
        "tag": "PaymentsToAcquirePropertyPlantAndEquipment",
        "name": "Microsoft",
    },
    "AMZN": {
        "cik": "0001018724",
        "tag": "PaymentsToAcquireProductiveAssets",
        "name": "Amazon",
    },
    "GOOGL": {
        "cik": "0001652044",
        "tag": "PaymentsToAcquirePropertyPlantAndEquipment",
        "name": "Alphabet",
    },
    "META": {
        "cik": "0001326801",
        "tag": "PaymentsToAcquirePropertyPlantAndEquipment",
        "name": "Meta",
    },
    "ORCL": {
        "cik": "0001341439",
        "tag": "PaymentsToAcquirePropertyPlantAndEquipment",
        "name": "Oracle",
    },
}

FOUR_CLOUD = ("MSFT", "AMZN", "GOOGL", "META")
TENCENT_IR = "https://www.tencent.com/en-us/investors.html"
ALIBABA_IR = "https://www.alibabagroup.com/en-US/ir-financial-reports-quarterly-results"


def _fetch_ticker(ticker):
    cfg = US_CSP[ticker]
    url = f"{SEC_DATA}/api/xbrl/companyconcept/CIK{cfg['cik']}/us-gaap/{cfg['tag']}.json"
    return [
        {
            "source": "SEC EDGAR XBRL",
            "ticker": ticker,
            "vendor": cfg["name"],
            "calendar_q": sec.quarter_of(r["end"]),
            "period_end": r["end"],
            "form": r["form"],
            "filed": r["filed"],
            "xbrl_tag": cfg["tag"],
            "quarter_usd_bn": round(r["value"] / 1e9, 3),
            "basis": r["basis"],
            "url": url,
        }
        for r in sec.quarterly_flows(cfg["cik"], cfg["tag"])
    ]


def _chrome_bytes(url):
    """腾讯 IR PDF 有机器人墙，用本机 Chrome 下载。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise RuntimeError("腾讯 PDF 需 playwright：pip install playwright") from e
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True)
        except Exception as e:
            raise RuntimeError("无法启动本机 Chrome，腾讯业绩 PDF 下不下来。") from e
        try:
            context = browser.new_context(locale="en-US")
            page = context.new_page()
            page.goto(TENCENT_IR, wait_until="domcontentloaded", timeout=60000)
            resp = page.request.get(url, timeout=60000)
            raw = resp.body()
        finally:
            browser.close()
    if not raw.startswith(b"%PDF"):
        raise RuntimeError(f"Chrome 下载结果不是 PDF：{url}")
    return raw


def _rmb_bn(amount, unit):
    v = common.to_float(str(amount).replace(",", ""))
    if v is None:
        return None
    if str(unit).lower().startswith("million"):
        return round(v / 1000.0, 3)
    return v


def _calendar_q_ended(text):
    m = re.search(r"quarter ended\s+([A-Za-z]+)\s+\d{1,2},?\s*(20\d{2})", text, flags=re.I)
    if not m:
        return None
    q = {"march": "Q1", "june": "Q2", "september": "Q3", "december": "Q4"}.get(m.group(1).lower())
    if not q:
        return None
    return f"{m.group(2)}{q}"


def _pdf_text_bytes(raw):
    import fitz
    doc = fitz.open(stream=raw, filetype="pdf")
    return re.sub(r"\s+", " ", " ".join((page.get_text("text") or "") for page in doc))


def _capex_cloud(text):
    capex = yoy = cloud = cloud_yoy = None
    m = re.search(
        r"capital expenditures were RMB\s*([0-9,]+)\s*(million|billion)"
        r"(?:\s*\(US\$[0-9,.]+\s*(?:million|billion)\))?"
        r"(?:,\s*an (increase|decrease) of\s*([0-9.]+)\s*%)?",
        text, flags=re.I,
    )
    if m:
        capex = _rmb_bn(m.group(1), m.group(2))
        yoy = common.to_float(m.group(4))
        if m.group(3) and m.group(3).lower() == "decrease" and yoy is not None:
            yoy = -abs(yoy)
    m = re.search(
        r"Revenue from our (?:AI Cloud and Compute Services|Cloud Intelligence Group)"
        r".{0,180}?was RMB\s*([0-9,]+)\s*(million|billion)"
        r".{0,80}?an (increase|decrease) of\s*([0-9.]+)\s*%",
        text, flags=re.I,
    )
    if m:
        cloud = _rmb_bn(m.group(1), m.group(2))
        cloud_yoy = common.to_float(m.group(4))
        if m.group(3).lower() == "decrease" and cloud_yoy is not None:
            cloud_yoy = -abs(cloud_yoy)
    if cloud is None:
        m = re.search(
            r"(?:AI Cloud|cloud services) revenue (?:was |of )?RMB\s*([0-9,]+)\s*(million|billion)"
            r"(?:[^.]{0,40}?([0-9.]+)\s*%)?",
            text, flags=re.I,
        )
        if m:
            cloud = _rmb_bn(m.group(1), m.group(2))
            cloud_yoy = common.to_float(m.group(3))
    return capex, yoy, cloud, cloud_yoy


def _alibaba_docs(limit):
    html = common.http_get_text(ALIBABA_IR)
    m = re.search(r"window\.__ICE_PAGE_PROPS__=(\{.*?\});", html)
    if not m:
        return [], html
    urls = []
    for u in re.findall(r"https:[^\"\\]+?Results\.pdf", m.group(1)):
        if "Call" in u or u in urls:
            continue
        urls.append(u)
        if len(urls) >= int(limit):
            break
    docs = []
    for url in urls:
        raw, _, _ = common.http_get(url, timeout=90)
        if not raw.startswith(b"%PDF"):
            continue
        text = _pdf_text_bytes(raw)
        docs.append({"url": url, "text": text, "quarter": _calendar_q_ended(text)})
    return docs, html


_MONTH_NUM = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}


def _baidu_quarter(text):
    q = _calendar_q_ended(text)
    if q:
        return q
    m = re.search(r"(first|second|third|fourth) quarter of\s*(20\d{2})", text, flags=re.I)
    if not m:
        return None
    name = {"first": "Q1", "second": "Q2", "third": "Q3", "fourth": "Q4"}[m.group(1).lower()]
    return f"{m.group(2)}{name}"


def _baidu_capex_table(html):
    """自由现金流调节表：每期三列，第三列是 Baidu, Inc.。表内单位是百万元人民币。"""
    i = html.lower().find("less: capital expenditures")
    if i < 0:
        return None, None
    start = html.rfind("<TABLE", 0, i)
    end = html.find("</TABLE>", i)
    if start < 0 or end < 0:
        return None, None
    rows = re.findall(r"<TR[\s\S]*?</TR>", html[start:end], flags=re.I)
    periods = []
    nums = []
    for row in rows:
        text = re.sub(r"<[^>]+>", " ", row)
        text = re.sub(r"\s+", " ", text.replace("&nbsp;", " ").replace("&#160;", " "))
        found = [
            m.group(0) for m in re.finditer(
                r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
                r"\s+\d{1,2},\s*20\d{2}\s*\((?:RMB|US\$)\)",
                text, flags=re.I,
            )
        ]
        if len(found) >= 2 and not periods:
            periods = found
        if "capital expenditure" in text.lower():
            nums = re.findall(r"\(\s*([0-9][0-9,]*)\s*\)", text)
    if not periods or len(nums) < len(periods) * 3:
        return None, None
    parsed = []
    for idx, label in enumerate(periods):
        m = re.search(
            r"([A-Za-z]+)\s+(\d{1,2}),\s*(20\d{2})\s*\((RMB|US\$)\)", label, flags=re.I,
        )
        if not m or m.group(4).upper() != "RMB":
            continue
        total = common.to_float(nums[idx * 3 + 2])
        parsed.append((int(m.group(3)), _MONTH_NUM[m.group(1).lower()], int(m.group(2)), total))
    rmb = [p for p in parsed if p[3] is not None]
    if not rmb:
        return None, None
    cur = max(rmb, key=lambda p: (p[0], p[1], p[2]))
    prev = next((p for p in rmb if p[0] == cur[0] - 1 and p[1] == cur[1] and p[2] == cur[2]), None)
    yoy = None
    if prev and prev[3]:
        yoy = round((cur[3] / prev[3] - 1.0) * 100.0, 1)
    return round(cur[3] / 1000.0, 3), yoy


def _baidu_cloud(text):
    m = re.search(
        r"Revenue from AI Cloud Infra was RMB\s*([0-9,.]+)\s*billion"
        r".{0,160}?\b(up|down|increased|decreased|increase|decrease)\s*([0-9.]+)\s*%",
        text, flags=re.I,
    )
    if not m:
        return None, None
    cloud = common.to_float(m.group(1))
    yoy = common.to_float(m.group(3))
    if m.group(2).lower().startswith(("down", "decrease")) and yoy is not None:
        yoy = -abs(yoy)
    return cloud, yoy


def _baidu_docs(limit):
    data = sec.sec_json("https://data.sec.gov/submissions/CIK0001329099.json")
    recent = data["filings"]["recent"]
    accs = []
    for form, acc, size in zip(recent["form"], recent["accessionNumber"], recent["size"]):
        if form != "6-K":
            continue
        try:
            sz = int(size)
        except (TypeError, ValueError):
            continue
        if 250_000 <= sz <= 900_000:
            accs.append(acc)
    docs = []
    looked = 0
    for acc in accs:
        if len(docs) >= int(limit) or looked >= 8:
            break
        looked += 1
        nodash = acc.replace("-", "")
        index_url = f"https://www.sec.gov/Archives/edgar/data/1329099/{nodash}/index.json"
        try:
            raw, _, _ = common.http_get(
                index_url, headers={"User-Agent": SEC_UA, "Accept": "application/json"},
            )
            items = json.loads(raw.decode("utf-8")).get("directory", {}).get("item") or []
        except (RuntimeError, json.JSONDecodeError, UnicodeError):
            continue
        name = None
        best = 0
        for it in items:
            fname = it.get("name") or ""
            if not re.search(r"ex99.*\.htm$", fname, flags=re.I):
                continue
            try:
                fsz = int(it.get("size") or 0)
            except (TypeError, ValueError):
                fsz = 0
            if fsz >= 200_000 and fsz > best:
                name, best = fname, fsz
        if not name:
            continue
        doc_url = f"https://www.sec.gov/Archives/edgar/data/1329099/{nodash}/{name}"
        raw, _, _ = common.http_get(doc_url, headers={"User-Agent": SEC_UA})
        html = raw.decode("utf-8", "replace")
        text = re.sub(r"\s+", " ", common.strip_tags(html))
        low = text.lower()
        if "capital expenditure" not in low and "ai cloud infra" not in low:
            continue
        docs.append({"url": doc_url, "text": text, "html": html, "quarter": _baidu_quarter(text)})
    return docs


def _cn_rows(docs, vendor, ticker, basis):
    rows = []
    for doc in docs:
        if doc.get("html"):
            capex, yoy = _baidu_capex_table(doc["html"])
            cloud, cloud_yoy = _baidu_cloud(doc["text"])
        else:
            capex, yoy, cloud, cloud_yoy = _capex_cloud(doc["text"])
        if capex is None and cloud is None:
            continue
        rows.append({
            "vendor": vendor,
            "ticker": ticker,
            "calendar_q": doc["quarter"],
            "capex_rmb_bn": capex,
            "capex_yoy_pct": yoy,
            "cloud_revenue_rmb_bn": cloud,
            "cloud_yoy_pct": cloud_yoy,
            "basis": basis,
            "url": doc["url"],
        })
    return rows


def _tencent():
    html = common.http_get_text(TENCENT_IR)
    pdfs = re.findall(
        r'href="(https://www\.tencent\.com/wp-content/uploads/[^"]+Quarter-Results\.pdf)"',
        html, flags=re.I,
    )
    if not pdfs:
        pdfs = re.findall(
            r'href="(https://www\.tencent\.com/wp-content/uploads/[^"]+\.pdf)"',
            html, flags=re.I,
        )
        pdfs = [u for u in pdfs if re.search(r"quarter-results|quarter results|announces-20", u, re.I)]
    if not pdfs:
        recs, meta = common.handoff_unparsed(
            html=html,
            stem="tencent-ir",
            url=TENCENT_IR,
            reason="腾讯 IR 页正则未找到业绩 PDF，请阅读页面全文。",
        )
        return recs, meta

    seen = []
    for u in pdfs:
        if u not in seen:
            seen.append(u)
        if len(seen) >= 8:
            break

    rows = []
    last_text, last_url = "", TENCENT_IR
    for url in seen:
        raw = _chrome_bytes(url)
        import fitz
        doc = fitz.open(stream=raw, filetype="pdf")
        text = " ".join((page.get_text("text") or "") for page in doc)
        text = re.sub(r"[\r\n]+", " ", text)
        last_text, last_url = text, url
        qm = re.search(
            r"(20\d{2})\s+(First|Second|Third|Fourth)\s+Quarter|"
            r"(1Q|2Q|3Q|4Q)\s*(20\d{2})|"
            r"quarter ended\s+30\s+(June|September|December|March)\s+(20\d{2})",
            text, flags=re.I,
        )
        q = None
        if qm:
            if qm.group(1) and qm.group(2):
                mp = {"first": "Q1", "second": "Q2", "third": "Q3", "fourth": "Q4"}
                q = f"{qm.group(1)}{mp[qm.group(2).lower()]}"
            elif qm.group(3) and qm.group(4):
                q = f"{qm.group(4)}Q{qm.group(3)[0]}"
            elif qm.group(6) and qm.group(5):
                mm = {"march": "Q1", "june": "Q2", "september": "Q3", "december": "Q4"}
                q = f"{qm.group(6)}{mm[qm.group(5).lower()]}"

        capex = None
        yoy = None
        cm = re.search(
            r"Capital expenditure was RMB\s*([0-9][0-9.,]*)\s*billion"
            r"(?:[^.]{0,40}up\s+([0-9.]+)\s*%\s*YoY)?",
            text, flags=re.I,
        )
        if cm:
            capex = common.to_float(cm.group(1))
            yoy = common.to_float(cm.group(2)) if cm.group(2) else None
        if capex is None:
            continue
        rows.append({
            "source": "Tencent IR earnings release",
            "ticker": "0700.HK",
            "vendor": "Tencent",
            "calendar_q": q,
            "period_end": None,
            "form": "IR",
            "filed": None,
            "xbrl_tag": None,
            "quarter_usd_bn": None,
            "capex_rmb_bn": capex,
            "yoy_pct": yoy,
            "basis": "IR press: Capital expenditure",
            "url": url,
        })
    if not rows:
        recs, meta = common.handoff_unparsed(
            html=html,
            text=last_text,
            stem="tencent-capex",
            url=last_url,
            reason="腾讯业绩 PDF 正则未抽出 Capital expenditure，请阅读全文。",
        )
        return recs, meta
    return rows, None


def _four_cloud_total(us_rows):
    by_q = defaultdict(dict)
    for r in us_rows:
        if r["ticker"] not in FOUR_CLOUD:
            continue
        if r["quarter_usd_bn"] is None:
            continue
        by_q[r["calendar_q"]][r["ticker"]] = r["quarter_usd_bn"]
    out = []
    for q, d in sorted(by_q.items()):
        if len(d) < 4:
            continue
        out.append({
            "source": "SEC EDGAR XBRL（自行加总）",
            "ticker": "MSFT+AMZN+GOOGL+META",
            "vendor": "北美四云合计",
            "calendar_q": q,
            "period_end": None,
            "form": "derived",
            "filed": None,
            "xbrl_tag": None,
            "quarter_usd_bn": round(sum(d.values()), 3),
            "basis": "四家单季现金 capex 相加，缺一家不输出",
            "url": None,
            "components_usd_bn": d,
        })
    return out


def _cn_capex_rows(who, limit):
    rows = []
    if who in ("ALIBABA", "BABA", "CN"):
        docs, html = _alibaba_docs(limit)
        got = _cn_rows(docs, "Alibaba", "BABA", "阿里业绩稿现金资本开支，人民币十亿元，财年截至3月")
        capex_rows = [r for r in got if r["capex_rmb_bn"] is not None]
        if who != "CN" and not capex_rows:
            return common.handoff_unparsed(
                html=html, stem="alibaba-capex", url=ALIBABA_IR,
                reason="阿里业绩 PDF 未抽出 capital expenditure，请阅读全文。",
            )
        for r in capex_rows:
            rows.append({
                "source": "Alibaba IR results PDF",
                "ticker": "BABA",
                "vendor": "Alibaba",
                "calendar_q": r["calendar_q"],
                "period_end": None,
                "form": "IR",
                "filed": None,
                "xbrl_tag": None,
                "quarter_usd_bn": None,
                "capex_rmb_bn": r["capex_rmb_bn"],
                "yoy_pct": r["capex_yoy_pct"],
                "basis": r["basis"],
                "url": r["url"],
            })
    if who in ("BAIDU", "BIDU", "CN"):
        docs = _baidu_docs(limit)
        got = _cn_rows(docs, "Baidu", "BIDU", "百度业绩稿自由现金流调节表 Baidu, Inc. 资本开支，人民币十亿元；同比用同表上年同期列")
        capex_rows = [r for r in got if r["capex_rmb_bn"] is not None]
        if who != "CN" and not capex_rows:
            return common.handoff_unparsed(
                text="\n".join(d["text"][:4000] for d in docs) or "no 6-K",
                stem="baidu-capex",
                url="https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0001329099&type=6-K",
                reason="百度 6-K 业绩稿未抽出 capital expenditure，请阅读全文。",
            )
        for r in capex_rows:
            rows.append({
                "source": "Baidu SEC 6-K",
                "ticker": "BIDU",
                "vendor": "Baidu",
                "calendar_q": r["calendar_q"],
                "period_end": None,
                "form": "6-K",
                "filed": None,
                "xbrl_tag": None,
                "quarter_usd_bn": None,
                "capex_rmb_bn": r["capex_rmb_bn"],
                "yoy_pct": r["capex_yoy_pct"],
                "basis": r["basis"],
                "url": r["url"],
            })
    return rows, None


def capex(who="us4", limit=8):
    """who: us4 | all | tencent | alibaba | baidu | cn | MSFT|AMZN|GOOGL|META|ORCL"""
    who = (who or "us4").strip().upper()
    tickers = []
    want_tencent = False
    want_cn = None
    if who in ("US4", "FOUR"):
        tickers = list(FOUR_CLOUD)
    elif who == "ALL":
        tickers = list(US_CSP)
        want_tencent = True
    elif who in ("TENCENT", "0700", "0700.HK"):
        want_tencent = True
    elif who in ("ALIBABA", "BABA", "BAIDU", "BIDU", "CN"):
        want_cn = who
    elif who in US_CSP:
        tickers = [who]
    else:
        raise SystemExit("[错误] ai capex --who 为 us4|all|tencent|alibaba|baidu|cn|MSFT|AMZN|GOOGL|META|ORCL")

    rows = []
    for t in tickers:
        rows.extend(_fetch_ticker(t))
    if want_tencent:
        t_rows, ho = _tencent()
        if ho:
            return t_rows, ho
        rows.extend(t_rows)
    if want_cn:
        cn_rows, ho = _cn_capex_rows(want_cn, limit)
        if ho:
            return cn_rows, ho
        if want_cn == "CN":
            t_rows, ho = _tencent()
            if ho:
                return t_rows, ho
            rows.extend(t_rows)
        rows.extend(cn_rows)

    rows.sort(key=lambda r: r.get("calendar_q") or "", reverse=True)
    totals = _four_cloud_total(rows)[-int(limit):]
    detail, taken = [], defaultdict(int)
    for r in rows:
        taken[r["ticker"]] += 1
        if taken[r["ticker"]] <= int(limit):
            detail.append(r)

    out = totals + detail
    if tickers:
        endpoint = f"{SEC_DATA}/api/xbrl/companyconcept/"
    elif want_cn in ("BAIDU", "BIDU"):
        endpoint = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0001329099&type=6-K"
    else:
        endpoint = ALIBABA_IR
    meta = {
        "endpoint": endpoint,
        "who": who,
        "note": (
            "美股：SEC companyconcept，现金购买 PP&E，不含融资租赁新增（公司对外口径和指引常含融资租赁，数字对不上不是错）。"
            "单季：3 个月事实直接用，累计事实减上一段累计，第四季为全年减九个月。"
            "北美四云合计缺一家不出；不含甲骨文、CoreWeave 等。"
            "资本开支同比里含存储和元器件涨价，不等于算力增长。"
            "腾讯、阿里、百度：业绩稿人民币 capex，不与美元现金 capex 加总，三家之间也不加总。"
            "阿里财年截至 3 月，日历季按 quarter ended 归入。"
            "这是财报资本开支，不是 AI 专用 capex。"
        ),
        "count": len(out),
    }
    return out, meta


def cloud(who="alibaba", limit=4):
    """国内云收入。阿里 AI Cloud / 原 Cloud Intelligence；百度业绩稿里的云收入；腾讯只在稿件单列 cloud 时给出。"""
    who = (who or "alibaba").strip().upper()
    if who not in ("ALIBABA", "BABA", "BAIDU", "BIDU", "TENCENT", "0700", "CN"):
        raise SystemExit("[错误] ai cloud --who 为 alibaba|baidu|tencent|cn")
    rows = []
    if who in ("ALIBABA", "BABA", "CN"):
        docs, html = _alibaba_docs(limit)
        got = [r for r in _cn_rows(docs, "Alibaba", "BABA", "阿里云/AI Cloud 分部收入，人民币十亿元") if r["cloud_revenue_rmb_bn"] is not None]
        if who != "CN" and not got:
            return common.handoff_unparsed(
                html=html, stem="alibaba-cloud", url=ALIBABA_IR,
                reason="阿里业绩 PDF 未抽出云收入，请阅读全文。",
            )
        rows.extend(got)
    if who in ("BAIDU", "BIDU", "CN"):
        docs = _baidu_docs(limit)
        got = [r for r in _cn_rows(docs, "Baidu", "BIDU", "百度业绩稿 AI Cloud Infra 收入，人民币十亿元") if r["cloud_revenue_rmb_bn"] is not None]
        if who != "CN" and not got:
            return common.handoff_unparsed(
                text="\n".join(d["text"][:4000] for d in docs),
                stem="baidu-cloud",
                url="https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0001329099&type=6-K",
                reason="百度业绩稿未抽出云收入，请阅读全文。",
            )
        rows.extend(got)
    if who in ("TENCENT", "0700", "CN"):
        t_rows, ho = _tencent()
        if ho and who != "CN":
            return t_rows, ho
        # 腾讯业绩稿多数只给金融科技及企业服务，不单列云。这里不把企业服务当成云。
    rows = [r for r in rows if r.get("cloud_revenue_rmb_bn") is not None]
    rows.sort(key=lambda r: r.get("calendar_q") or "", reverse=True)
    if not rows:
        raise RuntimeError("云收入未取到。腾讯业绩稿通常不单列云收入。")
    return rows[: int(limit) * 3], {
        "note": "云收入是分部收入，不是 capex。阿里、百度、腾讯都是人民币，财年不同，不加总。",
        "count": len(rows),
    }
