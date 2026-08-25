#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""年度切片自动生成脚本：cn-economy-flow 数据按年度切片的 A 类字段自动快照。

用途：每年初跑一次（或手动），基于最新已有切片生成 <year>.json。
  - A 类字段（官方数值源，可自动）：按 label 命中映射表 → 拉取该年度 12 月/年末值自动更新，并打上 `key` 标记
  - B/C/D 类字段（人工）：保留模板内容，不打 key，需人工修订
  - 若目标切片已存在：默认不覆盖（历史定稿不可动），--force 才重生成

用法：
  python3 scripts/build_economy_flow_year.py 2026
  python3 scripts/build_economy_flow_year.py --force 2026

数据源：
  - tushare cn_m（M2/M1/M0 余额+同比）、cn_sf（社融存量）、gdp（GDP 总量+同比）
  - cn_macro_monthly（cn_10y 国债收益率、usdcny 汇率等）
依赖 fin-data 服务已启动（本机 :8000）或 core 可导入。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from typing import Any

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(PROJECT_ROOT, "data", "economy_flow")

BASE = os.environ.get("FIN_DATA_BASE_URL", "http://127.0.0.1:8000")

# ---------------------------------------------------------------------------
# A 类字段映射：label 子串 → 取值逻辑
# 每个取值函数返回 {value: 展示文本, key: 机器键, source: 来源说明} 或 None
# ---------------------------------------------------------------------------


def _tushare_m(year: int) -> dict[str, dict[str, Any]]:
    """拉取 tushare cn_m 年度 12 月数据。"""
    import urllib.request

    url = f"{BASE}/api/v1/tushare/macro/m?m={year}12"
    with urllib.request.urlopen(url, timeout=15) as r:
        d = json.loads(r.read().decode())
    items = d.get("items") or []
    if not items:
        return {}
    it = items[0]
    return {
        "m2_balance": {
            "value": f"{it.get('m2', 0) / 10000:.1f} 万亿（{year} 末，+{it.get('m2_yoy', '?')}%）",
            "key": "m2_balance",
            "source": "tushare cn_m",
        },
        "m1_balance": {
            "value": f"{it.get('m1', 0) / 10000:.1f} 万亿（{year} 末，+{it.get('m1_yoy', '?')}%）",
            "key": "m1_balance",
            "source": "tushare cn_m",
        },
        "m0_balance": {
            "value": f"{it.get('m0', 0) / 10000:.1f} 万亿（{year} 末，+{it.get('m0_yoy', '?')}%）",
            "key": "m0_balance",
            "source": "tushare cn_m",
        },
    }


def _tushare_sf(year: int) -> dict[str, dict[str, Any]]:
    import urllib.request

    url = f"{BASE}/api/v1/tushare/macro/sf?m={year}12"
    with urllib.request.urlopen(url, timeout=15) as r:
        d = json.loads(r.read().decode())
    items = d.get("items") or []
    if not items:
        return {}
    it = items[0]
    stock = it.get("stk_endval")
    out: dict[str, dict[str, Any]] = {}
    if stock:
        # Tushare sf.stk_endval 单位口径不稳（部分年份返回万亿、部分亿元）：
        # <1000 视为万亿（442 → 442.1 万亿），>=10000 视为亿元（转万亿）。
        if stock >= 10000:
            stock_wy = stock / 10000
        else:
            stock_wy = stock
        out["sf_stock"] = {
            "value": f"{stock_wy:.1f} 万亿（{year} 末）",
            "key": "sf_stock",
            "source": "tushare cn_sf",
        }
    if it.get("inc_cumval"):
        inc = it.get("inc_cumval")
        if inc >= 10000:
            inc_wy = inc / 10000
        else:
            inc_wy = inc
        out["sf_inc"] = {
            "value": f"{inc_wy:.1f} 万亿（{year} 全年）",
            "key": "sf_inc",
            "source": "tushare cn_sf",
        }
    return out


def _tushare_gdp(year: int) -> dict[str, dict[str, Any]]:
    import urllib.request

    url = f"{BASE}/api/v1/tushare/macro/gdp?q={year}Q4"
    with urllib.request.urlopen(url, timeout=15) as r:
        d = json.loads(r.read().decode())
    items = d.get("items") or []
    if not items:
        return {}
    it = items[0]
    return {
        "gdp": {
            "value": f"{it.get('gdp', 0) / 10000:.2f} 万亿（{year}，+{it.get('gdp_yoy', '?')}%）",
            "key": "gdp",
            "source": "tushare gdp",
        },
    }


def _cn_macro(indicator: str, year: int) -> dict[str, dict[str, Any]] | None:
    """从 cn_macro_monthly 取指定年度 12 月值（无 12 月则取该年度最近点）。"""
    import urllib.request

    url = f"{BASE}/api/v1/composite/macro-series?country=cn&indicator={indicator}&limit=60"
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            d = json.loads(r.read().decode())
    except Exception:
        return None
    points = d.get("points") or []
    if not points:
        return None
    year_pts = [p for p in points if str(p.get("date", "")).startswith(str(year))]
    if not year_pts:
        # 目标年度无数据：保留人工值，不覆盖（避免用别的年份数据污染切片）
        return None
    target = year_pts[-1]
    val = target.get("value")
    if val is None:
        return None
    dt = str(target.get("date", ""))[:7]
    # 单位：cn_10y 收益率带 %；usdcny 汇率为点值不带 %
    if indicator == "cn_10y":
        text = f"{val:.2f}%"
    else:
        text = f"{val:.2f}"
    return {
        indicator: {
            "value": text,
            "key": indicator,
            "source": f"cn_macro_monthly {dt}",
        }
    }


def _mof_fiscal(year: int) -> dict[str, dict[str, Any]]:
    """B 类：从 crawl_mof_fiscal.py 落盘的 mof_fiscal_<year>.json 读财政部年度收支。

    返回 key → {value, key, source}；无数据文件时返回空 dict（不覆盖人工值）。
    金额单位：亿元 → 万亿（保留 2 位）；同比为官方口径百分数。
    """
    path = os.path.join(DATA_DIR, f"mof_fiscal_{year}.json")
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            d = json.load(fh)
    except Exception:
        return {}

    out: dict[str, dict[str, Any]] = {}
    src = f"财政部官网 {year} 年度收支"

    def yoy_text(v: float | None) -> str:
        if v is None:
            return ""
        return f"，{'+' if v > 0 else ''}{v:.1f}%"

    def wanyi(v: float | None) -> str:
        return f"{v / 10000:.2f} 万亿" if v is not None else "—"

    rev = d.get("general_revenue")
    if rev:
        out["fiscal_revenue"] = {
            "value": f"{wanyi(rev)}（{year}{yoy_text(d.get('general_revenue_yoy'))}）",
            "key": "fiscal_revenue",
            "source": src,
        }
    tax = d.get("tax_revenue")
    if tax:
        out["fiscal_tax"] = {
            "value": f"{wanyi(tax)}（{year}{yoy_text(d.get('tax_revenue_yoy'))}）",
            "key": "fiscal_tax",
            "source": src,
        }
    exp = d.get("general_expense")
    if exp:
        out["fiscal_expense"] = {
            "value": f"{wanyi(exp)}（{year}{yoy_text(d.get('general_expense_yoy'))}）",
            "key": "fiscal_expense",
            "source": src,
        }
    land = d.get("land_sale")
    if land:
        out["land_sale"] = {
            "value": f"{wanyi(land)}（{year}{yoy_text(d.get('land_sale_yoy'))}）",
            "key": "land_sale",
            "source": src,
        }
    return out


def _annual_macro(year: int) -> dict[str, dict[str, Any]]:
    """B 类：从 crawl_annual_macro.py 落盘的 annual_macro_<year>.json 读外储/顺差/保费。

    返回 key → {value, key, source}；无数据文件或字段缺失时返回空 dict。
    """
    path = os.path.join(DATA_DIR, f"annual_macro_{year}.json")
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            d = json.load(fh)
    except Exception:
        return {}

    out: dict[str, dict[str, Any]] = {}
    src = "官方年度数据（外管局/海关/金融监管总局）"

    fx = d.get("fx_reserve_usd")
    if fx:
        out["fx_reserve"] = {
            "value": f"{fx / 10000:.2f} 万亿美元（{year} 末）",
            "key": "fx_reserve",
            "source": src,
        }
    surplus = d.get("trade_surplus_wy")
    if surplus:
        out["trade_surplus"] = {
            "value": f"{surplus:.2f} 万亿（{year}）",
            "key": "trade_surplus",
            "source": src,
        }
    prem = d.get("insurance_premium_wy")
    if prem:
        yoy = d.get("insurance_premium_yoy_pct")
        yoy_txt = f"，+{yoy:.1f}%" if yoy and yoy > 0 else (f"，{yoy:.1f}%" if yoy is not None else "")
        out["insurance_premium"] = {
            "value": f"{prem:.1f} 万亿（{year}{yoy_txt}）",
            "key": "insurance_premium",
            "source": src,
        }
    return out


def _insurance_assets(year: int) -> dict[str, dict[str, Any]]:
    """B 类：从 crawl_insurance_assets.py 落盘的 insurance_assets_<year>.json 读险资配置。

    返回 key → {value, key, source}；无数据文件或字段缺失时返回空 dict。
    """
    path = os.path.join(DATA_DIR, f"insurance_assets_{year}.json")
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            d = json.load(fh)
    except Exception:
        return {}

    out: dict[str, dict[str, Any]] = {}
    src = "金融监管总局（经济日报转载）"

    bal = d.get("asset_balance_wy")
    if bal:
        yoy = d.get("asset_balance_yoy_pct")
        yoy_txt = f"，+{yoy:.1f}%" if yoy and yoy > 0 else (f"，{yoy:.1f}%" if yoy is not None else "")
        out["insurance_balance"] = {
            "value": f"{bal:.1f} 万亿（{year} 末{yoy_txt}）",
            "key": "insurance_balance",
            "source": src,
        }
    bond = d.get("bond_wy")
    bond_pct = d.get("bond_pct")
    if bond and bond_pct:
        out["insurance_bond"] = {
            "value": f"{bond_pct:.1f}%（约 {bond:.1f} 万亿）",
            "key": "insurance_bond",
            "source": src,
        }
    eq = d.get("equity_fund_wy")
    eq_pct = d.get("equity_fund_pct")
    if eq and eq_pct:
        out["insurance_equity"] = {
            "value": f"{eq_pct:.1f}%（约 {eq:.1f} 万亿）",
            "key": "insurance_equity",
            "source": src,
        }
    return out


# label 子串 → (key, 取值器)
LABEL_MAP: list[tuple[str, str, Any]] = [
    ("M2（广义货币）", "m2_balance", _tushare_m),
    ("M1", "m1_balance", _tushare_m),
    ("M0", "m0_balance", _tushare_m),
    ("社融存量", "sf_stock", _tushare_sf),
    ("社融增量", "sf_inc", _tushare_sf),
    ("经济总量 GDP", "gdp", _tushare_gdp),
    ("10 年期收益率", "cn_10y", lambda y: _cn_macro("cn_10y", y)),
    ("人民币汇率", "usdcny", lambda y: _cn_macro("usdcny", y)),
    # B 类：财政部官网年度收支（mof_fiscal_<year>.json，crawl_mof_fiscal.py 生成）
    ("一般公共预算收入", "fiscal_revenue", _mof_fiscal),
    ("税收收入", "fiscal_tax", _mof_fiscal),
    ("一般公共预算支出", "fiscal_expense", _mof_fiscal),
    ("土地出让收入", "land_sale", _mof_fiscal),
    # B 类：外储/顺差/保费（annual_macro_<year>.json，crawl_annual_macro.py 生成）
    ("外汇储备", "fx_reserve", _annual_macro),
    ("货物贸易顺差", "trade_surplus", _annual_macro),
    ("原保险保费收入", "insurance_premium", _annual_macro),
    # B 类：险资配置（insurance_assets_<year>.json，crawl_insurance_assets.py 生成）
    ("资金运用余额", "insurance_balance", _insurance_assets),
    ("债券配置", "insurance_bond", _insurance_assets),
    ("股票 + 基金配置", "insurance_equity", _insurance_assets),
]


def _match_label(label: str) -> tuple[str, Any] | None:
    for sub, key, fetcher in LABEL_MAP:
        if sub in label:
            return key, fetcher
    return None


def _available_years() -> list[int]:
    years: list[int] = []
    for fn in os.listdir(DATA_DIR):
        if fn.endswith(".json") and fn[:-5].isdigit():
            years.append(int(fn[:-5]))
    return sorted(years)


def _load_slice(year: int) -> dict[str, Any] | None:
    path = os.path.join(DATA_DIR, f"{year}.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def build(target_year: int, force: bool = False) -> dict[str, Any]:
    years = _available_years()
    if not years:
        raise RuntimeError("无可用模板切片（data/economy_flow/<year>.json 缺失）")
    existing = _load_slice(target_year)
    if existing is not None and not force:
        return {
            "skipped": True,
            "year": target_year,
            "reason": f"{target_year}.json 已存在（历史定稿），未覆盖；需 --force",
        }

    # 模板 = 目标年份（force 时）或最新年份
    template_year = target_year if existing is not None else years[-1]
    template = existing or _load_slice(template_year)
    if template is None:
        raise RuntimeError(f"模板切片缺失 {template_year}")

    payload = json.loads(json.dumps(template))  # deep copy
    payload.setdefault("meta", {})["year"] = target_year
    payload["meta"]["yearLabel"] = f"{target_year} 年度 / {target_year} 年末"
    payload["meta"]["autoUpdatedAt"] = datetime.now().isoformat(timespec="seconds")
    # 注意：B/C/D 人工字段的 label/value 保持模板原样（含模板年份），
    # 由人工修订时统一改年份——自动替换会把旧年数据标成新年（造假），禁止。

    updated: list[dict[str, Any]] = []
    kept = 0
    for node in payload.get("nodes", []):
        for stat in node.get("stats", []):
            label = stat.get("label", "")
            hit = _match_label(label)
            if not hit:
                kept += 1
                continue
            key, fetcher = hit
            try:
                fetched = fetcher(target_year)
            except Exception as exc:  # noqa: BLE001
                print(f"  [warn] {node['id']}/{label} 拉取失败: {exc}", file=sys.stderr)
                kept += 1
                continue
            if not isinstance(fetched, dict):
                kept += 1
                continue
            new_stat = fetched.get(key)
            if new_stat is None:
                kept += 1
                continue
            # 自动更新成功：value 用新值；label 中的模板年份同步替换（如「2025 末」→「2026 末」）
            tpl_str = str(template_year)
            if tpl_str in stat.get("label", "") and tpl_str != str(target_year):
                stat["label"] = stat["label"].replace(tpl_str, str(target_year))
            stat["value"] = new_stat["value"]
            stat["key"] = new_stat["key"]
            stat["source"] = new_stat["source"]
            updated.append({"node": node["id"], "label": label, "value": new_stat["value"]})

    os.makedirs(DATA_DIR, exist_ok=True)
    out_path = os.path.join(DATA_DIR, f"{target_year}.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)

    return {
        "skipped": False,
        "year": target_year,
        "template": template_year,
        "updated": updated,
        "updatedCount": len(updated),
        "keptManualCount": kept,
        "outPath": out_path,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 economy-flow 年度切片（A 类自动）")
    ap.add_argument("year", type=int, help="目标年度，如 2026")
    ap.add_argument("--force", action="store_true", help="已存在时强制重生成")
    args = ap.parse_args()
    result = build(args.year, force=args.force)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
