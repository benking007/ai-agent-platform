#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置、HTTP、输出工具（科技行业数据版）。"""

from __future__ import annotations

import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG_PATH = os.path.join(SKILL_DIR, "config.txt")
TIMEOUT = 60
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

KEY_ALIASES = {
    "fred_key":      "FRED_API_KEY",
    "sa_key":        "SA_API_KEY",
    "eia_key":       "EIA_API_KEY",
}

KEY_HELP = {
    "FRED_API_KEY":    "https://fred.stlouisfed.org/docs/api/api_key.html",
    "SA_API_KEY":      "https://siliconanalysts.com/developers",
    "EIA_API_KEY":     "https://www.eia.gov/opendata/register.php",
}

KEY_ORDER = (
    "FRED_API_KEY",
    "SA_API_KEY",
    "EIA_API_KEY",
)


def ensure_utf8():
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "buffer") and stream.encoding and stream.encoding.lower() != "utf-8":
            wrapper = io.TextIOWrapper(stream.buffer, encoding="utf-8", errors="replace")
            if stream is sys.stdout:
                sys.stdout = wrapper
            else:
                sys.stderr = wrapper


def _parse_txt(path):
    out = {}
    if not os.path.exists(path):
        return out
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip()
            if k:
                out[k] = v
    return out


def load_config():
    return _parse_txt(CONFIG_PATH)


def save_config(cfg):
    lines = [
        "# ============================================================\n",
        "# Tech Industry Data - API Key 配置\n",
        "# 配置命令：python scripts/tech.py config set <名称> <key>\n",
        "# 名称：fred_key / sa_key / eia_key\n",
        "# 申请说明见 references/api-keys.md\n",
        "# ============================================================\n",
    ]
    # 按 KEY_ORDER 写入，再补上 cfg 中多余的 key
    written = set()
    for k in KEY_ORDER:
        lines.append(f"{k}={cfg.get(k, '')}\n")
        written.add(k)
    for k, v in cfg.items():
        if k not in written:
            lines.append(f"{k}={v}\n")
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        f.writelines(lines)


def get_key(env_name):
    v = os.environ.get(env_name, "").strip()
    if v:
        return v
    return load_config().get(env_name, "").strip() or None


def require_key(env_name):
    key = get_key(env_name)
    if key:
        return key
    url = KEY_HELP.get(env_name, "")
    alias = next((a for a, e in KEY_ALIASES.items() if e == env_name), env_name)
    raise SystemExit(
        f"[错误] 缺少 {env_name}。申请 {url} 后执行：python scripts/tech.py config set {alias} <key>"
    )


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_get(url, headers=None, timeout=TIMEOUT):
    hdrs = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    last = None
    for attempt in range(2):
        try:
            with _opener().open(req, timeout=timeout) as resp:
                return resp.read(), resp.headers.get("Content-Type", ""), resp.geturl()
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")[:400]
            if e.code in (403, 503) and "Just a moment" in body:
                raise RuntimeError(
                    "Cloudflare 拦截脚本访问 "
                    f"{url.split('?')[0]}。"
                    "不要用浏览器标识重试。有 save 的命令先 save 再 --file；"
                    "Dell'Oro 执行：python scripts/tech.py ai save "
                    "--url https://www.delloro.com/news/ --out downloads/delloro_news.html，然后阅读该 HTML。"
                ) from e
            raise RuntimeError(f"HTTP {e.code} @ {url[:160]} {body}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            if attempt == 0:
                time.sleep(3)
                continue
            raise RuntimeError(f"请求失败 @ {url[:160]}: {e}") from e
    raise RuntimeError(f"请求失败 @ {url[:160]}: {last}")


def http_get_json(url, headers=None, params=None, timeout=TIMEOUT):
    if params:
        sep = "&" if "?" in url else "?"
        url = url + sep + urllib.parse.urlencode(params, doseq=True)
    raw, _, _ = http_get(url, headers=headers, timeout=timeout)
    text = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"JSON 解析失败 @ {url[:160]}: {e}") from e


def http_get_text(url, headers=None, timeout=TIMEOUT):
    raw, _, _ = http_get(url, headers=headers, timeout=timeout)
    return raw.decode("utf-8", errors="replace")


def http_get_bytes(url, headers=None, timeout=TIMEOUT):
    raw, ctype, final = http_get(url, headers=headers, timeout=timeout)
    return raw, ctype, final


def strip_tags(html):
    import re
    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", html)
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&lt;", "<", text)
    text = re.sub(r"&gt;", ">", text)
    text = re.sub(r"&#\d+;", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def to_float(v):
    import math
    if v is None or v == "":
        return None
    if isinstance(v, float):
        return None if math.isnan(v) else v
    if isinstance(v, int):
        return float(v)
    s = str(v).strip().replace(",", "").replace("%", "").replace("$", "")
    try:
        x = float(s)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) else x


def write_records(records, fmt="json", output=None, source=None, meta=None, columns=None):
    if meta is None:
        meta = {}
    meta["source"] = source
    if fmt == "json":
        payload = {"meta": meta, "data": records}
        text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
        if output:
            os.makedirs(os.path.dirname(os.path.abspath(output)) or ".", exist_ok=True)
            with open(output, "w", encoding="utf-8") as f:
                f.write(text)
            print(f"已写入 {output}（{len(records)} 条）")
        else:
            print(text)
        if meta.get("handoff"):
            print(
                f"[handoff] 正则未抽出结构化数字。请阅读 {meta.get('file')} 全文抽取，禁止用邻近数据顶替。",
                file=sys.stderr,
            )
        return
    if fmt in ("csv", "excel") and not output:
        raise SystemExit("[错误] csv/excel 必须指定 --out")
    try:
        import pandas as pd
    except ImportError as e:
        raise SystemExit("[错误] csv/excel 需要 pandas + openpyxl：pip install pandas openpyxl") from e
    df = pd.DataFrame(records)
    if columns:
        df = df[[c for c in columns if c in df.columns]]
    os.makedirs(os.path.dirname(os.path.abspath(output)) or ".", exist_ok=True)
    if fmt == "excel":
        df.to_excel(output, index=False)
    else:
        df.to_csv(output, index=False, encoding="utf-8-sig")
    print(f"已写入 {output}（{len(df)} 行，来源: {source}）")


HANDOFF_NOTE = (
    "正则/结构化抽取失败。请阅读 file（或 JSON 的 text 字段）全文，"
    "自行抽取用户要的数字，并标注源与期。全文也没有就跳过该项，禁止用邻近数据顶替。"
)


def handoff_unparsed(
    *,
    text="",
    html=None,
    bytes_data=None,
    stem="unparsed",
    url=None,
    reason="",
    extra_meta=None,
):
    """原文落到 downloads/unparsed/，返回 (records, meta)。正则抽不出时用这个，不要 raise 后让 Agent 两手空空。"""
    import re as _re

    downloads = os.path.join(SKILL_DIR, "downloads", "unparsed")
    os.makedirs(downloads, exist_ok=True)
    safe = _re.sub(r"[^A-Za-z0-9._-]+", "-", (stem or "unparsed")).strip("-")[:80] or "unparsed"
    file_path = None
    body = text or ""
    if bytes_data is not None:
        ext = ".pdf" if bytes_data[:4] == b"%PDF" else ".bin"
        bin_path = os.path.join(downloads, safe + ext)
        with open(bin_path, "wb") as f:
            f.write(bytes_data)
        if not body and bytes_data[:4] == b"%PDF":
            try:
                import fitz

                doc = fitz.open(stream=bytes_data, filetype="pdf")
                body = "\n".join((doc[i].get_text() or "") for i in range(doc.page_count))
            except Exception:
                body = ""
        if body:
            file_path = os.path.join(downloads, safe + ".txt")
            with open(file_path, "w", encoding="utf-8", errors="replace") as f:
                f.write(body)
        else:
            file_path = bin_path
    elif html is not None:
        html_path = os.path.join(downloads, safe + ".html")
        with open(html_path, "w", encoding="utf-8", errors="replace") as f:
            f.write(html)
        body = body or strip_tags(html)
        file_path = os.path.join(downloads, safe + ".txt")
        with open(file_path, "w", encoding="utf-8", errors="replace") as f:
            f.write(body)
    else:
        file_path = os.path.join(downloads, safe + ".txt")
        with open(file_path, "w", encoding="utf-8", errors="replace") as f:
            f.write(body)

    cap = 60000
    truncated = len(body) > cap
    rec = {
        "handoff": True,
        "file": file_path,
        "url": url,
        "reason": reason,
        "text": body if not truncated else body[:cap] + "\n\n[已截断，请 Read file 阅读全文]",
        "truncated": truncated,
    }
    meta = {
        "handoff": True,
        "parse": "failed",
        "file": file_path,
        "url": url,
        "reason": reason,
        "note": HANDOFF_NOTE,
        "count": 0,
    }
    if extra_meta:
        meta.update(extra_meta)
    return [rec], meta


def _is_cf_page(html, title=""):
    blob = f"{html or ''} {title or ''}"
    low = blob.lower()
    return (
        "Just a moment" in blob
        or "cf-browser-verification" in low
        or "attention required" in low
        or "cdn-cgi/challenge" in low
    )


def save_html_chrome(url, out_path, wait_selector="article, table, h1"):
    """用本机 Chrome 另存 HTML。Cloudflare 挑战页的 h1 不当成功；headless 仍拦则改有界面重试。"""
    out_path = os.path.abspath(out_path)
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    last = None
    html = title = final_url = None
    for headless in (True, False):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:
            raise RuntimeError(
                "缺少 playwright。pip install playwright。必须用本机已装的 Chrome（channel=chrome）。"
            ) from e
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(
                    channel="chrome",
                    headless=headless,
                    args=["--disable-blink-features=AutomationControlled"],
                )
            except Exception as e:
                raise RuntimeError("无法启动本机 Google Chrome。请先安装 Chrome。") from e
            context = browser.new_context(
                locale="en-US",
                viewport={"width": 1400, "height": 900},
                user_agent=UA,
            )
            page = context.new_page()
            page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=90000)
                for _ in range(20):
                    html = page.content()
                    title = page.title()
                    if not _is_cf_page(html, title):
                        break
                    page.wait_for_timeout(1500)
                if not _is_cf_page(html, title):
                    try:
                        page.wait_for_selector(wait_selector, timeout=20000)
                    except Exception:
                        pass
                    html = page.content()
                    title = page.title()
                final_url = page.url
            except Exception as e:
                last = e
                html = None
            finally:
                browser.close()
        if html and not _is_cf_page(html, title or ""):
            break
        last = last or RuntimeError("Cloudflare 挑战未通过")
    if not html or _is_cf_page(html, title or ""):
        raise RuntimeError(f"Cloudflare 仍拦截。用有界面 Chrome 打开 {url} 另存为 HTML") from last
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    return {"path": out_path, "title": title, "url": final_url, "chars": len(html)}


def _chrome_browser(p, accept_downloads=False):
    try:
        browser = p.chromium.launch(
            channel="chrome",
            headless=False,
            args=["--disable-blink-features=AutomationControlled"],
        )
    except Exception as e:
        raise RuntimeError("无法启动本机 Google Chrome。请先安装 Chrome。") from e
    ctx = browser.new_context(accept_downloads=accept_downloads, viewport={"width": 1400, "height": 900})
    ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
    return browser, ctx.new_page()


def _chrome_wait(page, url, wait_s=90):
    page.goto(url, wait_until="domcontentloaded", timeout=90000)
    deadline = time.time() + wait_s
    while time.time() < deadline:
        try:
            html = page.content()
            title = page.title()
        except Exception:
            html = None
            title = ""
        if html is not None and not _is_cf_page(html, title):
            page.wait_for_timeout(2000)
            return page.content()
        page.wait_for_timeout(2000)
    raise RuntimeError(f"页面验证未完成（{wait_s}s）：{url}")

