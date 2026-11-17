#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SEC EDGAR 官方免费接口抓取器
================================
数据源（均为 SEC 官方免费接口，无需 Key）：
  1) company_tickers.json  -- ticker/公司名 -> CIK 映射
  2) data.sec.gov/submissions/CIK*.json -- 公司申报文件清单（filings.recent，约最近 1000 条）
  3) efts.sec.gov/LATEST/search-index -- 全文本检索
  4) www.sec.gov/Archives/edgar/data/* -- 文件原始 HTML 抓取
  5) www.sec.gov/Archives/edgar/daily-index -- 当日全市场申报流
  6) data.sec.gov/api/xbrl/frames -- 全市场 XBRL 横截面

合规：必须带描述性 User-Agent（含联系方式），限速 <=10 req/s；本脚本间隔 0.4s。
仅用 Python 标准库，零第三方依赖。

用法:
  python scripts/edgar_cli.py --lookup NVDA
  python scripts/edgar_cli.py --ticker NVDA --list --limit 10
  python scripts/edgar_cli.py --ticker NVDA --form 10-K --latest --out edgar_out
  python scripts/edgar_cli.py --ticker NVDA --form 8-K --since 2026-06-01 --all --out edgar_out
  python scripts/edgar_cli.py --search "memory supply" --forms 10-K,10-Q --start 2026-01-01 --end 2026-09-03
  python scripts/edgar_cli.py --search "HBM4" --forms 10-K --start 2026-01-01
  python scripts/edgar_cli.py --daily --form 8-K --limit 20
  python scripts/edgar_cli.py --frame 净利润 --year 2025 --quarter 1 --limit 20
"""
import argparse
import gzip
import json
import re
import sys
import time
import urllib.error
import urllib.request
import zlib
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode

UA = "WorkBuddy Research ResearchBot/1.0 (contact: research@example.com)"
SEC = "https://www.sec.gov"
DATA = "https://data.sec.gov"
TICKERS_URL = f"{SEC}/files/company_tickers.json"
ARCHIVES = "https://www.sec.gov/Archives/edgar/data"
SLEEP = 0.4

FORM_ALIASES = {
    "13F": "13F-HR",
    "13FHR": "13F-HR",
    "13F-HR": "13F-HR",
    "DEF14A": "DEF 14A",
    "DEF 14A": "DEF 14A",
    "10K": "10-K",
    "10-K": "10-K",
    "10Q": "10-Q",
    "10-Q": "10-Q",
    "8K": "8-K",
    "8-K": "8-K",
    "4": "4",
    "FORM4": "4",
}


def normalize_form(form):
    if not form:
        return None
    raw = form.strip().upper()
    compact = raw.replace(" ", "")
    return FORM_ALIASES.get(raw) or FORM_ALIASES.get(compact) or raw


def form_matches(actual, want):
    if not want:
        return True
    a = actual.strip().upper()
    w = normalize_form(want)
    return a == w or a.startswith(w + "/")


def fetch(url, timeout=30, retries=2, binary=False, allow_missing=False):
    headers = {
        "User-Agent": UA,
        "Accept": "application/json,text/html,*/*;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    }
    last = None
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                enc = (resp.headers.get("Content-Encoding") or "").lower()
            if enc == "gzip":
                raw = gzip.decompress(raw)
            elif enc == "deflate":
                raw = zlib.decompress(raw)
            return raw if binary else raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = e
            if allow_missing and e.code in (403, 404):
                return None
            if e.code in (403, 429, 500, 502, 503):
                time.sleep(3)
                continue
            raise
        except Exception as e:
            last = e
            time.sleep(2)
    raise RuntimeError(f"fetch failed {url}: {last}")


_cik_cache = None


def load_tickers():
    global _cik_cache
    if _cik_cache is None:
        d = json.loads(fetch(TICKERS_URL))
        by_ticker, by_name = {}, {}
        for row in d.values():
            t = row["ticker"].upper()
            cik = str(row["cik_str"]).zfill(10)
            nm = row["title"].lower()
            by_ticker[t] = cik
            by_name.setdefault(nm, []).append((row["ticker"], cik))
        _cik_cache = (by_ticker, by_name)
    return _cik_cache


def lookup(query):
    by_ticker, by_name = load_tickers()
    q = query.strip().upper()
    out = []
    if q in by_ticker:
        out.append((q, by_ticker[q], "ticker"))
    nl = query.strip().lower()
    for nm, hits in by_name.items():
        if nl == nm or nl in nm:
            for t, cik in hits[:3]:
                out.append((t, cik, "name"))
    seen, res = set(), []
    for t, cik, how in out:
        k = (t, cik)
        if k not in seen:
            seen.add(k)
            res.append((t, cik, how))
    return res


def get_submissions(cik):
    url = f"{DATA}/submissions/CIK{cik}.json"
    time.sleep(SLEEP)
    return json.loads(fetch(url))


def list_filings(cik, limit=15, form_filter=None, since=None):
    """从 filings.recent 取文件。limit=None 表示 recent 内全部匹配项。"""
    d = get_submissions(cik)
    rec = d.get("filings", {}).get("recent", {})
    forms, dates, accs, docs = (
        rec.get(k, [])
        for k in ("form", "filingDate", "accessionNumber", "primaryDocument")
    )
    rows = []
    for i in range(len(forms)):
        f = forms[i].upper()
        if not form_matches(f, form_filter):
            continue
        dt = dates[i] if i < len(dates) else ""
        if since and dt and dt < since:
            continue
        rows.append({
            "form": f,
            "date": dt,
            "accession": accs[i],
            "doc": docs[i] if i < len(docs) else "",
        })
        if limit is not None and len(rows) >= limit:
            break
    return rows, d.get("name", ""), cik


class _TextExtractor(HTMLParser):
    BLOCK = {
        "p", "div", "tr", "br", "li", "h1", "h2", "h3", "h4", "table",
        "section", "article", "hr", "ul", "ol",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif not self.skip and tag in self.BLOCK:
            self.out.append("\n")
        elif not self.skip and tag in ("td", "th"):
            self.out.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        elif not self.skip and tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)

    def text(self):
        t = "".join(self.out)
        t = re.sub(r"[ \t\u00a0]+", " ", t)
        t = re.sub(r"\n\s*\n+", "\n\n", t)
        return t.strip()


def fetch_filing(cik, accession, doc):
    acc = accession.replace("-", "")
    url = f"{ARCHIVES}/{cik}/{acc}/{doc}"
    time.sleep(SLEEP)
    html = fetch(url, timeout=60)
    p = _TextExtractor()
    p.feed(html)
    return url, p.text()


def _search_total(payload):
    total = (payload.get("hits") or {}).get("total", 0)
    if isinstance(total, dict):
        return total.get("value", 0)
    return total or 0


def fulltext_search(q, forms=None, start=None, end=None, limit=10):
    params = {"q": q, "output": "json"}
    if forms:
        params["forms"] = forms
    if start or end:
        params["dateRange"] = "custom"
        params["startdt"] = start or "2000-01-01"
        params["enddt"] = end or date.today().isoformat()
    url = "https://efts.sec.gov/LATEST/search-index?" + urlencode(params)
    time.sleep(SLEEP)
    d = json.loads(fetch(url))
    hits = d.get("hits", {}).get("hits", [])
    results = []
    for h in hits[:limit]:
        s = h.get("_source", {})
        display = s.get("display_names", "")
        if isinstance(display, list):
            display = "; ".join(str(x) for x in display)
        ciks = s.get("ciks") or [""]
        results.append({
            "display": display,
            "form": s.get("form", ""),
            "date": s.get("file_date", ""),
            "ciks": ciks[0] if isinstance(ciks, list) else ciks,
            "adsh": s.get("adsh", ""),
            "file_type": s.get("file_type", ""),
            "period": s.get("period_ending", ""),
        })
    return _search_total(d), results


def _recent_weekdays(n):
    d = date.today()
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return out


def _parse_ymd(s):
    raw = (s or "").replace("-", "").strip()
    if len(raw) != 8 or not raw.isdigit():
        raise SystemExit("[错误] --date 用 YYYY-MM-DD 或 YYYYMMDD")
    datetime.strptime(raw, "%Y%m%d")
    return raw


def _form_list(form):
    if not form:
        return None
    return [normalize_form(x) for x in form.split(",") if x.strip()]


def daily_filings(day=None, forms=None):
    """EDGAR daily-index。day=YYYYMMDD；不传则回退近 7 个工作日。"""
    wanted = forms
    for d in ([day] if day else _recent_weekdays(7)):
        dt = datetime.strptime(d, "%Y%m%d")
        qtr = (dt.month - 1) // 3 + 1
        url = f"{SEC}/Archives/edgar/daily-index/{dt.year}/QTR{qtr}/form.{d}.idx"
        time.sleep(SLEEP)
        raw = fetch(url, allow_missing=True)
        if raw is None:
            continue
        lines = raw.splitlines()
        start = next((i + 1 for i, L in enumerate(lines) if L.startswith("---")), 11)
        filings, by_form = [], {}
        for L in lines[start:]:
            m = re.search(
                r"^(\S+(?:\s+\S+)*?)\s{2,}(.+?)\s+(\d{1,10})\s+(\d{8})\s+(edgar/\S+)",
                L.strip(),
            )
            if not m:
                continue
            form, company, cik, filed, path = m.group(1).strip(), m.group(2).strip(), m.group(3), m.group(4), m.group(5)
            by_form[form] = by_form.get(form, 0) + 1
            if wanted and not any(form_matches(form, w) for w in wanted):
                continue
            filings.append({
                "form": form,
                "company": company,
                "cik": cik,
                "date": filed,
                "url": f"{SEC}/Archives/{path}",
            })
        if by_form:
            return {
                "date": d,
                "url": url,
                "total": sum(by_form.values()),
                "by_form": dict(sorted(by_form.items(), key=lambda x: -x[1])),
                "filings": filings,
            }
    if day:
        raise RuntimeError(f"该日无 EDGAR daily-index: {day}")
    raise RuntimeError("未找到近 7 个工作日的 EDGAR daily-index")


XBRL_TAGS = {
    "营业收入": "Revenues",
    "营业收入(合同)": "RevenueFromContractWithCustomerExcludingAssessedTax",
    "净利润": "NetIncomeLoss",
    "研发费用": "ResearchAndDevelopmentExpense",
    "毛利": "GrossProfit",
    "经营利润": "OperatingIncomeLoss",
    "总资产": "Assets",
    "股东权益": "StockholdersEquity",
    "现金及等价物": "CashAndCashEquivalentsAtCarryingValue",
    "经营现金流": "NetCashProvidedByUsedInOperatingActivities",
    "资本开支": "PaymentsToAcquirePropertyPlantAndEquipment",
    "长期负债": "LongTermDebtNoncurrent",
    "稀释EPS": "EarningsPerShareDiluted",
}

_INSTANT_TAGS = {
    "Assets",
    "StockholdersEquity",
    "CashAndCashEquivalentsAtCarryingValue",
    "LongTermDebtNoncurrent",
}

_SHARE_TAGS = {"EarningsPerShareDiluted"}


def _frame_period(year, quarter, instant):
    if instant:
        return f"CY{year}Q{quarter}I" if quarter else f"CY{year}Q4I"
    return f"CY{year}Q{quarter}" if quarter else f"CY{year}"


def market_frame(tag, year, quarter=None, unit=None, instant=None, limit=20, ascending=False):
    """全市场 XBRL frames。返回按数值排序的前 limit 家，附 count。"""
    raw_tag = XBRL_TAGS.get(tag, tag)
    unit = unit or ("USD/shares" if raw_tag in _SHARE_TAGS else "USD")
    guess = (raw_tag in _INSTANT_TAGS) if instant is None else instant
    attempts = [guess] if instant is not None else [guess, not guess]
    last = None
    for is_instant in attempts:
        period = _frame_period(year, quarter, is_instant)
        url = f"{DATA}/api/xbrl/frames/us-gaap/{raw_tag}/{unit}/{period}.json"
        time.sleep(SLEEP)
        try:
            j = json.loads(fetch(url, timeout=45))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                last = e
                continue
            raise
        rows = [{
            "cik": d.get("cik"),
            "entity": d.get("entityName"),
            "value": d.get("val"),
            "end": d.get("end"),
        } for d in j.get("data", []) if d.get("val") is not None]
        rows.sort(key=lambda x: x["value"], reverse=not ascending)
        return {
            "tag": raw_tag,
            "period": period,
            "unit": unit,
            "instant": is_instant,
            "count": len(rows),
            "url": url,
            "data": rows[: int(limit)] if limit else rows,
        }
    raise RuntimeError(f"SEC frames 无此周期: tag={raw_tag} year={year} quarter={quarter} ({last})")


def save_md(out_dir, fname, text):
    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    p = d / fname
    p.write_text(text, encoding="utf-8")
    return p


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="SEC EDGAR 免费接口工具")
    ap.add_argument("--lookup", help="ticker 或公司名 -> CIK")
    ap.add_argument("--ticker", help="美股 ticker（如 NVDA）")
    ap.add_argument("--list", action="store_true", help="列出最近申报文件")
    ap.add_argument("--form", help="表单类型: 10-K/10-Q/8-K/13F-HR/4/DEF 14A")
    ap.add_argument("--latest", action="store_true", help="抓最新一份指定表单全文")
    ap.add_argument("--all", action="store_true", help="抓 recent 中匹配的全部指定表单")
    ap.add_argument("--since", help="起始日期 YYYY-MM-DD")
    ap.add_argument("--limit", type=int, default=15, help="list/search 条数(默认15)")
    ap.add_argument("--search", help="全文本检索关键词")
    ap.add_argument("--forms", help="检索限定表单, 逗号分隔: 10-K,10-Q")
    ap.add_argument("--start", help="检索起 YYYY-MM-DD")
    ap.add_argument("--end", help="检索止 YYYY-MM-DD")
    ap.add_argument("--daily", action="store_true", help="当日全市场申报流（daily-index）")
    ap.add_argument("--date", help="daily 日期 YYYY-MM-DD 或 YYYYMMDD；缺省回退最近交易日")
    ap.add_argument("--frame", help="全市场 XBRL 横截面：中文别名或 us-gaap 标签；list 看别名")
    ap.add_argument("--year", type=int, help="frames 日历年，如 2025")
    ap.add_argument("--quarter", type=int, choices=(1, 2, 3, 4), help="frames 季度；缺省为年度")
    ap.add_argument("--unit", default=None, help="frames 单位，默认 USD（EPS 为 USD/shares）")
    ap.add_argument("--asc", action="store_true", help="frames 按数值升序（默认降序）")
    ap.add_argument("--out", default="edgar_out", help="输出目录")
    args = ap.parse_args()

    if args.lookup:
        res = lookup(args.lookup)
        if not res:
            print(f"[!] 未找到: {args.lookup}（试试完整公司名或确认是美股）")
            sys.exit(1)
        print(f"'{args.lookup}' 匹配 {len(res)} 项:")
        for t, cik, how in res[:10]:
            print(f"  {t:<8} CIK={cik}  ({how})")
        return

    if args.search:
        total, results = fulltext_search(
            args.search,
            forms=args.forms,
            start=args.start,
            end=args.end,
            limit=args.limit,
        )
        print(f"全文本检索 '{args.search}': 命中 {total} 份文件，显示前 {len(results)} 份:")
        for r in results:
            print(f"  [{r['form']}] {r['date']}  {r['display']}")
            print(f"      period={r['period']} adsh={r['adsh']} cik={r['ciks']}")
        return

    if args.daily:
        day = _parse_ymd(args.date) if args.date else None
        snap = daily_filings(day=day, forms=_form_list(args.form))
        print(
            f"SEC EDGAR daily-index {snap['date']}  共 {snap['total']} 份"
            f"  来源: {snap['url']}"
        )
        print("按表单:")
        for form, n in list(snap["by_form"].items())[:20]:
            print(f"  {form:<10} {n}")
        shown = snap["filings"][: args.limit]
        if args.form:
            print(f"显示 form={args.form} 前 {len(shown)} 条（匹配 {len(snap['filings'])}）:")
            for r in shown:
                print(f"  [{r['form']}] {r['date']}  {r['company']}  CIK={r['cik']}")
                print(f"      {r['url']}")
        return

    if args.frame:
        if args.frame.lower() in ("list", "tags", "help"):
            print("frames 中文别名 → us-gaap 标签:")
            for k, v in XBRL_TAGS.items():
                print(f"  {k:<12} {v}")
            print("也可直接传原始标签，如 ResearchAndDevelopmentExpense")
            return
        if not args.year:
            ap.error("--frame 需要 --year")
        frame = market_frame(
            args.frame, args.year, args.quarter, unit=args.unit,
            limit=args.limit, ascending=args.asc,
        )
        print(
            f"SEC EDGAR frames  {frame['tag']}  {frame['period']}  {frame['unit']}"
            f"  覆盖 {frame['count']} 家  来源: {frame['url']}"
        )
        print(f"{'升序' if args.asc else '降序'}前 {len(frame['data'])} 家:")
        for r in frame["data"]:
            print(f"  {r['value']:>18}  {r['entity']}  CIK={r['cik']}  end={r['end']}")
        return

    if not args.ticker:
        ap.error("需要 --lookup / --search / --daily / --frame / --ticker 之一")

    ciks = [c for t, c, _ in lookup(args.ticker) if t.upper() == args.ticker.upper()]
    if not ciks:
        print(f"[!] ticker 未找到: {args.ticker}")
        sys.exit(1)
    cik = ciks[0]

    if args.latest or args.all:
        if not args.form:
            ap.error("--latest / --all 需要 --form")
        rows, name, _ = list_filings(
            cik,
            limit=None if args.all else 1,
            form_filter=args.form,
            since=args.since,
        )
        if not rows:
            print(
                f"[!] 未找到 {args.ticker} 的 {normalize_form(args.form)}"
                + (f" (since {args.since})" if args.since else "")
            )
            sys.exit(1)
        for r in rows:
            url, text = fetch_filing(cik, r["accession"], r["doc"])
            fn = f"{args.ticker.upper()}_{r['form'].replace('/', 'A')}_{r['date'].replace('-', '')}.md"
            header = (
                f"# {args.ticker.upper()} ({name}) {r['form']} 申报于 {r['date']}\n\n"
                f"- 来源: {url}\n- accession: {r['accession']}\n\n"
            )
            p = save_md(args.out, fn, header + text)
            print(f"[OK] {r['form']} {r['date']} -> {p}  (正文 {len(text)} 字符)")
        return

    rows, name, _ = list_filings(cik, limit=args.limit, form_filter=args.form, since=args.since)
    print(
        f"{args.ticker.upper()} ({name}, CIK={cik}) 最近申报"
        + (f" [form={normalize_form(args.form)}]" if args.form else "")
        + ":"
    )
    for r in rows:
        doc = f"  doc={r['doc']}" if r["doc"] else ""
        print(f"  {r['date']}  {r['form']:<8} {r['accession']}{doc}")
    if not rows:
        print("  (无匹配)")


if __name__ == "__main__":
    main()
