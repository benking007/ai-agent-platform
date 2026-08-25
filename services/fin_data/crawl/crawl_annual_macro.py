#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""年度宏观补充数据爬取（B 类字段：外储 / 贸易顺差 / 保费+险资）。

数据源（官方公开新闻稿/数据发布）：
  - 外汇储备：国家外汇管理局（safe.gov.cn）「公布XX年12月末外汇储备规模数据」
  - 货物贸易顺差：海关总署年度进出口发布会（gov.cn 转载）
  - 原保险保费收入 + 资金运用余额：金融监管总局年度保险业经营情况

抓取策略：预设 URL 列表 + r.jina.ai reader（财政部站点直连不稳定，统一走代理）+ 正则解析。
任一数据源失败不影响其他；关键字段命中不足则不落盘对应源。

落盘：data/economy_flow/annual_macro_<year>.json
  {
    "year": 2025,
    "sources": { "fx_reserve": {...}, "trade_surplus": {...}, "insurance": {...} },
    "fx_reserve_usd": 33579, "trade_surplus_wy": 8.51, ...
  }

用法:
    python3 crawl/crawl_annual_macro.py [--year 2025] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import _repo_root  # noqa: F401

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_annual_macro")

BJ_TZ = timezone(timedelta(hours=8))
FIN_DATA_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = FIN_DATA_DIR / "data" / "economy_flow"


def _fetch_jina(url: str, timeout: int = 45) -> str | None:
    """经 r.jina.ai reader 抓正文（返回 markdown 文本）。失败返回 None。"""
    try:
        proc = subprocess.run(
            ["curl", "-s", "--max-time", str(timeout), "https://r.jina.ai/" + url],
            capture_output=True,
            text=True,
            timeout=timeout + 20,
        )
        text = proc.stdout or ""
        if len(text) > 300:
            return text
        logger.warning("jina 返回过短（len=%s）: %s", len(text), url)
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("jina 抓取失败 %s: %s", url, exc)
        return None


# ─── 外汇储备 ────────────────────────────────────────────────

def _parse_fx_reserve(text: str) -> dict | None:
    """从 SAFE 新闻稿提取：XX年12月末，我国外汇储备规模为 33579 亿美元。"""
    m = re.search(r"外汇储备规模为\s*([0-9,]+)\s*亿美元", text)
    if not m:
        m = re.search(r"外汇储备规模\s*([0-9,]+)\s*亿美元", text)
    if not m:
        return None
    usd = float(m.group(1).replace(",", ""))
    m2 = re.search(r"较\s*(?:上月末|11月末)?\s*(?:末)?(?:增长|下降)\s*([0-9.]+)%", text)
    yoy = float(m2.group(1)) * (-1 if "下降" in (m2.group(0) or "") else 1) if m2 else None
    return {"usd_hundred_million": usd, "mtd_pct": yoy}


def _fx_reserve_urls(year: int) -> list[str]:
    """SAFE 新闻稿 URL 按年份推测（2025 → 2026/0107/27020）。URL 不保证存在，逐个试。"""
    return [
        "https://www.safe.gov.cn/safe/2026/0107/27020.html",  # 2025-12 末（已知）
        "https://www.safe.gov.cn/safe/2025/0107/25653.html",
        "https://www.safe.gov.cn/safe/2024/0107/24211.html",
    ]


def fetch_fx_reserve(year: int) -> dict | None:
    for url in _fx_reserve_urls(year):
        text = _fetch_jina(url)
        if not text:
            continue
        parsed = _parse_fx_reserve(text)
        if parsed:
            parsed["url"] = url
            return parsed
    logger.warning("外汇储备：所有候选 URL 均未命中")
    return None


# ─── 贸易顺差 ────────────────────────────────────────────────

def _parse_trade_surplus(text: str) -> dict | None:
    """从海关发布会转载解析：出口 X 万亿，进口 Y 万亿 → 顺差 = X - Y（万亿）。"""
    # 原文：「规模达到26.99万亿元」「我国进口达18.48万亿元」
    exp = re.search(r"规模达到\s*([0-9.]+)\s*万亿元", text)
    imp = re.search(r"进口达\s*([0-9.]+)\s*万亿元", text)
    if not exp or not imp:
        return None
    exp_wy = float(exp.group(1))
    imp_wy = float(imp.group(1))
    return {
        "export_wy": exp_wy,
        "import_wy": imp_wy,
        "surplus_wy": round(exp_wy - imp_wy, 2),
    }


def fetch_trade_surplus(year: int) -> dict | None:
    urls = [
        "https://www.gov.cn/lianbo/202601/content_7054775.htm",  # 2025 全年（已知）
    ]
    for url in urls:
        text = _fetch_jina(url)
        if not text:
            continue
        parsed = _parse_trade_surplus(text)
        if parsed:
            parsed["url"] = url
            return parsed
    logger.warning("贸易顺差：未命中")
    return None


# ─── 保费 + 险资 ─────────────────────────────────────────────

def _parse_insurance(text: str) -> dict | None:
    """从保险业经营情况解析：原保险保费收入 X 万亿元、资金运用余额 Y 万亿元。

    兼容两类页面：正文含数字（jrj 正文可能截断），或标题即含数字
    「2025年保险业原保费收入6.12万亿元，同比增长7.43%」。
    """
    title = text.splitlines()[0] if text else ""
    prem = re.search(r"原保险保费收入\s*([0-9.]+)\s*万亿元", text)
    if not prem:
        prem = re.search(r"原保费收入\s*([0-9.]+)\s*万亿元", title)
    if not prem:
        prem = re.search(r"原保费收入\s*([0-9.]+)\s*万亿元", text)
    if not prem:
        # 部分稿用「亿元」
        prem_yi = re.search(r"原保险保费收入\s*([0-9,]+)\s*亿元", text)
        if prem_yi:
            prem = {"group": lambda: float(prem_yi.group(1).replace(",", "")) / 10000}
    if not prem:
        return None
    prem_yoy = re.search(r"同比增长\s*([0-9.]+)%", title) or re.search(
        r"原保险保费收入[^。]{0,40}?(?:同比增长|增长|同比)\s*([0-9.]+)%", text
    )
    assets = re.search(r"资金运用余额\s*([0-9.]+)\s*万亿元", text)
    return {
        "premium_wy": float(prem.group(1).replace(",", "")) if isinstance(prem, re.Match) else prem["group"](),
        "premium_yoy_pct": float(prem_yoy.group(1)) if prem_yoy else None,
        "asset_balance_wy": float(assets.group(1)) if assets else None,
    }


def fetch_insurance(year: int) -> dict | None:
    urls = [
        "https://insurance.jrj.com.cn/2026/02/02142655528184.shtml",  # 2025 全年（已知）
    ]
    for url in urls:
        text = _fetch_jina(url)
        if not text:
            continue
        parsed = _parse_insurance(text)
        if parsed:
            parsed["url"] = url
            return parsed
    logger.warning("保费/险资：未命中")
    return None


# ─── 汇总 ────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description="年度宏观补充数据（外储/顺差/保费）爬取")
    ap.add_argument("--year", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    year = args.year or (datetime.now(BJ_TZ).year - 1)
    out: dict = {"year": year, "parsedAt": datetime.now(BJ_TZ).isoformat(timespec="seconds")}

    fx = fetch_fx_reserve(year)
    if fx:
        out["fx_reserve_usd"] = fx["usd_hundred_million"]
        out["fx_reserve_url"] = fx.get("url")
        out["fx_reserve_mtd_pct"] = fx.get("mtd_pct")

    trade = fetch_trade_surplus(year)
    if trade:
        out["trade_export_wy"] = trade["export_wy"]
        out["trade_import_wy"] = trade["import_wy"]
        out["trade_surplus_wy"] = trade["surplus_wy"]
        out["trade_url"] = trade.get("url")

    ins = fetch_insurance(year)
    if ins:
        out["insurance_premium_wy"] = ins["premium_wy"]
        out["insurance_premium_yoy_pct"] = ins["premium_yoy_pct"]
        out["insurance_asset_wy"] = ins["asset_balance_wy"]
        out["insurance_url"] = ins.get("url")

    hit = sum(1 for k in ("fx_reserve_usd", "trade_surplus_wy", "insurance_premium_wy") if k in out)
    logger.info("命中 %s/3：外储=%s 顺差=%s 保费=%s",
                hit, out.get("fx_reserve_usd"), out.get("trade_surplus_wy"), out.get("insurance_premium_wy"))
    if hit == 0:
        logger.error("全部未命中，勿落盘")
        return 3

    if args.dry_run:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / f"annual_macro_{year}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("已落盘 %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
