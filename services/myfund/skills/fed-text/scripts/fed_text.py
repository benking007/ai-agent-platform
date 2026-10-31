#!/usr/bin/env python3
"""Fetch, search, and save Fed / ECB public texts."""

from __future__ import annotations

import argparse
import html
import json
import re
import ssl
import sys
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener, urlopen

HOST = "https://www.federalreserve.gov"
ECB_HOST = "https://www.ecb.europa.eu"
UA = "fed-text-skill/1.0 (personal research)"
DOC_TYPES = (
    "statement",
    "minutes",
    "implementation",
    "projections",
    "press_conference",
    "beige_book",
    "speech",
    "testimony",
)
FOMC_TYPES = ("statement", "minutes", "implementation", "projections", "press_conference")
ECB_TYPES = ("decision", "statement", "accounts")
FED_HOSTS = ("www.federalreserve.gov", "federalreserve.gov")
ECB_HOSTS = ("www.ecb.europa.eu", "ecb.europa.eu")


def die(msg: str, code: int = 1) -> None:
    print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False), file=sys.stderr)
    raise SystemExit(code)


def fetch(url: str, hosts: tuple[str, ...] = FED_HOSTS, certifi_ssl: bool = False) -> bytes:
    parsed = urlparse(url)
    if parsed.netloc not in hosts:
        die(f"只允许 {', '.join(hosts)}：{url}")
    req = Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        if certifi_ssl:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
            opener = build_opener(HTTPSHandler(context=ctx), ProxyHandler({}))
            with opener.open(req, timeout=30) as resp:
                return resp.read()
        with urlopen(req, timeout=30) as resp:
            return resp.read()
    except HTTPError as e:
        die(f"HTTP {e.code}：{url}")
    except URLError as e:
        die(f"无法访问官网：{e.reason}")
    except ImportError:
        die("访问 ECB 需要 certifi：pip install certifi")


def abs_url(href: str, host: str = HOST) -> str:
    return urljoin(host + "/", href.strip())


def parse_ymd(text: str) -> str | None:
    m = re.search(r"(20\d{2})(\d{2})(\d{2})", text)
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except ValueError:
        return None


def in_range(day: str | None, start: str | None, end: str | None) -> bool:
    if not day:
        return True
    if start and day < start:
        return False
    if end and day > end:
        return False
    return True


def slug(text: str, n: int = 60) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return (s or "doc")[:n]


class LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href:
            self.links.append((self._href, "".join(self._text).strip()))
            self._href = None


def parse_links(page: str) -> list[tuple[str, str]]:
    p = LinkParser()
    p.feed(page)
    return p.links


class ArticleParser(HTMLParser):
    SKIP = {"script", "style", "nav", "footer", "noscript"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.title = ""
        self.published = ""
        self._in_article = False
        self._depth = 0
        self._skip = 0
        self._tag = ""
        self._cls = ""
        self._href = ""
        self._head = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {k: (v or "") for k, v in attrs}
        cls = ad.get("class", "")
        if not self._in_article:
            if tag == "div" and ad.get("id") == "article":
                self._in_article = True
                self._depth = 1
            return
        if tag == "div":
            self._depth += 1
        if self._skip:
            self._skip += 1
            return
        if tag in self.SKIP or "share" in cls or "shareDL" in cls:
            self._skip = 1
            return
        self._flush()
        self._tag = tag
        self._cls = cls
        self._href = ad.get("href", "")
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._head = int(tag[1])
        if tag == "br":
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._in_article or self._skip:
            return
        self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self._in_article:
            return
        if self._skip:
            self._skip -= 1
            if tag == "div":
                self._depth = max(0, self._depth - 1)
                if self._depth <= 0:
                    self._in_article = False
            return
        text = html.unescape("".join(self._buf)).strip()
        self._buf = []
        if tag == "p" and "article__time" in self._cls and text:
            try:
                self.published = datetime.strptime(text, "%B %d, %Y").date().isoformat()
            except ValueError:
                self.published = text
        elif text:
            if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                if not self.title:
                    self.title = text
                self.parts.append(f"\n{'#' * int(tag[1])} {text}\n")
                self._head = 0
            elif self._head and tag in {"em", "i", "strong", "b", "a"}:
                if not self.title:
                    self.title = text
                self._buf = [text]
            elif tag == "li":
                self.parts.append(f"- {text}\n")
            elif tag == "a" and self._href:
                if text.strip().lower() != "watch live":
                    self.parts.append(f"[{text}]({abs_url(self._href)})")
            elif tag == "p":
                self.parts.append(f"\n{text}\n")
            elif tag in {"strong", "b"}:
                self.parts.append(f"**{text}**")
            elif tag in {"em", "i"}:
                self.parts.append(f"*{text}*")
            elif text.strip().lower() != "watch live":
                self.parts.append(text + " ")
        if tag == "div":
            self._depth -= 1
            if self._depth <= 0:
                self._in_article = False
        self._tag = ""
        self._cls = ""
        self._href = ""

    def _flush(self) -> None:
        if self._buf and self._tag not in {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "a"}:
            text = html.unescape("".join(self._buf))
            if text.strip():
                self.parts.append(text)
            self._buf = []

    def markdown(self) -> str:
        return re.sub(r"\n{3,}", "\n\n", "".join(self.parts)).strip()


def html_to_markdown(page: str) -> tuple[str, str, str]:
    p = ArticleParser()
    p.feed(page)
    return p.title, p.published, p.markdown()


def html_to_markdown_any(page: str) -> tuple[str, str, str]:
    title, published, md = html_to_markdown(page)
    if md.strip():
        return title, published, md
    m = re.search(r"<main\b[^>]*>(.*)</main>", page, re.I | re.S)
    chunk = m.group(1) if m else page
    chunk = re.sub(r"<script\b[^>]*>.*?</script>", " ", chunk, flags=re.I | re.S)
    chunk = re.sub(r"<style\b[^>]*>.*?</style>", " ", chunk, flags=re.I | re.S)
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", chunk, re.I | re.S)
    if h1:
        title = re.sub(r"<[^>]+>", "", html.unescape(h1.group(1))).strip() or title
    paras = re.findall(r"<p\b[^>]*>(.*?)</p>", chunk, re.I | re.S)
    texts = [re.sub(r"<[^>]+>", "", html.unescape(p)).strip() for p in paras]
    md = "\n\n".join(t for t in texts if t)
    return title, published, md


def fetch_item(url: str) -> bytes:
    host = urlparse(url).netloc
    if host in ECB_HOSTS:
        return fetch(url, ECB_HOSTS, certifi_ssl=True)
    return fetch(url, FED_HOSTS, certifi_ssl=False)


def new_item(**kwargs) -> dict:
    item = {
        "type": "",
        "date": None,
        "title": "",
        "speaker": "",
        "html_url": "",
        "pdf_url": "",
    }
    item.update(kwargs)
    return item


def merge_item(bucket: dict[tuple[str, str], dict], item: dict) -> None:
    key = (item["type"], item["date"] or item["html_url"] or item["pdf_url"])
    cur = bucket.get(key)
    if not cur:
        bucket[key] = item
        return
    for field in ("html_url", "pdf_url", "title", "speaker"):
        if item.get(field) and not cur.get(field):
            cur[field] = item[field]
    if item.get("date") and not cur.get("date"):
        cur["date"] = item["date"]


def classify_fomc_link(href: str, text: str) -> dict | None:
    url = abs_url(href)
    path = urlparse(url).path
    day = parse_ymd(path)
    if re.search(r"/pressreleases/monetary\d{8}a\.htm$", path):
        return new_item(type="statement", date=day, title="FOMC Statement", html_url=url)
    if re.search(r"/files/monetary\d{8}a1\.pdf$", path):
        return new_item(type="statement", date=day, title="FOMC Statement", pdf_url=url)
    if re.search(r"/pressreleases/monetary\d{8}a1\.htm$", path):
        return new_item(type="implementation", date=day, title="Implementation Note", html_url=url)
    if re.search(r"/fomcminutes\d{8}\.htm$", path):
        return new_item(type="minutes", date=day, title="FOMC Minutes", html_url=url)
    if re.search(r"/files/fomcminutes\d{8}\.pdf$", path):
        return new_item(type="minutes", date=day, title="FOMC Minutes", pdf_url=url)
    if re.search(r"/fomcprojtabl\d{8}\.htm$", path):
        return new_item(type="projections", date=day, title="SEP Projection Materials", html_url=url)
    if re.search(r"/files/fomcprojtabl\d{8}\.pdf$", path):
        return new_item(type="projections", date=day, title="SEP Projection Materials", pdf_url=url)
    if re.search(r"/fomcpres+conf\d{8}\.htm$", path):
        ymd = path[-12:-4] if path.endswith(".htm") else (day or "").replace("-", "")
        pdf = f"{HOST}/mediacenter/files/FOMCpresconf{ymd}.pdf" if len(ymd) == 8 else ""
        return new_item(
            type="press_conference",
            date=day,
            title="FOMC Press Conference Transcript",
            html_url=url,
            pdf_url=pdf,
        )
    return None


def load_fomc(years: list[int]) -> list[dict]:
    pages: list[str] = []
    recent = [y for y in years if y >= 2021]
    old = [y for y in years if y < 2021]
    if recent:
        pages.append(fetch(f"{HOST}/monetarypolicy/fomccalendars.htm").decode("utf-8", "replace"))
    for year in old:
        pages.append(
            fetch(f"{HOST}/monetarypolicy/fomchistorical{year}.htm").decode("utf-8", "replace")
        )
    bucket: dict[tuple[str, str], dict] = {}
    want = set(str(y) for y in years)
    for page in pages:
        for href, text in parse_links(page):
            item = classify_fomc_link(href, text)
            if not item or not item["date"] or item["date"][:4] not in want:
                continue
            merge_item(bucket, item)
    return sorted(bucket.values(), key=lambda x: (x["date"] or "", x["type"]), reverse=True)


def load_beige(years: list[int]) -> list[dict]:
    items: list[dict] = []
    pair_re = re.compile(
        r"([A-Za-z]+ \d{1,2}):\s*<a href=\"([^\"]*beigebook[^\"]+)\"[^>]*>HTML</a>"
        r"\s*\|\s*<a href=\"([^\"]*BeigeBook[^\"]+)\"",
        re.I,
    )
    for year in years:
        url = (
            f"{HOST}/monetarypolicy/publications/beige-book-default.htm"
            if year >= date.today().year
            else f"{HOST}/monetarypolicy/beigebook{year}.htm"
        )
        page = fetch(url).decode("utf-8", "replace")
        found = False
        for m in pair_re.finditer(page):
            html_url = abs_url(m.group(2))
            pdf_url = abs_url(m.group(3))
            day = parse_ymd(pdf_url) or parse_ymd(html_url)
            if day and not day.startswith(str(year)):
                continue
            items.append(
                new_item(
                    type="beige_book",
                    date=day,
                    title=f"Beige Book - {m.group(1)} {year}",
                    html_url=html_url,
                    pdf_url=pdf_url,
                )
            )
            found = True
        if found:
            continue
        die(f"Beige Book {year} 页没有解析到 HTML/PDF 配对：{url}")
    items.sort(key=lambda x: x["date"] or "", reverse=True)
    return items


def load_people(kind: str, years: list[int]) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    for year in years:
        if year >= 2017:
            path = f"/newsevents/{year}-{'speeches' if kind == 'speech' else 'testimony'}.htm"
        elif kind == "speech":
            path = f"/newsevents/{year}speech.htm" if year <= 2010 else f"/newsevents/{year}-speeches.htm"
        else:
            path = f"/newsevents/{year}testimony.htm"
        page = fetch(HOST + path).decode("utf-8", "replace")
        pat = re.compile(
            rf"/newsevents/{kind}/([A-Za-z]+)(\d{{8}})[a-z]\.htm$",
            re.I,
        )
        for href, text in parse_links(page):
            m = pat.search(href.replace("\\", "/"))
            if not m:
                continue
            url = abs_url(href)
            if url in seen:
                continue
            seen.add(url)
            day = parse_ymd(m.group(2))
            speaker = m.group(1).lower()
            title = re.sub(r"\s+", " ", text).strip() or f"{kind} {day}"
            items.append(
                new_item(
                    type=kind,
                    date=day,
                    title=title,
                    speaker=speaker,
                    html_url=url,
                )
            )
    items.sort(key=lambda x: x["date"] or "", reverse=True)
    return items


def _ecb_day(code: str) -> str | None:
    if len(code) != 6:
        return None
    try:
        return date(2000 + int(code[:2]), int(code[2:4]), int(code[4:6])).isoformat()
    except ValueError:
        return None


def load_ecb(types: list[str], years: list[int]) -> list[dict]:
    bucket: dict[tuple[str, str], dict] = {}
    for year in years:
        url = f"{ECB_HOST}/press/govcdec/mopo/{year}/html/index_include.en.html"
        page = fetch(url, ECB_HOSTS, certifi_ssl=True).decode("utf-8", "replace")
        for href, text in parse_links(page):
            full = urljoin(url, href.strip()).split("?")[0]
            path = urlparse(full).path
            m = re.search(r"/press/pr/date/\d+/html/ecb\.mp(\d{6})~[0-9a-f]+\.en\.html$", path, re.I)
            if m and "decision" in types:
                merge_item(
                    bucket,
                    new_item(
                        type="decision",
                        date=_ecb_day(m.group(1)),
                        title="Monetary policy decisions",
                        html_url=full,
                    ),
                )
                continue
            m = re.search(
                r"/press/press_conference/monetary-policy-statement/shared/pdf/ecb\.ds(\d{6})~[0-9a-f]+\.en\.pdf$",
                path,
                re.I,
            )
            if m and "statement" in types:
                merge_item(
                    bucket,
                    new_item(
                        type="statement",
                        date=_ecb_day(m.group(1)),
                        title="Combined monetary policy decisions and statement",
                        pdf_url=full,
                    ),
                )
                continue
            m = re.search(r"/press/accounts/\d+/html/ecb\.mg(\d{6})~[0-9a-f]+\.en\.html$", path, re.I)
            if m and "accounts" in types:
                merge_item(
                    bucket,
                    new_item(
                        type="accounts",
                        date=_ecb_day(m.group(1)),
                        title=text.strip() or "Monetary policy account",
                        html_url=full,
                    ),
                )
    return sorted(bucket.values(), key=lambda x: (x["date"] or "", x["type"]), reverse=True)


def catalog(types: list[str], years: list[int], bank: str = "fed") -> list[dict]:
    if bank == "ecb":
        return load_ecb(types, years)
    out: list[dict] = []
    need_fomc = [t for t in types if t in FOMC_TYPES]
    if need_fomc:
        out.extend(x for x in load_fomc(years) if x["type"] in need_fomc)
    if "beige_book" in types:
        out.extend(load_beige(years))
    if "speech" in types:
        out.extend(load_people("speech", years))
    if "testimony" in types:
        out.extend(load_people("testimony", years))
    out.sort(key=lambda x: (x["date"] or "", x["type"]), reverse=True)
    return out


def resolve_years(year: int | None, start: str | None, end: str | None) -> list[int]:
    if year:
        return [year]
    if start or end:
        a = int((start or end)[:4])
        b = int((end or start)[:4])
        return list(range(a, b + 1))
    return [date.today().year]


def resolve_types(raw: str, bank: str = "fed") -> list[str]:
    allowed = ECB_TYPES if bank == "ecb" else DOC_TYPES
    if raw == "all":
        return list(allowed)
    if raw not in allowed:
        die("type 必须是 " + ", ".join(allowed) + " 或 all")
    return [raw]


def filter_items(
    items: list[dict],
    start: str | None,
    end: str | None,
    speaker: str | None,
    query: str | None,
) -> list[dict]:
    q = (query or "").lower().strip()
    who = (speaker or "").lower().strip()
    out = []
    for it in items:
        if not in_range(it.get("date"), start, end):
            continue
        if who and it.get("speaker", "").lower() != who:
            continue
        if q:
            blob = f"{it.get('title', '')} {it.get('speaker', '')} {it.get('type', '')}".lower()
            if q not in blob:
                continue
        out.append(it)
    return out


def snippet(text: str, query: str, width: int = 90) -> str:
    low = text.lower()
    q = query.lower()
    i = low.find(q)
    if i < 0:
        return text[: width * 2].strip()
    a = max(0, i - width)
    b = min(len(text), i + len(query) + width)
    return ("..." if a else "") + text[a:b].strip() + ("..." if b < len(text) else "")


def search_body(items: list[dict], query: str, limit: int) -> list[dict]:
    hits = []
    for it in items:
        if not it.get("html_url"):
            continue
        page = fetch_item(it["html_url"]).decode("utf-8", "replace")
        title, published, md = html_to_markdown_any(page)
        if query.lower() not in md.lower() and query.lower() not in (title or it["title"]).lower():
            continue
        row = dict(it)
        if title:
            row["title"] = title
        if published and not row.get("date"):
            row["date"] = published
        row["snippet"] = snippet(md, query)
        hits.append(row)
        if len(hits) >= limit:
            break
    return hits


def pdf_on_page(page: str, html_url: str) -> str:
    parsed = urlparse(html_url)
    host = f"{parsed.scheme}://{parsed.netloc}"
    for href, text in parse_links(page):
        if href.lower().endswith(".pdf") and (
            "pdf" in text.lower() or "transcript" in text.lower() or href.lower().endswith(".pdf")
        ):
            return abs_url(href, host)
    return ""


def save_one(item: dict, out_dir: Path, fmt: str) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    result = {
        "type": item["type"],
        "date": item.get("date"),
        "title": item.get("title"),
        "html_url": item.get("html_url") or "",
        "pdf_url": item.get("pdf_url") or "",
        "markdown": None,
        "pdf": None,
        "chars": 0,
    }
    body = ""
    need_page = bool(item.get("html_url")) and (
        fmt in ("md", "both") or (fmt == "pdf" and not item.get("pdf_url"))
    )
    if need_page:
        page = fetch_item(item["html_url"]).decode("utf-8", "replace")
        title, published, body = html_to_markdown_any(page)
        if title:
            result["title"] = title
            item["title"] = title
        if published:
            result["date"] = published
        found = pdf_on_page(page, item["html_url"])
        if found and not item.get("pdf_url"):
            item["pdf_url"] = found
            result["pdf_url"] = found
        if fmt in ("md", "both") and not body:
            die(f"页面没有正文：{item['html_url']}")
    day = (result.get("date") or item.get("date") or "undated").replace("-", "")
    name = f"{day}_{item['type']}_{slug(item.get('title') or item['type'])}"
    if fmt in ("md", "both") and item.get("html_url"):
        md_path = out_dir / f"{name}.md"
        md = (
            f"# {result['title']}\n\n"
            f"- 类型：{item['type']}\n"
            f"- 日期：{result['date'] or ''}\n"
            f"- 来源：{item['html_url']}\n"
        )
        if item.get("pdf_url"):
            md += f"- PDF：{item['pdf_url']}\n"
        md += f"\n{body}\n"
        md_path.write_text(md, encoding="utf-8")
        result["markdown"] = str(md_path)
        result["chars"] = len(body)
    elif fmt in ("md", "both") and not item.get("html_url") and item.get("pdf_url"):
        die(f"{item['type']} {item.get('date')} 只有 PDF，没有 HTML 可转 Markdown：{item['pdf_url']}")
    if fmt in ("pdf", "both"):
        pdf_url = item.get("pdf_url")
        if not pdf_url:
            if fmt == "pdf":
                die(f"{item['type']} {item.get('date')} 没有 PDF：{item.get('html_url')}")
        else:
            data = fetch_item(pdf_url)
            if not data.startswith(b"%PDF"):
                die(f"不是 PDF：{pdf_url}")
            pdf_path = out_dir / f"{name}.pdf"
            pdf_path.write_bytes(data)
            result["pdf"] = str(pdf_path)
    return result


def emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def cmd_list(args: argparse.Namespace) -> None:
    types = resolve_types(args.type, args.bank)
    years = resolve_years(args.year, args.date_from, args.date_to)
    items = filter_items(catalog(types, years, args.bank), args.date_from, args.date_to, args.speaker, args.query)
    items = items[: args.limit]
    emit({"ok": True, "count": len(items), "bank": args.bank, "items": items})


def cmd_search(args: argparse.Namespace) -> None:
    if not args.query:
        die("search 需要 --query")
    types = resolve_types(args.type, args.bank)
    years = resolve_years(args.year, args.date_from, args.date_to)
    items = filter_items(catalog(types, years, args.bank), args.date_from, args.date_to, args.speaker, None)
    if args.in_body:
        hits = search_body(items, args.query, args.limit)
    else:
        hits = filter_items(items, None, None, None, args.query)[: args.limit]
        for row in hits:
            row["snippet"] = row.get("title", "")
    emit({"ok": True, "count": len(hits), "query": args.query, "in": "body" if args.in_body else "title", "items": hits})


def item_from_url(url: str) -> dict:
    host = urlparse(url).netloc
    if host in ECB_HOSTS:
        url = abs_url(url, ECB_HOST)
        path = urlparse(url).path
        m = re.search(r"ecb\.mp(\d{6})~[0-9a-f]+\.en\.html$", path, re.I)
        if m:
            return new_item(
                type="decision",
                date=_ecb_day(m.group(1)),
                title="Monetary policy decisions",
                html_url=url,
            )
        m = re.search(r"ecb\.ds(\d{6})~[0-9a-f]+\.en\.pdf$", path, re.I)
        if m:
            return new_item(
                type="statement",
                date=_ecb_day(m.group(1)),
                title="Combined monetary policy decisions and statement",
                pdf_url=url,
            )
        m = re.search(r"ecb\.mg(\d{6})~[0-9a-f]+\.en\.html$", path, re.I)
        if m:
            return new_item(
                type="accounts",
                date=_ecb_day(m.group(1)),
                title="Monetary policy account",
                html_url=url,
            )
        die(f"无法识别 ECB 文档类型：{url}")
    url = abs_url(url)
    classified = classify_fomc_link(url, "")
    if classified:
        return classified
    path = urlparse(url).path
    m = re.search(r"/newsevents/(speech|testimony)/([A-Za-z]+)(\d{8})[a-z]\.(htm|pdf)$", path, re.I)
    if m:
        day = parse_ymd(m.group(3))
        item = new_item(type=m.group(1).lower(), date=day, speaker=m.group(2).lower())
        if m.group(4).lower() == "pdf":
            item["pdf_url"] = url
        else:
            item["html_url"] = url
        return item
    if "beigebook" in path.lower() or "beige-book" in path.lower() or "BeigeBook" in path:
        item = new_item(type="beige_book", date=parse_ymd(path), title="Beige Book")
        if path.lower().endswith(".pdf"):
            item["pdf_url"] = url
        else:
            item["html_url"] = url
        return item
    die(f"无法识别文档类型：{url}")


def cmd_get(args: argparse.Namespace) -> None:
    out_dir = Path(args.out)
    saved = []
    if args.url:
        items = [item_from_url(args.url)]
    else:
        types = resolve_types(args.type, args.bank)
        years = resolve_years(args.year, args.date_from, args.date_to)
        items = filter_items(
            catalog(types, years, args.bank), args.date_from, args.date_to, args.speaker, args.query
        )[: args.limit]
        if not items:
            die("没有匹配的文档")
    for it in items:
        saved.append(save_one(it, out_dir, args.format))
    index = out_dir / "index.json"
    index.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
    emit({"ok": True, "count": len(saved), "out": str(out_dir), "index": str(index), "items": saved})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Fed / ECB public text tool")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_filters(sp: argparse.ArgumentParser, limit: int) -> None:
        sp.add_argument("--bank", choices=("fed", "ecb"), default="fed")
        sp.add_argument("--type", default="all", help="Fed: statement/minutes/...；ECB: decision/statement/accounts；或 all")
        sp.add_argument("--year", type=int)
        sp.add_argument("--from", dest="date_from", help="YYYY-MM-DD")
        sp.add_argument("--to", dest="date_to", help="YYYY-MM-DD")
        sp.add_argument("--speaker", help="演讲/证词发言人姓，如 powell")
        sp.add_argument("--query", help="标题关键词")
        sp.add_argument("--limit", type=int, default=limit)

    s = sub.add_parser("list")
    add_filters(s, 20)
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("search")
    add_filters(s, 10)
    s.add_argument("--in-body", action="store_true", help="检索正文，不只标题")
    s.set_defaults(func=cmd_search)

    s = sub.add_parser("get")
    add_filters(s, 5)
    s.add_argument("--url", help="单篇 federalreserve.gov 或 ecb.europa.eu 链接")
    s.add_argument("--format", choices=("md", "pdf", "both"), default="both")
    s.add_argument("--out", default="downloads")
    s.set_defaults(func=cmd_get)
    return p


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
