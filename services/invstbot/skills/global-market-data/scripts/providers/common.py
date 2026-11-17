#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公共工具：UTF-8 输出、HTTP JSON 请求、记录输出（json/csv/excel）、配置读取"""

import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# providers/common.py → scripts/providers → scripts → skill 根目录（需 3 层 dirname）
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG_PATH = os.path.join(SKILL_DIR, "config.txt")
TIMEOUT = 45
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) gmd-skill research"

CONFIG_TEMPLATE = """\
# ============================================================
# Global Market Data - API Key 配置文件
# 直接编辑本文件：把真实 key 填到对应 KEY= 后面保存即可
# 可配置项（KEY 名 = 配置命令名）：
#   TWELVEDATA_API_KEY = twelve_data_key （申请 https://twelvedata.com/pricing）
#   FMP_API_KEY        = fmp_key        （申请 https://site.financialmodelingprep.com/developer/docs）
#   FRED_API_KEY       = fred_key       （申请 https://fred.stlouisfed.org/docs/api/api_key.html）
#   FINNHUB_API_KEY    = finnhub_key    （申请 https://finnhub.io/register ，新闻/推荐/IPO/概况）
# 也可用命令配置：gmd.py config set <配置命令名> <key>
# 申请步骤详见 references/api_key_guide.md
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
    """解析 KEY=VALUE 纯文本配置（忽略 # 注释与空行）"""
    out = {}
    if not os.path.exists(path):
        return out
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip()
                if k:
                    out[k] = v
    except Exception:
        pass
    return out


def load_config():
    """读取 config.txt，返回 {环境变量名: 值}。"""
    return _parse_txt(CONFIG_PATH)


def save_config(cfg):
    """按 KEY=VALUE 写入 config.txt（保留注释模板）"""
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        f.write(CONFIG_TEMPLATE)
        for k, v in cfg.items():
            if v:
                f.write(f"{k}={v}\n")


def get_key(env_name, cfg_key=None):
    """环境变量优先，否则读 config.txt 中的同名 KEY。"""
    v = os.environ.get(env_name, "").strip()
    if v:
        return v
    v = load_config().get(env_name, "").strip()
    return v or None


def _direct_opener():
    """绕过系统代理直连（实测环境代理失效会导致全部源 10061 连接拒绝）"""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_get_json(url, headers=None, params=None, timeout=TIMEOUT, retry=3, retry_wait=5):
    """GET 请求并解析 JSON，含退避重试。params 作为 query string 拼接。直连不走代理。"""
    hdrs = {"User-Agent": UA}
    if headers:
        hdrs.update(headers)
    if params:
        sep = "&" if "?" in url else "?"
        url = url + sep + urllib.parse.urlencode(params)
    last_err = None
    for attempt in range(retry):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with _direct_opener().open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}"
            if e.code in (429, 500, 502, 503):
                time.sleep(retry_wait * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {e.code} @ {url[:120]}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            last_err = str(e)
            time.sleep(retry_wait * (attempt + 1))
        except json.JSONDecodeError as e:
            last_err = f"JSON解析失败: {e}"
            time.sleep(2)
    raise RuntimeError(f"请求失败（重试{retry}次）: {last_err}")


def http_get_text(url, headers=None, timeout=TIMEOUT):
    """GET 请求返回文本（直连不走代理）"""
    hdrs = {"User-Agent": UA}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with _direct_opener().open(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def to_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def write_records(records, fmt="json", output=None, columns=None, source=None, meta=None):
    """records: list[dict]；fmt: json|csv|excel；返回标记 source 的元信息"""
    payload = records
    if meta is None:
        meta = {}
    meta["source"] = source
    if fmt == "json":
        if output:
            with open(output, "w", encoding="utf-8") as f:
                json.dump({"meta": meta, "data": records}, f, ensure_ascii=False, indent=2)
            print(f"已写入 {output}（{len(records)} 条）")
        else:
            print(json.dumps({"meta": meta, "data": records}, ensure_ascii=False, indent=2))
        return
    # csv / excel 需要 pandas
    try:
        import pandas as pd
    except ImportError:
        if fmt == "csv":
            _write_csv_stdlib(records, output)
            return
        print("[错误] excel 输出需要 pandas + openpyxl：pip install pandas openpyxl", file=sys.stderr)
        sys.exit(3)
    df = pd.DataFrame(records)
    if columns:
        df = df[[c for c in columns if c in df.columns]]
    if fmt == "excel":
        if not output:
            print("[错误] excel 输出必须指定 --output", file=sys.stderr)
            sys.exit(3)
        df.to_excel(output, index=False)
        print(f"已写入 {output}（{len(df)} 行，来源: {source}）")
    else:
        if output:
            df.to_csv(output, index=False, encoding="utf-8-sig")
            print(f"已写入 {output}（{len(df)} 行，来源: {source}）")
        else:
            print(df.to_csv(index=False), end="")


def _write_csv_stdlib(records, output):
    import csv
    text = io.StringIO()
    if records:
        w = csv.DictWriter(text, fieldnames=list(records[0].keys()), extrasaction="ignore")
        w.writeheader()
        w.writerows(records)
    if output:
        with open(output, "w", encoding="utf-8-sig", newline="") as f:
            f.write(text.getvalue())
        print(f"已写入 {output}（{len(records)} 行）")
    else:
        sys.stdout.write(text.getvalue())
