#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""险资配置年度数据爬取（B 类字段：资金运用余额 / 债券配置 / 股票+基金配置）。

数据源：经济日报（ce.cn）转载金融监管总局披露的险资年度成绩单
（nfra.gov.cn 官网为 Angular SPA，正文由异步接口加载，不可直接抓取）。

解析字段（与 cn-economy-flow insurance 节点对齐）：
  - asset_balance_wy       资金运用余额（万亿元，年末）
  - asset_balance_yoy_pct  余额同比（%）
  - bond_wy / bond_pct     债券配置余额（万亿元）/ 占比（%）
  - equity_fund_wy / equity_fund_pct  股票+基金合计余额（万亿元）/ 占比（%）
  - stock_wy / fund_wy     股票余额 / 基金余额（万亿元）

落盘：data/economy_flow/insurance_assets_<year>.json

用法:
    python3 crawl/crawl_insurance_assets.py [--year 2025] [--dry-run]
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
logger = logging.getLogger("crawl_insurance_assets")

BJ_TZ = timezone(timedelta(hours=8))
FIN_DATA_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = FIN_DATA_DIR / "data" / "economy_flow"

# 经济日报「险资年度成绩单」URL（按年份，候选列表逐个试）
_SOURCE_URLS: dict[int, list[str]] = {
    2025: [
        "http://finance.ce.cn/insurance1/scrollnews/202602/t20260225_2787493.shtml",
    ],
}


def _fetch_jina(url: str, timeout: int = 45) -> str | None:
    try:
        proc = subprocess.run(
            ["curl", "-s", "--max-time", str(timeout), "https://r.jina.ai/" + url],
            capture_output=True,
            text=True,
            timeout=timeout + 20,
        )
        text = proc.stdout or ""
        return text if len(text) > 300 else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("jina 抓取失败 %s: %s", url, exc)
        return None


def _parse(text: str) -> dict | None:
    """从经济日报转载页解析险资配置数据。"""
    bal = re.search(r"资金运用余额(?:达|为|近)?\s*([0-9.]+)\s*万亿元", text)
    if not bal:
        # 「保险公司资金运用余额近38.5万亿元」
        bal = re.search(r"资金运用余额近\s*([0-9.]+)\s*万亿元", text)
    if not bal:
        return None
    yoy = re.search(r"较\s*20\d{2}年初增长\s*([0-9.]+)%", text) or re.search(
        r"较当年初增长\s*([0-9.]+)%", text
    )
    bond = re.search(r"债券配置余额达\s*([0-9.]+)\s*万亿元", text)
    bond_pct = re.search(r"配置占比小幅回升至\s*([0-9.]+)%", text)
    eq = re.search(r"(?:股票|权益)\+\s*基金.{0,20}合计余额达\s*([0-9.]+)\s*万亿元", text)
    if not eq:
        eq = re.search(r"“股票\+基金”合计余额达\s*([0-9.]+)\s*万亿元", text)
    eq_pct = re.search(r"“股票\+基金”合计占比达\s*([0-9.]+)%", text)
    stock = re.search(r"股票资产余额\s*([0-9.]+)\s*万亿元", text)
    fund = re.search(r"基金资产余额\s*([0-9.]+)\s*万亿元", text)

    return {
        "asset_balance_wy": float(bal.group(1)),
        "asset_balance_yoy_pct": float(yoy.group(1)) if yoy else None,
        "bond_wy": float(bond.group(1)) if bond else None,
        "bond_pct": float(bond_pct.group(1)) if bond_pct else None,
        "equity_fund_wy": float(eq.group(1)) if eq else None,
        "equity_fund_pct": float(eq_pct.group(1)) if eq_pct else None,
        "stock_wy": float(stock.group(1)) if stock else None,
        "fund_wy": float(fund.group(1)) if fund else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="险资配置年度数据爬取")
    ap.add_argument("--year", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    year = args.year or (datetime.now(BJ_TZ).year - 1)
    urls = _SOURCE_URLS.get(year, [])
    data: dict | None = None
    used_url = None
    for url in urls:
        text = _fetch_jina(url)
        if not text:
            continue
        parsed = _parse(text)
        if parsed and parsed.get("asset_balance_wy"):
            data = parsed
            used_url = url
            break

    if not data:
        logger.error("险资配置数据未命中（year=%s）", year)
        return 3

    data["year"] = year
    data["source"] = "经济日报转载-金融监管总局披露"
    data["url"] = used_url
    data["parsedAt"] = datetime.now(BJ_TZ).isoformat(timespec="seconds")
    logger.info("命中：余额=%s 万亿(+%s%%) 债券=%s 万亿(%s%%) 股票+基金=%s 万亿(%s%%)",
                data["asset_balance_wy"], data.get("asset_balance_yoy_pct"),
                data.get("bond_wy"), data.get("bond_pct"),
                data.get("equity_fund_wy"), data.get("equity_fund_pct"))

    if args.dry_run:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / f"insurance_assets_{year}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("已落盘 %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
