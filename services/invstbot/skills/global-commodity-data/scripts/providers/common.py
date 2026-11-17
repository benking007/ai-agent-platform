#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置、HTTP、输出。直连外网，不换源。"""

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
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

KEY_ALIASES = {
    "eia_key": "EIA_API_KEY",
    "usda_nass_key": "USDA_NASS_API_KEY",
    "gie_key": "GIE_API_KEY",
}

KEY_HELP = {
    "EIA_API_KEY": "https://www.eia.gov/opendata/register.php",
    "USDA_NASS_API_KEY": "https://quickstats.nass.usda.gov/api",
    "GIE_API_KEY": "https://agsi.gie.eu/#/api",
}

CONFIG_TEMPLATE = """\
# ============================================================
# Global Commodity Data - API Key
# 把真实 key 填到 KEY= 后面。不要把填好的文件随技能分发。
# 配置命令：python scripts/gcd.py config set <名称> <key>
# 名称：eia_key / usda_nass_key / gie_key
# 申请步骤见 references/api_key_guide.md
# ============================================================
"""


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
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        f.write(CONFIG_TEMPLATE)
        for k in (
            "EIA_API_KEY",
            "USDA_NASS_API_KEY",
            "GIE_API_KEY",
        ):
            f.write(f"{k}={cfg.get(k, '')}\n")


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
    raise SystemExit(f"[错误] 缺少 {env_name}。申请 {url} 后执行：python scripts/gcd.py config set {alias} <key>")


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
            body = e.read().decode("utf-8", errors="replace")[:6000]
            if e.code in (403, 503) and is_cf_page(body):
                raise RuntimeError(f"Cloudflare 拦截脚本访问。请用浏览器打开 {url.split('?')[0]}") from e
            if e.code in (502, 503) and attempt == 0:
                time.sleep(3)
                continue
            raise RuntimeError(f"HTTP {e.code} @ {url[:160]} {body[:400]}") from e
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


_CF_MARKERS = (
    "just a moment",
    "attention required! | cloudflare",
    "enable javascript and cookies to continue",
    "cf-browser-verification",
    "orchestrate/chl_page",
)


def is_cf_page(data):
    if isinstance(data, bytes):
        data = data[:6000].decode("utf-8", errors="replace")
    low = (data or "")[:6000].lower()
    return any(m in low for m in _CF_MARKERS)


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
        except Exception:
            html = None
        if html is not None and not is_cf_page(html):
            page.wait_for_timeout(2000)
            return page.content()
        page.wait_for_timeout(2000)
    raise RuntimeError(f"页面验证未完成（{wait_s}s）：{url}")


def chrome_html(url, warm_url=None, wait_s=90):
    """本机 Chrome 新窗口取渲染后的 HTML。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise RuntimeError("缺少 playwright：pip install playwright（本机需已装 Google Chrome）") from e
    print("[提示] 本机 Chrome 打开页面过验证（通常会自己过）……", file=sys.stderr)
    with sync_playwright() as p:
        browser, page = _chrome_browser(p)
        try:
            html = _chrome_wait(page, warm_url or url, wait_s)
            if warm_url:
                page.goto(url, wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(2000)
                html = page.content()
                if is_cf_page(html):
                    html = _chrome_wait(page, url, wait_s)
            return html
        finally:
            browser.close()


def chrome_download(warm_url, file_url, dest_path, wait_s=90):
    """本机 Chrome 新窗口：先打开预热页等静默验证结束，再导航到文件 URL 触发下载。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise RuntimeError("缺少 playwright：pip install playwright（本机需已装 Google Chrome）") from e
    dest_path = os.path.abspath(dest_path)
    os.makedirs(os.path.dirname(dest_path) or ".", exist_ok=True)
    print("[提示] 本机 Chrome 过验证后下载文件（通常会自己过）……", file=sys.stderr)
    with sync_playwright() as p:
        browser, page = _chrome_browser(p, accept_downloads=True)
        try:
            _chrome_wait(page, warm_url, wait_s)
            with page.expect_download(timeout=90000) as pending:
                try:
                    page.goto(file_url, timeout=90000)
                except Exception:
                    pass
            pending.value.save_as(dest_path)
            return dest_path
        finally:
            browser.close()


def chrome_list_download(page_url, out_dir, pick_url, wait_s=90):
    """一个 Chrome 窗口：先打开列表页过验证，再按 pick_url(html) 下载文件。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise RuntimeError("缺少 playwright：pip install playwright（本机需已装 Google Chrome）") from e
    os.makedirs(out_dir, exist_ok=True)
    print("[提示] 本机 Chrome 过验证后下载文件（通常会自己过）……", file=sys.stderr)
    with sync_playwright() as p:
        browser, page = _chrome_browser(p, accept_downloads=True)
        try:
            html = _chrome_wait(page, page_url, wait_s)
            file_url = pick_url(html)
            if not file_url:
                return html, None, None
            name = os.path.basename(urllib.parse.urlsplit(file_url).path) or "download.xlsx"
            dest = os.path.join(os.path.abspath(out_dir), name)
            with page.expect_download(timeout=90000) as pending:
                try:
                    page.goto(file_url, timeout=90000)
                except Exception:
                    pass
            pending.value.save_as(dest)
            return html, dest, file_url
        finally:
            browser.close()


def assert_xlsx(path, url):
    with open(path, "rb") as f:
        magic = f.read(4)
    if not magic.startswith(b"PK"):
        os.remove(path)
        raise RuntimeError(f"下载结果不是 xlsx：{url}")


def _cell(v):
    if v is None:
        return None
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float) and v == int(v):
        return int(v)
    if isinstance(v, (int, float, str, bool)):
        return v
    return str(v)


def read_workbook_grids(path):
    import pandas as pd
    xl = pd.ExcelFile(path)
    rows = []
    for name in xl.sheet_names:
        df = pd.read_excel(xl, sheet_name=name, header=None)
        df = df.dropna(how="all").dropna(axis=1, how="all")
        df = df.astype(object).where(pd.notnull(df), None)
        grid = [[_cell(v) for v in rec] for rec in df.itertuples(index=False, name=None)]
        rows.append({
            "sheet": str(name),
            "rows": len(grid),
            "cols": len(grid[0]) if grid else 0,
            "grid": grid,
        })
    if not rows:
        raise RuntimeError(f"工作簿无工作表：{path}")
    return rows


def save_bytes(data, path):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def write_records(records, fmt="json", output=None, source=None, meta=None, columns=None):
    if meta is None:
        meta = {}
    meta["source"] = source
    if fmt == "json":
        payload = {"meta": meta, "data": records}
        text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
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


def read_table_file(path, sheet=None):
    if not path or not os.path.isfile(path):
        raise RuntimeError(f"文件不存在: {path}")
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        raise SystemExit("[错误] 不解析 PDF。请提供 xlsx/xls/csv")
    try:
        import pandas as pd
    except ImportError as e:
        raise SystemExit("[错误] 读本地表需要 pandas + openpyxl：pip install pandas openpyxl") from e
    if ext in (".xlsx", ".xls"):
        df = pd.read_excel(path, sheet_name=0 if sheet is None else sheet)
    elif ext == ".csv":
        df = pd.read_csv(path)
    else:
        raise SystemExit(f"[错误] 不支持的文件类型 {ext}，需要 xlsx/xls/csv")
    df = df.astype(object).where(pd.notnull(df), None)
    return df.to_dict(orient="records")


def to_float(v):
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def strip_tags(html):
    import re
    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", html or "")
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&lt;", "<", text)
    text = re.sub(r"&gt;", ">", text)
    text = re.sub(r"&#\d+;", " ", text)
    return re.sub(r"\s+", " ", text).strip()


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
