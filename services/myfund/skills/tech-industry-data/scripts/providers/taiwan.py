#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""台湾经济部外销订单；TSIA/工研院产科 IC 产值简讯。"""

from __future__ import annotations

import io
import os
import re
import ssl
import sys
import urllib.request

from . import common

NAME = "taiwan"

# 经济部原站 CSV 被 Cloudflare 硬拦截。开放平台按货品拆成独立数据集，品检 CSV 在打开数据集页后的同一会话里下载。
DATASETS = {
    "electronics": "16362",
    "ict": "16361",
    "all": "6845",
}

ITEMS = {
    "electronics": ("電子產品", "电子产品"),
    "ict": ("資訊通訊產品", "資訊通信產品", "资讯通信产品"),
    "ic": ("積體電路", "积体电路"),
    "all": (),
}


def _roc_to_period(v):
    s = str(v).strip()
    m = re.match(r"^(\d{2,3})[./年-]?(\d{1,2})", s)
    if not m:
        m = re.match(r"^(\d{2,3})(\d{2})$", s)
        if not m:
            return None
        y, mo = int(m.group(1)), int(m.group(2))
    else:
        y, mo = int(m.group(1)), int(m.group(2))
    if y < 1911:
        y += 1911
    return f"{y}-{mo:02d}"


def _dataset_page(nid):
    return f"https://data.gov.tw/dataset/{nid}"


def _download_csv(nid):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise RuntimeError("缺少 playwright。pip install playwright（本机需已装 Google Chrome）") from e
    page_url = _dataset_page(nid)
    detail = f"https://data.gov.tw/api/front/dataset/detail?nid={nid}"
    print("[提示] 本机 Chrome 打开外销订单数据集页后下载 CSV……", file=sys.stderr)
    with sync_playwright() as p:
        browser, page = common._chrome_browser(p)
        try:
            common._chrome_wait(page, page_url)
            resp = page.context.request.get(detail, timeout=90000, headers={"Referer": page_url})
            if resp.status != 200:
                raise RuntimeError(f"数据集接口失败 HTTP {resp.status}")
            resources = (resp.json().get("payload") or {}).get("resources") or []
            url = next(
                ((res.get("quality_download") or {}).get("csv") for res in resources if (res.get("quality_download") or {}).get("csv")),
                None,
            )
            if not url:
                raise RuntimeError("数据集页没有外销订单 CSV")
            got = page.context.request.get(url, timeout=90000, headers={"Referer": page_url})
            raw = got.body()
            if got.status != 200 or raw[:1] in (b"<", b"{"):
                raise RuntimeError(f"外销订单 CSV 下载失败 HTTP {got.status}：{url}")
            return raw
        finally:
            browser.close()


def _load_csv(file_path=None, nid=None):
    if file_path:
        raw = open(file_path, "rb").read()
        src = file_path
    else:
        raw = _download_csv(nid)
        dest = os.path.join(common.SKILL_DIR, "downloads", f"taiwan-export-orders-{nid}.csv")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(raw)
        src = dest
    text = raw.decode("utf-8-sig", errors="replace")
    import pandas as pd

    df = pd.read_csv(io.StringIO(text), dtype=str)
    return df, src


def orders(item="electronics", limit=24, file_path=None):
    key = item.strip().lower()
    needles = ITEMS.get(key)
    if needles is None:
        raise SystemExit("[错误] taiwan orders --item 为 electronics|ict|ic|all")
    if not file_path and key == "ic":
        raise RuntimeError("政府资料开放平台没有积体电路外销订单数据集。电子产品只有货品别「电子产品」合计。")
    nid = None if file_path else DATASETS[key]
    df, src = _load_csv(file_path, nid)
    item_col = next((c for c in df.columns if "貨品" in c or "货品" in c), None)
    if item_col is None:
        item_col = next((c for c in df.columns if "統計項目" in c or "项目" in c or c.lower() == "item"), df.columns[0])
    period_col = next((c for c in df.columns if "資料期" in c or "期" in c), df.columns[1] if len(df.columns) > 1 else df.columns[0])
    usd_col = next((c for c in df.columns if "美元" in c and "統計值" in c), None)
    if usd_col is None:
        usd_col = next((c for c in df.columns if "統計值" in c and "新台" not in c and "新臺" not in c), df.columns[-1])
    unit_col = next((c for c in df.columns if "計量單位" in c and "新台" not in c and "新臺" not in c), None)
    rows = []
    for _, rec in df.iterrows():
        name = str(rec[item_col])
        if needles and not any(n in name for n in needles):
            continue
        period = _roc_to_period(rec[period_col])
        val = common.to_float(rec[usd_col])
        if not period or val is None:
            continue
        rows.append(
            {
                "period": period,
                "item": name,
                "usd_mn": val,
                "unit": str(rec[unit_col]) if unit_col else "百萬美元",
            }
        )
    rows.sort(key=lambda r: (r["period"], r["item"]), reverse=True)
    rows = rows[: int(limit)]
    if not rows:
        names = sorted({str(v) for v in df[item_col].unique()})[:20]
        raise RuntimeError(f"外销订单无匹配 {item}。表内项目例: {', '.join(names)}")
    page = file_path or _dataset_page(nid)
    return rows, {"file": src, "page": page, "note": "外销订单是接单不是出货", "count": len(rows)}


TSIA_LIST = "https://www.tsia.org.tw/Publications?nodeID=28"
_TWD = r"(?:新臺[幣币]|新台幣)"
_USD = r"(?:USD|US)\s*\$?\s*([0-9.]+)\s*(?:B|billion)"
_MONEY = rf"(?:達|為)?\s*{_TWD}\s*([0-9,]+)\s*億元.{{0,80}}?{_USD}"
SEGMENTS = (
    ("ic_industry", rf"台灣整體\s*IC\s*產業產值.{{0,120}}?{_MONEY}"),
    ("design", rf"IC\s*設計業產值.{{0,40}}?{_MONEY}"),
    ("manufacturing", rf"IC\s*製造業.{{0,20}}?{_MONEY}"),
    ("foundry", rf"晶圓代工.{{0,20}}?{_MONEY}"),
    ("memory", rf"記憶體與其他製造.{{0,20}}?{_MONEY}"),
    ("packaging", rf"IC\s*封裝業.{{0,20}}?{_MONEY}"),
    ("testing", rf"IC\s*測試業.{{0,20}}?{_MONEY}"),
)
YEAR_SEGMENTS = (
    ("ic_industry", rf"(?:預估)?\d{{4}}\s*年台灣\s*IC\s*產業產值.{{0,40}}?{_MONEY}"),
    ("design", rf"IC\s*設計業產值.{{0,40}}?{_MONEY}"),
    ("manufacturing", rf"IC\s*製造業.{{0,20}}?{_MONEY}"),
    ("foundry", rf"晶圓代工.{{0,20}}?{_MONEY}"),
    ("memory", rf"記憶體與其他製造.{{0,20}}?{_MONEY}"),
    ("packaging", rf"IC\s*封裝業.{{0,20}}?{_MONEY}"),
    ("testing", rf"IC\s*測試業.{{0,20}}?{_MONEY}"),
)


def _tsia_get(url):
    ctx = ssl._create_unverified_context()
    req = urllib.request.Request(url, headers={"User-Agent": common.UA, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=45) as resp:
            return resp.read(), resp.headers.get("Content-Type", ""), resp.geturl()
    except Exception as e:
        raise RuntimeError(f"TSIA 请求失败: {e}") from e


def _tsia_newsletters(limit):
    raw, _, _ = _tsia_get(TSIA_LIST)
    html = raw.decode("utf-8", errors="replace")
    items = []
    for block in re.findall(r'<div class="pubItem">(.*?)</div>', html, flags=re.S):
        sub = re.search(r'class="pubSubject">\s*([^<]+)', block)
        href = re.search(r'href="([^"]*DownloadNewsletter\?ID=\d+)"', block)
        if not sub or not href:
            continue
        title = re.sub(r"\s+", " ", sub.group(1)).strip()
        if "年刊" in title:
            continue
        url = href.group(1).strip()
        if url.startswith("//"):
            url = "https:" + url
        elif url.startswith("/"):
            url = "https://tsia.org.tw" + url
        elif not url.startswith("http"):
            url = "https://tsia.org.tw/" + url.lstrip("/")
        items.append({"title": title, "url": url})
        if len(items) >= int(limit):
            break
    return items


def _pdf_text(raw):
    try:
        import fitz
    except ImportError as e:
        raise SystemExit("[错误] taiwan value 需要 pymupdf：pip install pymupdf") from e
    doc = fitz.open(stream=raw, filetype="pdf")
    return "\n".join((doc[i].get_text() or "") for i in range(doc.page_count))


def _pair(text, patterns):
    out = []
    for name, pat in patterns:
        m = re.search(pat, text, flags=re.I | re.S)
        if not m:
            continue
        out.append((name, common.to_float(m.group(1)), common.to_float(m.group(2))))
    return out


def _parse_value(text, title, url):
    text = re.sub(r"\s+", " ", text)
    qm = re.search(r"(\d{4})\s*年(?:第)?([一二三四1-4])季\s*\((\d{2})Q([1-4])\)\s*台灣整體", text)
    quarter = f"20{qm.group(3)}Q{qm.group(4)}" if qm else None
    ym = re.search(r"預估\s*(\d{4})\s*年台灣\s*IC\s*產業產值", text)
    year = ym.group(1) if ym else None
    q_chunk = text
    y_chunk = ""
    if ym:
        q_chunk, y_chunk = text[: ym.start()], text[ym.start() :]
    rows = []
    for name, twd, usd in _pair(q_chunk, SEGMENTS):
        rows.append(
            {
                "period": quarter,
                "coverage": "quarter",
                "segment": name,
                "twd_bn": twd,
                "usd_bn": usd,
                "title": title,
                "url": url,
            }
        )
    for name, twd, usd in _pair(y_chunk, YEAR_SEGMENTS):
        rows.append(
            {
                "period": year,
                "coverage": "year_estimate" if year else "year",
                "segment": name,
                "twd_bn": twd,
                "usd_bn": usd,
                "title": title,
                "url": url,
            }
        )
    return rows


def latest_newsletter_pdf(out_path):
    """下载最新一期 TSIA 簡訊 PDF 到 out_path，返回 (path, title, url)。"""
    items = _tsia_newsletters(1)
    if not items:
        html = common.http_get_text(TSIA_LIST)
        recs, meta = common.handoff_unparsed(
            html=html,
            stem="tsia-list",
            url=TSIA_LIST,
            reason="TSIA 簡訊列表正则未抽出 DownloadNewsletter，请阅读页面全文。",
        )
        raise RuntimeError(meta["reason"] + f" file={meta.get('file')}")
    it = items[0]
    raw, _, final = _tsia_get(it["url"])
    if not raw.startswith(b"%PDF"):
        raise RuntimeError(f"TSIA 簡訊不是 PDF：{it['url']}")
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(raw)
    return out_path, it["title"], final


def value(limit=4):
    items = _tsia_newsletters(max(int(limit), 6))
    if not items:
        html = common.http_get_text(TSIA_LIST)
        return common.handoff_unparsed(
            html=html,
            stem="tsia-list",
            url=TSIA_LIST,
            reason="TSIA 簡訊列表正则未抽出 DownloadNewsletter，请阅读页面全文。",
        )
    rows = []
    parsed_files = 0
    for it in items:
        try:
            raw, ctype, final = _tsia_get(it["url"])
        except RuntimeError:
            continue
        if not raw.startswith(b"%PDF"):
            continue
        text = _pdf_text(raw)
        if "IC" not in text or "產值" not in text:
            continue
        parsed = _parse_value(text, it["title"], final)
        if parsed:
            rows.extend(parsed)
            parsed_files += 1
            if parsed_files >= int(limit):
                break
    if not rows:
        last_text = ""
        last_raw = None
        last_url = TSIA_LIST
        for it in items:
            try:
                raw, _, final = _tsia_get(it["url"])
            except RuntimeError:
                continue
            if not raw.startswith(b"%PDF"):
                continue
            last_raw, last_url = raw, final
            last_text = _pdf_text(raw)
            break
        return common.handoff_unparsed(
            text=last_text,
            bytes_data=last_raw,
            stem="tsia-value",
            url=last_url,
            reason="TSIA 簡訊 PDF 正则未抽出产值，请阅读全文。",
        )
    return rows, {
        "page": TSIA_LIST,
        "note": "工研院产科国际所口径，亿新台币；总部在台湾的公司。年值为预估时 coverage=year_estimate",
        "count": len(rows),
    }
