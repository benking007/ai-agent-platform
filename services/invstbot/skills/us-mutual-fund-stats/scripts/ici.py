#!/usr/bin/env python3
"""Download ICI Fact Book files and parse all public statistical HTML releases."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import date
from html.parser import HTMLParser
from io import BytesIO, StringIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

HOST_FB = "https://icifactbook.org"
HOST_ICI = "https://www.ici.org"
UA = "us-mutual-fund-stats/1.0 (personal research)"

SECTIONS = {
    1: range(1, 9),
    2: range(9, 15),
    3: range(15, 35),
    4: range(35, 42),
    5: range(42, 60),
    6: range(60, 63),
    7: range(63, 65),
    8: range(65, 67),
    9: range(67, 70),
}

TABLES = {
    1: "Mutual Funds: Total Net Assets, Number of Funds, and Number of Share Classes",
    2: "Mutual Funds: Total Sales, New Sales, Exchange Sales, Redemptions, and Exchange Redemptions",
    3: "Mutual Funds: Total Net Assets",
    4: "Mutual Funds: Total Net Assets by Composite Investment Objective",
    5: "Mutual Funds: Number of Funds",
    6: "Mutual Funds: Number of Funds by Composite Investment Objective",
    7: "Mutual Funds: Number of Share Classes",
    8: "Mutual Funds: Number of Share Classes by Composite Investment Objective",
    9: "Closed-End Funds: Total Assets and Number of Funds by Type of Fund",
    10: "Closed-End Funds: Gross Issuance, Gross Redemptions, and Net Issuance by Type of Fund",
    11: "Exchange-Traded Funds: Total Net Assets by Type of Fund",
    12: "Exchange-Traded Funds: Number of Funds by Type of Fund",
    13: "Exchange-Traded Funds: Net Issuance by Type of Fund",
    14: "Unit Investment Trusts: Total Net Assets, Number of Trusts, and Total Deposits by Type of Trust",
    15: "Long-Term Mutual Funds: Liquid Assets and Liquid Assets as a Percentage of Total Net Assets",
    16: "Long-Term Mutual Funds: Liquid Assets as a Percentage of Total Net Assets by Composite Investment Objective",
    17: "Long-Term Mutual Funds: Net New Cash Flow, Total Net Assets, and Flows as a Percentage of Previous Year's Total Net Assets",
    18: "Equity Mutual Funds: Net New Cash Flow and Components of Net New Cash Flow",
    19: "Hybrid Mutual Funds: Net New Cash Flow and Components of Net New Cash Flow",
    20: "Bond Mutual Funds: Net New Cash Flow and Components of Net New Cash Flow",
    21: "Long-Term Mutual Funds: Net New Cash Flow by Composite Investment Objective",
    22: "Long-Term Mutual Funds: New Sales by Composite Investment Objective",
    23: "Long-Term Mutual Funds: Exchange Sales by Composite Investment Objective",
    24: "Long-Term Mutual Funds: Regular Redemptions by Composite Investment Objective",
    25: "Long-Term Mutual Funds: Exchange Redemptions by Composite Investment Objective",
    26: "Long-Term Mutual Funds: Annual Redemption Rates",
    27: "Long-Term Mutual Funds: Portfolio Holdings: Value and Percentage of Total Net Assets",
    28: "Long-Term Mutual Funds: Portfolio Holdings as a Percentage of Total Net Assets by Type of Fund",
    29: "Long-Term Mutual Funds: Paid and Reinvested Dividends by Type of Fund",
    30: "Long-Term Mutual Funds: Paid and Reinvested Capital Gains by Type of Fund",
    31: "Long-Term Mutual Funds: Portfolio Purchases, Sales, and Net Purchases by Type of Security",
    32: "Equity Mutual Funds: Portfolio Purchases, Sales, and Net Purchases by Type of Security",
    33: "Hybrid Mutual Funds: Portfolio Purchases, Sales, and Net Purchases by Type of Security",
    34: "Bond Mutual Funds: Portfolio Purchases, Sales, and Net Purchases by Type of Security",
    35: "Money Market Funds: Total Net Assets, Number of Funds, and Number of Share Classes by Type of Fund",
    36: "Money Market Funds: Total Net Assets by Type of Fund",
    37: "Money Market Funds: Net New Cash Flow by Type of Fund",
    38: "Money Market Funds: Net New Cash Flow and Components of Net New Cash Flow",
    39: "Money Market Funds: Paid and Reinvested Dividends by Type of Fund",
    40: "Taxable Government Money Market Funds: Asset Composition as a Percentage of Total Net Assets",
    41: "Taxable Prime Money Market Funds: Asset Composition as a Percentage of Total Net Assets",
    42: "Active and Index Mutual Funds: Total Net Assets",
    43: "Active and Index Mutual Funds: Net New Cash Flow",
    44: "Active and Index Mutual Funds: Number of Funds",
    45: "Active and Index Mutual Funds: Number of Share Classes",
    46: "Alternative Strategy Mutual Funds: Total Net Assets, Net New Cash Flow, Number of Funds, and Number of Share Classes",
    47: "Emerging Market Debt Mutual Funds: Total Net Assets, Net New Cash Flow, Number of Funds, and Number of Share Classes",
    48: "Floating-Rate High-Yield Bond Mutual Funds: Total Net Assets, Net New Cash Flow, Number of Funds, and Number of Share Classes",
    49: "Funds of Funds: Total Net Assets, Net New Cash Flow, Number of Funds, and Number of Share Classes",
    50: "Funds of Funds: Components of Net New Cash Flow",
    51: "Inflation-Protected and TIPS Mutual Funds: Total Net Assets, Net New Cash Flow, Number of Funds, and Number of Share Classes",
    52: "Mutual Funds by Market Capitalization: Total Net Assets and Net New Cash Flow by Type of Fund",
    53: "Mutual Funds by Market Capitalization: Number of Funds and Number of Share Classes by Type of Fund",
    54: "Sector Mutual Funds: Total Net Assets and Net New Cash Flow by Type of Fund",
    55: "Sector Mutual Funds: Number of Funds and Number of Share Classes by Type of Fund",
    56: "Target Date and Lifestyle Mutual Funds: Total Net Assets, Net New Cash Flow, Number of Funds, and Number of Share Classes",
    57: "Target Date and Lifestyle Mutual Funds: Components of Net New Cash Flow",
    58: "Variable Annuity Mutual Funds: Total Net Assets, Net New Cash Flow, and Number of Funds",
    59: "Variable Annuity Mutual Funds: Components of Net New Cash Flow",
    60: "Mutual Funds: Total Net Assets Held in Individual and Institutional Accounts",
    61: "Mutual Funds: Total Net Assets of Institutional Investors by Type of Institution and Type of Fund",
    62: "Taxable Money Market Funds: Total Net Assets of Institutional Investors by Type of Institution and Type of Fund",
    63: "Mutual Funds: DC Plan Assets and Estimated Net New Cash Flow by Type of Fund",
    64: "Mutual Funds: IRA Assets and Estimated Net New Cash Flow by Type of Fund",
    65: "Registered Investment Companies: Number of Funds",
    66: "Registered Investment Companies: Total Net Assets",
    67: "Worldwide Regulated Open-End Funds: Total Net Assets",
    68: "Worldwide Regulated Open-End Funds: Number of Funds",
    69: "Worldwide Regulated Open-End Funds: Net Sales",
}

SECTION_NAMES = {
    1: "US Mutual Fund Totals",
    2: "US Closed-End Funds, Exchange-Traded Funds, and Unit Investment Trusts",
    3: "US Long-Term Mutual Funds",
    4: "US Money Market Funds",
    5: "Additional Categories of US Mutual Funds",
    6: "Institutional Investors in the US Mutual Fund Industry",
    7: "Retirement Account Investing in US Mutual Funds",
    8: "US-Registered Investment Companies",
    9: "Worldwide Regulated Open-End Fund Totals",
}

# 公开 HTML 统计稿。会员 xls（/statistical-report/*.xls 且需登录）不在此列。
# freq: latest=固定最新页; monthly=YYYY-MM; quarterly=YYYY-Qn; annual=YYYY
# 月度/季度公开页只留最新一期，旧 path 会 200 跳到当前稿；cmd_release 按标题核对 --period。
RELEASES = {
    "trends": {
        "freq": "monthly",
        "title": "Trends in Mutual Fund Investing",
        "path": "/research/stats/trends_{mm}_{yy}",
    },
    "etf": {
        "freq": "monthly",
        "title": "Exchange-Traded Fund Data",
        "path": "/research/stats/etf/etfs_{mm}_{yy}",
    },
    "combined": {
        "freq": "monthly",
        "title": "Active and Index Combined Long-Term Mutual Funds and ETFs",
        "path": "/research/stats/combined_active_index_{mm}{yy}",
    },
    "uit": {
        "freq": "monthly",
        "title": "Unit Investment Trust Deposits",
        "path": "/research/stats/uit/uits_{mm}_{yy}",
    },
    "mmf_holdings": {
        "freq": "monthly",
        "title": "Taxable Money Market Fund Holdings",
        "path": "/research/stats/mmfsummary/nmfp_{mm}_{yy}",
    },
    "mmf": {
        "freq": "latest",
        "title": "Money Market Fund Assets (weekly)",
        "path": "/research/stats/mmf",
    },
    "flows": {
        "freq": "latest",
        "title": "Estimated Long-Term Mutual Fund Flows (weekly)",
        "path": "/research/stats/flows",
    },
    "etf_flows": {
        "freq": "latest",
        "title": "Estimated ETF Net Issuance (weekly)",
        "path": "/research/stats/etf_flows",
    },
    "combined_flows": {
        "freq": "latest",
        "title": "Combined Estimated Long-Term Flows and ETF Net Issuance (weekly)",
        "path": "/research/stats/combined_flows",
    },
    "cef": {
        "freq": "quarterly",
        "title": "Closed-End Fund Assets",
        "path": "/research/stats/closedend/cef_q{q}_{yy}",
    },
    "retirement": {
        "freq": "quarterly",
        "title": "Quarterly Retirement Market Data",
        "path": "/statistical-report/ret_{yy}_q{q}",
    },
    "worldwide": {
        "freq": "quarterly",
        "title": "Worldwide Regulated Open-End Fund Assets and Flows",
        "path": "/statistical-report/ww_q{q}_{yy}",
    },
    "plan529": {
        "freq": "annual",
        "title": "529 Plan Program Statistics (year-end)",
        "path": "/research/stats/529s/529s_{yy}_q4",
    },
    "defs": {
        "freq": "latest",
        "title": "ICI Statistical Classification Definitions",
        "path": "/iob_update",
    },
}


def die(msg: str, code: int = 1) -> None:
    print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False), file=sys.stderr)
    raise SystemExit(code)


def emit(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, default=str))


def fetch(url: str) -> tuple[bytes, str]:
    host = urlparse(url).netloc.lower()
    allowed = ("icifactbook.org", "www.icifactbook.org", "www.ici.org", "ici.org")
    if host not in allowed:
        die(f"只允许 icifactbook.org / ici.org：{url}")
    req = Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        with urlopen(req, timeout=60) as resp:
            return resp.read(), resp.geturl()
    except HTTPError as e:
        extra = ""
        if e.code == 403 and "ici.org" in host:
            extra = "。用网页读取工具打开该 URL；不要改走需登录的 /statistical-report/*.xls"
        die(f"HTTP {e.code}：{url}{extra}")
    except URLError as e:
        die(f"无法访问：{e.reason}")


def yy(year: int) -> str:
    return f"{year % 100:02d}"


def table_url(year: int, table_id: int) -> str:
    return f"{HOST_FB}/xls/{yy(year)}-fb-table-{table_id:02d}.xlsx"


def factbook_url(year: int, what: str) -> str:
    y = str(year)
    if what == "full":
        return f"{HOST_FB}/pdf/{y}-factbook.pdf"
    if what == "quick":
        return f"{HOST_FB}/pdf/{y}-factbook-quick-facts-guide.pdf"
    if what in ("app-a", "appa"):
        return f"{HOST_FB}/pdf/{y}-factbook-app-a.pdf"
    if what in ("app-b", "appb"):
        return f"{HOST_FB}/pdf/{y}-factbook-app-b.pdf"
    m = re.fullmatch(r"ch(\d+)", what)
    if not m:
        die(f"--what 只能是 full / quick / ch1–ch8 / app-a / app-b：{what}")
    n = int(m.group(1))
    if n < 1 or n > 8:
        die("--what chN 仅支持 ch1–ch8")
    return f"{HOST_FB}/pdf/{y}-factbook-ch{n}.pdf"


def parse_ids(text: str) -> list[int]:
    out: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            die(f"表号必须是 1–69：{part}")
        n = int(part)
        if n < 1 or n > 69:
            die(f"表号必须是 1–69：{n}")
        if n not in out:
            out.append(n)
    if not out:
        die("未给出表号")
    return out


def cell(v):
    if v is None:
        return None
    if isinstance(v, str):
        s = v.replace("\xa0", " ").strip()
        if not s or s in {"-", "–", "—"} or set(s) <= {"-", "–", "—", " "}:
            return None
        return s
    if isinstance(v, float) and v == int(v):
        return int(v)
    return v


def is_year(v) -> bool:
    if isinstance(v, int):
        return 1900 <= v <= 2100
    if isinstance(v, float) and v == int(v):
        return 1900 <= int(v) <= 2100
    if isinstance(v, str) and v.isdigit() and len(v) == 4:
        return 1900 <= int(v) <= 2100
    return False


def parse_xlsx(data: bytes) -> dict:
    try:
        import openpyxl
    except ImportError:
        die("缺少 openpyxl：pip install openpyxl")
    wb = openpyxl.load_workbook(BytesIO(data), data_only=True)
    ws = wb.active
    for rng in list(ws.merged_cells.ranges):
        val = ws.cell(rng.min_row, rng.min_col).value
        ws.unmerge_cells(str(rng))
        for r in range(rng.min_row, rng.max_row + 1):
            for c in range(rng.min_col, rng.max_col + 1):
                if ws.cell(r, c).value is None:
                    ws.cell(r, c).value = val
    raw = [[cell(c) for c in row] for row in ws.iter_rows(values_only=True)]
    while raw and all(v is None for v in raw[-1]):
        raw.pop()
    year_idx = next((i for i, row in enumerate(raw) if row and is_year(row[0])), None)
    title = None
    subtitle = None
    for row in raw[: year_idx or 8]:
        vals = [v for v in row if v is not None]
        if not vals:
            continue
        if isinstance(vals[0], str) and (vals[0].startswith("Data Section") or vals[0].startswith("Table")):
            continue
        if title is None and isinstance(vals[0], str):
            title = vals[0]
        elif subtitle is None and isinstance(vals[0], str):
            subtitle = vals[0]
    headers: list[list] = []
    rows: list[list] = []
    notes: list[str] = []
    if year_idx is None:
        return {"title": title, "unit": subtitle, "headers": [], "columns": [], "rows": [], "notes": notes}
    i = year_idx - 1
    while i >= 0 and len(headers) < 3:
        row = raw[i]
        if not any(v is not None for v in row):
            if headers:
                break
            i -= 1
            continue
        first = row[0]
        if isinstance(first, str) and (
            first.startswith("Table") or first.startswith("Data Section") or len(first) > 80
        ):
            break
        if isinstance(first, str) and all(v is None for v in row[1:]) and first.lower() != "year":
            if subtitle is None:
                subtitle = first
            break
        headers.append(row)
        i -= 1
    headers.reverse()
    for row in raw[year_idx:]:
        if not row or row[0] is None:
            continue
        if isinstance(row[0], str) and row[0].lower().startswith("note"):
            notes.append(" ".join(str(v) for v in row if v is not None))
            continue
        if is_year(row[0]):
            y = int(row[0])
            rows.append([y, *row[1:]])
    ncols = max((len(r) for r in headers + rows), default=0)
    headers = [r + [None] * (ncols - len(r)) for r in headers]
    rows = [r + [None] * (ncols - len(r)) for r in rows]
    columns = []
    for j in range(ncols):
        parts = []
        for row in headers:
            if j < len(row) and row[j] is not None:
                p = str(row[j]).strip()
                if not parts or parts[-1] != p:
                    parts.append(p)
        columns.append(" / ".join(parts) if parts else ("Year" if j == 0 else f"col{j}"))
    keep = [j for j in range(len(columns)) if j == 0 or any(len(r) > j and r[j] is not None for r in rows)]
    headers = [[r[j] for j in keep] for r in headers]
    rows = [[r[j] for j in keep] for r in rows]
    columns = [columns[j] for j in keep]
    counts: dict[str, int] = {}
    named = []
    for name in columns:
        counts[name] = counts.get(name, 0) + 1
        named.append(name if counts[name] == 1 else f"{name} ({counts[name]})")
    return {
        "title": title,
        "unit": subtitle,
        "headers": headers,
        "columns": named,
        "rows": rows,
        "notes": notes,
    }


class TableHTMLParser(HTMLParser):
    SKIP = {"script", "style", "nav", "footer", "noscript", "header"}

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[dict] = []
        self.title = ""
        self._skip = 0
        self._in_table = False
        self._in_caption = False
        self._in_cell = False
        self._cell_tag = ""
        self._cell: list[str] = []
        self._row: list[str] = []
        self._rows: list[list[str]] = []
        self._caption: list[str] = []
        self._h1: list[str] = []
        self._in_h1 = False
        self._last_heading = ""
        self._in_h = False
        self._hbuf: list[str] = []
        self.paragraphs: list[str] = []
        self._in_p = False
        self._pbuf: list[str] = []
        self.doc_title = ""
        self._in_title = False
        self._title_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title" and not self._in_title:
            self._in_title = True
            self._title_buf = []
        if self._skip:
            if tag in self.SKIP:
                self._skip += 1
            return
        if tag in self.SKIP:
            self._skip = 1
            return
        if tag == "h1":
            self._in_h1 = True
            self._h1 = []
        if tag in {"h2", "h3", "h4", "h5"}:
            self._in_h = True
            self._hbuf = []
        if tag == "p" and not self._in_table:
            self._in_p = True
            self._pbuf = []
        if tag == "table":
            self._in_table = True
            self._rows = []
            self._caption = []
            self._row = []
        elif tag == "caption" and self._in_table:
            self._in_caption = True
        elif tag in {"td", "th"} and self._in_table:
            self._in_cell = True
            self._cell_tag = tag
            self._cell = []
        elif tag == "tr" and self._in_table:
            self._row = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self._in_title:
            self._in_title = False
            self.doc_title = " ".join("".join(self._title_buf).split())
        if self._skip:
            if tag in self.SKIP:
                self._skip -= 1
            return
        if tag == "h1":
            self._in_h1 = False
            self.title = " ".join("".join(self._h1).split())
        if tag == "p" and self._in_p:
            self._in_p = False
            text = " ".join("".join(self._pbuf).split())
            if text and self.title and len(self.paragraphs) < 20:
                self.paragraphs.append(text)
        if tag in {"h2", "h3", "h4", "h5"} and self._in_h:
            self._in_h = False
            self._last_heading = " ".join("".join(self._hbuf).split())
        if tag in {"td", "th"} and self._in_cell:
            self._row.append(" ".join("".join(self._cell).split()))
            self._in_cell = False
        elif tag == "tr" and self._in_table:
            if any(c for c in self._row):
                self._rows.append(self._row)
            self._row = []
        elif tag == "caption":
            self._in_caption = False
        elif tag == "table" and self._in_table:
            cap = " ".join("".join(self._caption).split()) or self._last_heading
            if len(self._rows) >= 2:
                self.tables.append({"caption": cap, "rows": self._rows})
            self._in_table = False

    def handle_data(self, data: str) -> None:
        data = data.replace("\xad", "")
        if self._in_title:
            self._title_buf.append(data)
        if self._skip:
            return
        if self._in_h1:
            self._h1.append(data)
        if self._in_h:
            self._hbuf.append(data)
        if self._in_caption:
            self._caption.append(data)
        if self._in_cell:
            self._cell.append(data)
        if self._in_p:
            self._pbuf.append(data)


def parse_release_html(html: str) -> dict:
    if "Access Denied" in html[:500]:
        die("ici.org 返回 Access Denied。用网页读取工具打开该 URL")
    p = TableHTMLParser()
    p.feed(html)
    title = p.title or re.sub(r"\s*\|\s*Investment Company Institute\s*$", "", p.doc_title).strip()
    return {"title": title, "tables": p.tables, "paragraphs": p.paragraphs}


MONTH_NAME = {
    "january": "01",
    "february": "02",
    "march": "03",
    "april": "04",
    "may": "05",
    "june": "06",
    "july": "07",
    "august": "08",
    "september": "09",
    "october": "10",
    "november": "11",
    "december": "12",
}
QUARTER_NAME = {"first": "1", "second": "2", "third": "3", "fourth": "4"}


def period_from_title(freq: str, title: str) -> str | None:
    t = title.lower()
    if freq == "monthly":
        m = re.search(
            r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+(20\d{2})\b",
            t,
        )
        return f"{m.group(2)}-{MONTH_NAME[m.group(1)]}" if m else None
    if freq == "quarterly":
        m = re.search(r"\b(first|second|third|fourth)\s+quarter\s+(20\d{2})\b", t)
        return f"{m.group(2)}-Q{QUARTER_NAME[m.group(1)]}" if m else None
    if freq == "annual":
        m = re.search(r"\b(20\d{2})\b", t)
        return m.group(1) if m else None
    return None


def check_release_period(freq: str, requested: str, title: str, final_url: str) -> None:
    actual = period_from_title(freq, title or "")
    if actual is None:
        die(f"无法从标题核对稿期（请求 {requested}）：{title or '(空标题)'}")
    if actual.upper() != requested.upper():
        die(
            f"ici.org 公开 HTML 只保留该系列最新一期：请求 {requested}，实际稿期 {actual}。"
            f"不能把该页当作 {requested} 写入时间序列。{final_url}"
        )


def period_fields(freq: str, period: str | None) -> dict[str, str]:
    if freq == "latest":
        return {}
    if not period:
        die(f"该系列需要 --period")
    if freq == "monthly":
        m = re.fullmatch(r"(20\d{2})-(\d{2})", period)
        if not m:
            die("--period 格式为 YYYY-MM")
        month = int(m.group(2))
        if month < 1 or month > 12:
            die("--period 月份无效")
        return {"yy": yy(int(m.group(1))), "mm": f"{month:02d}"}
    if freq == "quarterly":
        m = re.fullmatch(r"(20\d{2})-Q([1-4])", period, re.I)
        if not m:
            die("--period 格式为 YYYY-Qn，如 2026-Q2")
        return {"yy": yy(int(m.group(1))), "q": m.group(2)}
    if freq == "annual":
        m = re.fullmatch(r"(20\d{2})", period)
        if not m:
            die("--period 格式为 YYYY")
        return {"yy": yy(int(m.group(1)))}
    die(f"未知频次：{freq}")


def release_url(kind: str, period: str | None) -> str:
    if kind not in RELEASES:
        die(f"未知 --type：{kind}。可用：{', '.join(RELEASES)}")
    spec = RELEASES[kind]
    fields = period_fields(spec["freq"], period)
    try:
        path = spec["path"].format(**fields)
    except KeyError:
        die(f"{kind} 需要 --period")
    return HOST_ICI + path


def decode_html(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def fetch_release(url: str) -> dict:
    raw, final_url = fetch(url)
    if raw[:4] == b"%PDF":
        die("该 URL 是 PDF，用 factbook 或 get --out 下载")
    html = decode_html(raw)
    parsed = parse_release_html(html)
    parsed["url"] = final_url
    parsed["html"] = html
    return parsed


def _handoff_html(html: str, url: str, reason: str) -> dict:
    out_dir = Path("downloads") / "unparsed"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "ici-release.txt"
    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", html or "")
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    path.write_text(html or text, encoding="utf-8", errors="replace")
    cap = 60000
    truncated = len(text) > cap
    return {
        "ok": True,
        "handoff": True,
        "file": str(path),
        "url": url,
        "reason": reason,
        "text": text if not truncated else text[:cap] + "\n\n[已截断，请 Read file 阅读全文]",
        "truncated": truncated,
        "note": "表格解析失败。请阅读 file 全文抽取数字，禁止用邻近数据顶替。",
    }


def write_csv(path: Path, columns: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(columns)
        w.writerows(rows)


def catalog_tables(year: int) -> dict:
    items = []
    for sec, ids in SECTIONS.items():
        items.append(
            {
                "section": sec,
                "name": SECTION_NAMES[sec],
                "tables": [{"id": i, "title": TABLES[i]} for i in ids],
            }
        )
    return {
        "edition": year,
        "index": f"{HOST_FB}/{yy(year)}-fb-data-tables.html",
        "sections": items,
    }


def catalog_releases() -> list[dict]:
    out = []
    for key, spec in RELEASES.items():
        item = {
            "type": key,
            "title": spec["title"],
            "freq": spec["freq"],
            "path": spec["path"],
        }
        if spec["freq"] == "latest":
            item["period"] = None
        elif spec["freq"] == "monthly":
            item["period"] = "YYYY-MM"
        elif spec["freq"] == "quarterly":
            item["period"] = "YYYY-Qn"
        else:
            item["period"] = "YYYY"
        out.append(item)
    return out


def cmd_catalog(args) -> None:
    what = args.what
    payload: dict = {"ok": True}
    if what in ("tables", "all"):
        payload["factbook"] = catalog_tables(args.year)
    if what in ("releases", "all"):
        payload["releases"] = catalog_releases()
        payload["member_only"] = [
            "/statistical-report/*.xls 与 Trends/ETF 历史 zip（需 ICI 会员登录）",
            "Statistical Report Builder（约 $950/年）",
        ]
    emit(payload)


def cmd_tables(args) -> None:
    if args.ids:
        ids = parse_ids(args.ids)
    elif args.section:
        if args.section not in SECTIONS:
            die("--section 必须是 1–9")
        ids = list(SECTIONS[args.section])
    else:
        die("tables 需要 --ids 或 --section")
    out_dir = Path(args.out) if args.out else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for tid in ids:
        url = table_url(args.year, tid)
        data, _ = fetch(url)
        parsed = parse_xlsx(data)
        rec = {
            "id": tid,
            "catalog_title": TABLES[tid],
            "url": url,
            **parsed,
        }
        if out_dir:
            xlsx_path = out_dir / f"{yy(args.year)}-fb-table-{tid:02d}.xlsx"
            xlsx_path.write_bytes(data)
            rec["path"] = str(xlsx_path)
            if args.format == "csv":
                csv_path = out_dir / f"{yy(args.year)}-fb-table-{tid:02d}.csv"
                write_csv(csv_path, rec["columns"], rec["rows"])
                rec["csv"] = str(csv_path)
        results.append(rec)
    if args.format == "csv" and not out_dir:
        buf = StringIO()
        if len(results) != 1:
            die("stdout csv 只支持一张表；多表请加 --out")
        rec = results[0]
        w = csv.writer(buf)
        w.writerow(rec["columns"])
        w.writerows(rec["rows"])
        sys.stdout.write(buf.getvalue())
        return
    emit({"ok": True, "edition": args.year, "tables": results})


def cmd_factbook(args) -> None:
    url = factbook_url(args.year, args.what)
    data, _ = fetch(url)
    out_dir = Path(args.out) if args.out else Path("downloads")
    out_dir.mkdir(parents=True, exist_ok=True)
    name = url.rsplit("/", 1)[-1]
    path = out_dir / name
    path.write_bytes(data)
    emit({"ok": True, "edition": args.year, "what": args.what, "url": url, "path": str(path), "bytes": len(data)})


def cmd_release(args) -> None:
    spec = RELEASES[args.type]
    url = release_url(args.type, args.period)
    parsed = fetch_release(url)
    title = parsed["title"] or spec["title"]
    if spec["freq"] != "latest":
        check_release_period(spec["freq"], args.period, title, parsed["url"])
    if not parsed.get("tables"):
        payload = _handoff_html(
            parsed.get("html") or "",
            parsed["url"],
            "ICI 页面未解析出表格，请阅读全文抽取。",
        )
        payload.update(
            {
                "type": args.type,
                "period": args.period,
                "title": title,
                "tables": parsed.get("tables") or [],
                "paragraphs": parsed.get("paragraphs") or [],
            }
        )
        emit(payload)
        return
    emit(
        {
            "ok": True,
            "type": args.type,
            "period": args.period,
            "title": title,
            "url": parsed["url"],
            "tables": parsed["tables"],
            "paragraphs": parsed["paragraphs"],
        }
    )


def cmd_get(args) -> None:
    url = args.url
    raw, final_url = fetch(url)
    out_dir = Path(args.out) if args.out else None
    if raw[:4] == b"%PDF" or url.lower().endswith((".pdf", ".xlsx", ".xls")):
        if not out_dir:
            die("二进制文件需要 --out")
        out_dir.mkdir(parents=True, exist_ok=True)
        name = url.rstrip("/").rsplit("/", 1)[-1].split("?")[0] or "download.bin"
        path = out_dir / name
        path.write_bytes(raw)
        emit({"ok": True, "url": final_url, "path": str(path), "bytes": len(raw)})
        return
    html = decode_html(raw)
    parsed = parse_release_html(html)
    if not parsed["tables"]:
        payload = _handoff_html(html, final_url, "ICI 页面未解析出表格，请阅读全文抽取。")
        payload.update({"title": parsed["title"], "tables": parsed["tables"], "paragraphs": parsed["paragraphs"]})
        emit(payload)
        return
    emit({"ok": True, "url": final_url, "title": parsed["title"], "tables": parsed["tables"], "paragraphs": parsed["paragraphs"]})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="ICI public statistical releases and Fact Book files")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("catalog", help="列出 Fact Book 表与全部免费统计系列")
    c.add_argument("--year", type=int, default=date.today().year)
    c.add_argument("--what", choices=("all", "tables", "releases"), default="all")
    c.set_defaults(func=cmd_catalog)

    t = sub.add_parser("tables", help="下载并解析 Fact Book Excel")
    t.add_argument("--ids", help="表号，逗号分隔，如 1,3,17")
    t.add_argument("--section", type=int, help="栏目 1–9")
    t.add_argument("--year", type=int, default=date.today().year)
    t.add_argument("--format", choices=("json", "csv"), default="json")
    t.add_argument("--out", help="保存 xlsx（及 csv）的目录")
    t.set_defaults(func=cmd_tables)

    f = sub.add_parser("factbook", help="下载 Fact Book PDF")
    f.add_argument("--year", type=int, default=date.today().year)
    f.add_argument("--what", default="full", help="full / quick / ch1–ch8 / app-a / app-b")
    f.add_argument("--out", default="downloads")
    f.set_defaults(func=cmd_factbook)

    r = sub.add_parser("release", help="读取公开统计 HTML")
    r.add_argument("--type", required=True, choices=tuple(RELEASES))
    r.add_argument("--period", help="monthly: YYYY-MM；quarterly: YYYY-Qn；annual: YYYY；latest 不需要")
    r.set_defaults(func=cmd_release)

    g = sub.add_parser("get", help="按 URL 读取公开 HTML 或下载 PDF")
    g.add_argument("--url", required=True)
    g.add_argument("--out", help="保存 PDF/xlsx 的目录")
    g.set_defaults(func=cmd_get)
    return p


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
