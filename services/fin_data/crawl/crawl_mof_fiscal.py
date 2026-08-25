#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""财政部年度财政收支数据爬取（B 类字段半自动数据源）。

抓取财政部「财政数据」栏目（gks.mof.gov.cn/tongjishuju/）中对应年度的
「XX年财政收支情况」页面，解析关键数字后落盘为 JSON：

    data/economy_flow/mof_fiscal_<year>.json

解析字段（与 cn-economy-flow 2025.json 中 moF / local-gov 节点对齐）：
  - general_revenue     全国一般公共预算收入（亿元）
  - general_revenue_yoy 收入同比（%，负数为下降）
  - tax_revenue         全国税收收入（亿元）
  - tax_revenue_yoy     税收同比（%）
  - non_tax_revenue     非税收入（亿元）
  - general_expense     全国一般公共预算支出（亿元）
  - general_expense_yoy 支出同比（%）
  - fund_revenue        全国政府性基金预算收入（亿元）
  - land_sale           国有土地使用权出让收入（亿元）
  - land_sale_yoy       土地出让收入同比（%）
  - gov_fund_expense    全国政府性基金预算支出（亿元）

B 类字段：来源为财政部官网公开数据，机器抓取 + 正则解析，
数值为官方口径；build_economy_flow_year.py 据此打 key 并生成 value 文本。

用法:
    python3 crawl/crawl_mof_fiscal.py [--year 2025] [--dry-run]

调度建议：每年 1 月底（年度收支数据通常 1 月下旬发布）跑一次。
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

import _repo_root  # noqa: F401

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_mof_fiscal")

BJ_TZ = timezone(timedelta(hours=8))
FIN_DATA_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = FIN_DATA_DIR / "data" / "economy_flow"

# 财政部「财政数据」栏目首页（按发布日期倒序）
LIST_URL = "http://www.mof.gov.cn/gkml/caizhengshuju/"

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


def _fetch(url: str, timeout: int = 25) -> str:
    """双通道抓取：优先直连财政部（重试 2 次），失败回退 r.jina.ai reader 代理。

    财政部 gks.mof.gov.cn 子域正文页对本服务器 IP 常返回 502 网关错误，
    但 www.mof.gov.cn 列表页正常；r.jina.ai 代理可稳定取到全文。
    """
    attempts = 0
    last_err: Exception | None = None
    while attempts < 3:
        attempts += 1
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            for enc in ("utf-8", "gbk", "gb18030"):
                try:
                    return raw.decode(enc)
                except (UnicodeDecodeError, LookupError):
                    continue
            return raw.decode("utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            logger.info("直连失败(%s)：%s，重试 %s/3", type(exc).__name__, exc, attempts)
    # 回退：r.jina.ai reader（经 subprocess curl；urllib UA 会被 jina 403 拒）
    proxy_url = "https://r.jina.ai/" + url
    try:
        proc = subprocess.run(
            ["curl", "-s", "--max-time", str(timeout + 15), proxy_url],
            capture_output=True,
            text=True,
            timeout=timeout + 25,
        )
        text = proc.stdout or ""
        if "财政收支" in text:
            logger.info("已通过 r.jina.ai 代理取到正文")
            return text
        logger.warning("r.jina.ai 代理返回内容不含关键字段，丢弃（len=%s）", len(text))
    except Exception as exc:  # noqa: BLE001
        last_err = exc
    raise RuntimeError(f"正文抓取失败（直连+代理均失败）：{url} {last_err}")


def _find_year_page(year: int) -> str | None:
    """在栏目首页找「{year}年财政收支情况」条目 URL（优先标题精确匹配）。"""
    html = _fetch(LIST_URL)
    # <li><a href="..." title='2025年财政收支情况' ...>2025年财政收支情况</a>
    pat = re.compile(r"<a[^>]+href=['\"]([^'\"]+)['\"][^>]*title=['\"]?{y}年财政收支情况".format(y=year), re.I)
    m = pat.search(html)
    if not m:
        # 兜底：href 在前
        pat2 = re.compile(r"title=['\"]?{y}年财政收支情况['\"]?[^>]*href=['\"]([^'\"]+)".format(y=year), re.I)
        m = pat2.search(html)
    if not m:
        logger.warning("栏目首页未找到 %s 年财政收支情况条目", year)
        return None
    url = m.group(1)
    if url.startswith("http"):
        return url
    if url.startswith("../../"):
        return "http://www.mof.gov.cn" + url[6:]
    if url.startswith("/"):
        return "http://www.mof.gov.cn" + url
    return "http://gks.mof.gov.cn/tongjishuju/" + url.lstrip("./")


_TAG_RE = re.compile(r"<[^>]+>")


def _to_text(html_or_md: str) -> str:
    """剥离 HTML 标签（直连拿到 HTML、jina 代理拿到 markdown，统一成纯文本）。"""
    return _TAG_RE.sub(" ", html_or_md)


def _num(html: str, label: str) -> tuple[float | None, float | None]:
    """按中文标签抓「XX 亿元，比上年增长/下降 Y%」；返回 (金额亿元, 同比%)。"""
    text = _to_text(html)
    pat = re.compile(
        label + r"\s*([0-9,]+)\s*亿元[^。]*?比上年(增长|下降)\s*([0-9.]+)%",
    )
    m = pat.search(text)
    if not m:
        return None, None
    amount = float(m.group(1).replace(",", ""))
    yoy = float(m.group(3)) * (-1 if m.group(2) == "下降" else 1)
    return amount, yoy


def parse_fiscal(html: str, year: int) -> dict:
    out: dict = {"year": year, "source": "财政部官网-财政收支情况", "parsedAt": None}
    # 一般公共预算收入
    rev, rev_yoy = _num(html, r"全国一般公共预算收入")
    tax, tax_yoy = _num(html, r"全国\s*税收收入")
    non_tax, _ = _num(html, r"非税收入")
    exp, exp_yoy = _num(html, r"全国一般公共预算支出")
    fund_rev, _ = _num(html, r"全国政府性基金预算收入")
    land, land_yoy = _num(html, r"国有土地使用权出让收入")
    fund_exp, _ = _num(html, r"全国政府性基金预算支出")

    out["general_revenue"] = rev
    out["general_revenue_yoy"] = rev_yoy
    out["tax_revenue"] = tax
    out["tax_revenue_yoy"] = tax_yoy
    out["non_tax_revenue"] = non_tax
    out["general_expense"] = exp
    out["general_expense_yoy"] = exp_yoy
    out["fund_revenue"] = fund_rev
    out["land_sale"] = land
    out["land_sale_yoy"] = land_yoy
    out["gov_fund_expense"] = fund_exp
    out["parsedAt"] = datetime.now(BJ_TZ).isoformat(timespec="seconds")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="财政部年度财政收支爬取")
    ap.add_argument("--year", type=int, default=None, help="目标年度（默认去年）")
    ap.add_argument("--dry-run", action="store_true", help="只打印解析结果不落盘")
    args = ap.parse_args()

    year = args.year or (datetime.now(BJ_TZ).year - 1)
    url = _find_year_page(year)
    if not url:
        logger.error("未找到 %s 年财政收支数据页面，请人工核对财政部官网", year)
        return 2
    logger.info("fetch %s", url)
    html = _fetch(url)
    data = parse_fiscal(html, year)
    hit = sum(1 for v in (data.get("general_revenue"), data.get("tax_revenue"), data.get("general_expense")) if v)
    logger.info("解析命中：一般公共预算收入=%s 税收=%s 支出=%s 土地出让=%s",
                data.get("general_revenue"), data.get("tax_revenue"),
                data.get("general_expense"), data.get("land_sale"))
    if hit < 3:
        logger.error("关键字段命中不足（%s/3），页面结构可能变化，勿落盘防污染", hit)
        return 3

    if args.dry_run:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / f"mof_fiscal_{year}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("已落盘 %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
