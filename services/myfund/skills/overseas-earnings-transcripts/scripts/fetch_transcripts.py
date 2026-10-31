#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
海外财报电话会纪要抓取器 (Overseas Earnings Call Transcripts)
=============================================================
数据源:
  1) stockanalysis.com  -- 主源: 列表+全文, 纯 HTTP
     美股 /stocks/{ticker}/transcripts/ ；港股 /quote/hkg/{code}/transcripts/
  2) fool.com           -- 备源: 必须给文章 URL（无按 ticker 列表页）

仅用 Python 标准库, 无第三方依赖。

用法:
  python scripts/fetch_transcripts.py --ticker AAPL --list
  python scripts/fetch_transcripts.py --ticker AAPL
  python scripts/fetch_transcripts.py --ticker 0700.HK --latest
  python scripts/fetch_transcripts.py --ticker AAPL --quarter q3-2026
  python scripts/fetch_transcripts.py --url "https://www.fool.com/earnings/call-transcripts/..."
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def fetch(url, referer=None, timeout=30, retries=2):
    headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/json,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    last = None
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (403, 429):
                time.sleep(3)
                continue
            raise
        except Exception as e:
            last = e
            time.sleep(2)
    raise RuntimeError(f"fetch failed {url}: {last}")


def sa_route(ticker):
    """返回 (归档用 ticker, 站点 path 前缀)。港股: 0700.HK / 0700 / 700.HK。"""
    up = ticker.strip().upper()
    if up.endswith(".HK") or re.fullmatch(r"\d{1,5}", up):
        num = up[:-3] if up.endswith(".HK") else up
        code = num.zfill(4) if len(num) <= 4 else num
        return f"{code}.HK", f"/quote/hkg/{code}"
    return up, f"/stocks/{up.lower()}"


def strip_html(html):
    t = re.sub(r"<br\s*/?>", "\n", str(html), flags=re.I)
    t = re.sub(r"</(p|div|h[1-6]|li|tr)>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def sa_list(ticker):
    label, prefix = sa_route(ticker)
    url = f"https://stockanalysis.com{prefix}/transcripts/"
    html = fetch(url, referer=url)
    items = []
    pat = re.compile(
        rf'href="({re.escape(prefix)}/transcripts/([^"/?#]+)/)"[^>]*>\s*(Earnings Call:\s*Q\d \d{{4}})',
        re.I,
    )
    seen = set()
    for m in pat.finditer(html):
        slug = m.group(2)
        if slug in seen:
            continue
        seen.add(slug)
        items.append({
            "slug": slug,
            "label": m.group(3).strip(),
            "url": f"https://stockanalysis.com{m.group(1)}",
            "ticker": label,
            "prefix": prefix,
        })
    if not items:
        raise RuntimeError(f"SA 列表页未解析到任何纪要, ticker={label}, url={url}")
    return items


def _sa_find_root(d):
    for node in d.get("nodes", []):
        data = node.get("data")
        if isinstance(data, list):
            root_meta = None
            turns_root = None
            for v in data:
                if isinstance(v, dict):
                    if "transcriptMeta" in v and root_meta is None:
                        root_meta = v
                    if "transcriptTurns" in v and turns_root is None:
                        turns_root = v
            if turns_root is not None:
                return data, turns_root, root_meta
    return None, None, None


def sa_get(item):
    prefix = item["prefix"]
    slug = item["slug"]
    ticker = item["ticker"]
    url = f"https://stockanalysis.com{prefix}/transcripts/{slug}/"
    raw = fetch(url + "__data.json", referer=url, timeout=40)
    d = json.loads(raw)
    data, root, root_meta = _sa_find_root(d)
    if data is None:
        raise RuntimeError(f"SA __data.json 未找到 transcriptTurns 节点: {url}")

    def deref(v):
        if isinstance(v, int) and 0 <= v < len(data):
            return data[v]
        return v

    turns_idx = deref(root["transcriptTurns"])
    if not isinstance(turns_idx, list):
        turns_idx = [turns_idx]
    turns = []
    for ti in turns_idx:
        turn = deref(ti)
        if not isinstance(turn, dict):
            continue
        speaker = deref(turn.get("speakerName", ""))
        role = deref(turn.get("role", ""))
        if role is None:
            role = ""
        paras = []
        p_idx = turn.get("paragraphs")
        plist = deref(p_idx) if p_idx is not None else []
        if not isinstance(plist, list):
            plist = [plist]
        for pi in plist:
            para = deref(pi)
            tlist = para if isinstance(para, list) else [para]
            for ti2 in tlist:
                td = deref(ti2)
                if isinstance(td, dict) and "text" in td:
                    paras.append(str(deref(td["text"])))
        turns.append({"speaker": str(speaker), "role": str(role), "texts": paras})

    meta = {"source": "stockanalysis.com", "ticker": ticker, "slug": slug, "url": url}
    tm_root = (root_meta or {}).get("transcriptMeta")
    if isinstance(tm_root, int):
        tm_root = deref(tm_root)
    if isinstance(tm_root, dict):
        for k in ("title", "description"):
            v = tm_root.get(k)
            if isinstance(v, int):
                v = deref(v)
            if v:
                meta[k] = v
    slh = root.get("summaryLongHtml")
    if isinstance(slh, int):
        slh = deref(slh)
    if slh:
        meta["summary"] = strip_html(slh)
    ed = root.get("eventDate")
    if isinstance(ed, int):
        ed = deref(ed)
    if ed:
        meta["eventDate"] = str(ed)
    exec_seen = {}
    for t in turns:
        sp = str(t["speaker"]).strip()
        rl = str(t["role"] or "").strip()
        if not sp or sp.lower() == "operator":
            continue
        if sp not in exec_seen:
            exec_seen[sp] = rl
    meta["participants"] = [{"name": n, "role": r} for n, r in list(exec_seen.items())[:20]]
    return {"meta": meta, "turns": turns}


class _FoolParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.in_article = 0
        self.capture = False
        self.skip = 0
        self.lines = []
        self.buf = []
        self.h1 = None

    def handle_starttag(self, tag, attrs):
        cls = dict(attrs).get("class", "")
        if tag == "div" and "article-body" in cls and "transcript-content" in cls:
            self.in_article = self.depth + 1
        self.depth += 1
        if tag in ("script", "style", "noscript"):
            self.skip = self.depth
            return
        if self.in_article and self.depth > self.in_article:
            self.capture = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.depth == self.skip:
            self.skip = 0
        if self.in_article and self.depth == self.in_article and tag == "div":
            self.in_article = 0
            self.capture = False
            self._flush()
        self.depth -= 1
        if not self.skip and self.capture and tag == "h2":
            self._flush_section()
        elif not self.skip and self.capture and tag == "h1" and self.h1 is None:
            self.h1 = " ".join("".join(self.buf).split())
            self.buf = []

    def handle_data(self, data):
        if self.capture and not self.skip:
            self.buf.append(data)

    def _flush_section(self):
        txt = " ".join("".join(self.buf).split())
        self.buf = []
        if txt:
            self.lines.append(("h2", txt))

    def _flush(self):
        if self.buf:
            txt = " ".join("".join(self.buf).split())
            if txt:
                self.lines.append(("p", txt))
            self.buf = []


def fool_get(url):
    html = fetch(url, timeout=40)
    p = _FoolParser()
    p.feed(html)
    if not p.lines and not p.h1:
        raise RuntimeError(f"Fool 页面未解析到纪要正文: {url}")
    md = p.h1 or "Motley Fool Earnings Call Transcript"
    date = ""
    m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', html)
    if m:
        date = m.group(1)
    return {"meta": {"source": "fool.com", "url": url, "title": md, "date": date},
            "lines": p.lines}


def fool_ticker_quarter(url):
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    mq = re.search(r"-([qQ]\d-\d{4})(?:-|$)", slug)
    mt = re.search(r"-([A-Za-z]{1,5})-[qQ]\d-\d{4}", slug)
    if not mt:
        raise RuntimeError(f"无法从 Fool URL 解析 ticker（需要形如 apple-aapl-q3-2026-...）: {url}")
    q = mq.group(1).lower() if mq else "transcript"
    return mt.group(1).upper(), q


def render_sa(item):
    meta, turns = item["meta"], item["turns"]
    out = []
    _title = meta.get("title") or f"{meta['ticker']} {meta['slug']}"
    out.append(f"# {_title}\n")
    out.append(f"- 来源: {meta['source']}  |  {meta['url']}")
    if meta.get("description"):
        out.append(f"- 说明: {meta['description'][:300]}")
    out.append("")
    if meta.get("summary"):
        out.append("## 摘要")
        out.append(meta["summary"])
        out.append("")
    out.append("## 会议全文")
    for t in turns:
        head = t["speaker"]
        if t["role"] and t["role"].lower() != t["speaker"].lower():
            head = f"{t['speaker']} ({t['role']})"
        out.append(f"**{head}**")
        for tx in t["texts"]:
            out.append(tx)
        out.append("")
    return "\n".join(out)


def render_fool(item):
    meta, lines = item["meta"], item["lines"]
    out = [f"# {meta.get('title', 'Motley Fool Earnings Call Transcript')}\n"]
    out.append(f"- 来源: fool.com  |  {meta['url']}")
    if meta.get("date"):
        out.append(f"- 日期: {meta['date']}")
    out.append("")
    for kind, txt in lines:
        if kind == "h2":
            out.append(f"\n## {txt}\n")
        else:
            out.append(txt)
    return "\n".join(out)


def save(ticker, quarter, md_text, meta, out_dir):
    d = Path(out_dir) / ticker.upper() / quarter
    d.mkdir(parents=True, exist_ok=True)
    md_path = d / f"{ticker.upper()}_{quarter}.md"
    md_path.write_text(md_text, encoding="utf-8")
    meta_path = d / f"{ticker.upper()}_{quarter}.meta.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return md_path, meta_path


def quarter_of(slug):
    m = re.search(r"-([qQ]\d-\d{4})$", slug)
    return m.group(1).lower() if m else slug


def main():
    ap = argparse.ArgumentParser(description="海外财报电话会纪要抓取(stockanalysis/fool)")
    ap.add_argument("--ticker", help="美股如 AAPL；港股如 0700.HK")
    ap.add_argument("--list", action="store_true", help="列出该股可用纪要")
    ap.add_argument("--latest", action="store_true", help="抓取最新一期（默认）")
    ap.add_argument("--quarter", help="指定季度, 如 q3-2026")
    ap.add_argument("--all", action="store_true", help="抓取全部")
    ap.add_argument("--url", help="fool.com 纪要文章 URL")
    ap.add_argument("--source", default="stockanalysis", choices=["stockanalysis", "fool"])
    ap.add_argument("--out", default="transcripts", help="输出目录")
    args = ap.parse_args()

    if args.url:
        item = fool_get(args.url)
        md = render_fool(item)
        t, q = fool_ticker_quarter(args.url)
        item["meta"]["ticker"] = t
        p, mp = save(t, q, md, item["meta"], args.out)
        print(f"[OK] fool.com {t} {q} -> {p}")
        print(f"     正文 {len(md)} 字符; 元数据 {mp}")
        return

    if not args.ticker:
        ap.error("需要 --ticker 或 --url")

    if args.source == "fool":
        print("[!] fool.com 无按 ticker 的列表页；请用 --url 直链，"
              "或先 WebSearch `site:fool.com {ticker} earnings call transcript`")
        sys.exit(1)

    items = sa_list(args.ticker)
    label = items[0]["ticker"]
    if args.list:
        print(f"{label} 可用纪要(共 {len(items)} 期, 最新在前):")
        for it in items:
            print(f"  {it['slug']:<22} {it['label']}")
        return
    if args.quarter:
        q = args.quarter.lower()
        hit = [it for it in items if it["slug"].endswith("-" + q)]
        if not hit:
            print(f"[!] 未找到 {q}, 可用: {[i['slug'] for i in items[:10]]}")
            sys.exit(1)
        targets = [hit[0]]
    elif args.all:
        targets = items
    else:
        targets = items[:1]
    for it in targets:
        item = sa_get(it)
        md = render_sa(item)
        q = quarter_of(it["slug"])
        p, mp = save(it["ticker"], q, md, item["meta"], args.out)
        print(f"[OK] {it['ticker']} {q} -> {p}  (正文 {len(md)} 字符, {len(item['turns'])} 段发言)")


if __name__ == "__main__":
    main()
