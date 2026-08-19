"""/api/v1/composite/fund-overlap — 多基金持仓穿透分析。

输入：多只基金代码（逗号分隔）
输出：
  funds          每只基金的基本信息 + 持仓摘要
  merged         底层持仓合并去重（按总暴露降序）
  overlap        重合度分析（哪些个股被多只基金持有）
  concentration  集中度指标（Top N 占比）
  warnings       风险提示（重复暴露 / 集中度过高 / 数据缺失）

用途：解决"持有 10+ 只基金但不知道底层到底买了什么"的碎片化问题。

设计：
  - 并发拉所有基金的 portfolio，与 fund-dossier 共用 fetch_json + 去重
  - 单基金超时 15s 后降级跳过，不阻塞整体
  - 股票名称通过 stock_basic 缓存补全（24h TTL）
"""

from __future__ import annotations

import asyncio
import functools
import time
from collections import Counter, defaultdict
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ._fetchers import fetch_json
from .fund_dossier import _guess_ts_codes as _guess_fund_codes

router = APIRouter()

# 单只基金 portfolio 拉取超时（秒）
PORTFOLIO_TIMEOUT = 15.0


# ─── 基金解析 ──────────────────────────────────────────────────────────────

async def _resolve_fund(code: str) -> dict[str, Any]:
    """解析单只基金代码 → ts_code。返回 {ts_code, matched_via} 或 {error}。"""
    code = (code or "").strip()
    if not code:
        return {"error": "empty_code"}
    if "." in code:
        return {"code": code, "ts_code": code.upper(), "matched_via": "explicit"}
    candidates = _guess_fund_codes(code)
    if not candidates:
        return {"error": "bad_code", "code": code}
    for cand in candidates:
        data = await fetch_json("/api/v1/tushare/fund/nav",
                                {"ts_code": cand, "limit": 1})
        items = (data or {}).get("items") or []
        if items:
            return {"code": code, "ts_code": cand, "matched_via": "nav_probe",
                    "fund_name": items[0].get("name", ""),
                    "latest_nav": items[0].get("unit_nav"),
                    "nav_date": items[0].get("nav_date")}
    return {"error": "not_found", "code": code,
            "detail": f"code={code} 在 fund/nav 里查不到，尝试过 {candidates}"}



# ─── ETF 联接穿透 ──────────────────────────────────────────────────────────

# ETF 联接基金 → 目标 ETF 映射：通过查询 etf/basic 按指数代码匹配
# 缓存 24h，避免重复调用
_etf_index_cache: dict[str, str] = {}  # index_code → etf_ts_code
_etf_cache_ts: float = 0.0
_ETF_CACHE_TTL = 86400


async def _get_etf_by_index(index_code: str) -> str | None:
    """根据指数代码找到对应的 ETF ts_code（优先取规模最大的）。"""
    global _etf_index_cache, _etf_cache_ts
    now = time.time()
    if _etf_cache_ts and (now - _etf_cache_ts) < _ETF_CACHE_TTL and index_code in _etf_index_cache:
        return _etf_index_cache[index_code]

    try:
        data = await fetch_json("/api/v1/tushare/etf/basic", {"index_code": index_code})
        items = (data or {}).get("items") or []
        # 优先取 L（上市）的，再按规模或默认取第一个
        listed = [it for it in items if it.get("list_status") == "L"]
        if listed:
            ts = listed[0].get("ts_code", "")
            _etf_index_cache[index_code] = ts
            _etf_cache_ts = now
            return ts
    except Exception:
        pass
    return None



# 已知 ETF 联接 → 目标 ETF 硬编码映射（Tushare fund_basic 在 HTTP 工作线程中偶发不可用时的兜底）
_KNOWN_FEEDER_MAP: dict[str, str] = {
    # 国泰系
    "012729.OF": "516010.SH",  # 国泰中证动漫游戏ETF联接 → 国泰中证动漫游戏ETF
    "012620.OF": "159852.SZ",  # 嘉实中证软件服务ETF联接 → 嘉实中证软件服务ETF
    "007818.OF": "515880.SH",  # 国泰中证全指通信设备ETF联接 → 国泰通信设备ETF
    "007531.OF": "512000.SH",  # 华宝券商ETF联接 → 华宝券商ETF
    # 华安系
    "160424.OF": "159949.SZ",  # 华安创业板50ETF联接 → 华安创业板50ETF
    # 易方达系
    "011609.OF": "588080.SH",  # 易方达科创50联接 → 易方达科创50ETF
    "011608.OF": "588080.SH",  # 易方达科创50联接A → 同上
    "022913.OF": "510310.SH",  # 易方达沪深300增强 → 易方达沪深300ETF
    "013309.OF": "513010.SH",  # 易方达恒生科技ETF联接 → 易方达恒生科技ETF
}

async def _resolve_etf_feeder(ts_code: str, fund_name: str = "") -> str | None:
    """如果基金是 ETF 联接基金，返回目标 ETF 的 ts_code。否则返回 None。"""
    # 0) 优先查硬编码映射
    if ts_code in _KNOWN_FEEDER_MAP:
        return _KNOWN_FEEDER_MAP[ts_code]
    # 1) 先看 portfolio 是否直接持有 ETF
    try:
        pf = await asyncio.wait_for(
            fetch_json("/api/v1/tushare/fund/portfolio", {"ts_code": ts_code, "limit": 5}),
            timeout=10.0,
        )
        items = (pf or {}).get("items") or []
        for it in items:
            sym = it.get("symbol", "")
            if (sym.endswith(".SH") or sym.endswith(".SZ")) and (it.get("stk_mkv_ratio") or 0) > 10:
                return sym  # 直接持有 ETF 份额
    except Exception:
        pass

    # 2) 从基金名称提取 ETF 关键词
    name = fund_name or ts_code
    # 如果 fund_name 为空，尝试从 fund/basic 拿（直接调 tushare_client_pool）
    if not fund_name:
        try:
            from clients.tushare_client_pool import call as tscall
            df = tscall('fund_basic', ts_code=ts_code, ttl=3600)
            names = df['name'].tolist() if hasattr(df, 'name') else []
            if names:
                name = str(names[0])
        except Exception:
            pass
    if "ETF联接" in name or "ETF 联接" in name:
        # 尝试从名称推断 ETF
        keywords = name.replace("ETF联接", "ETF").replace("ETF 联接", "ETF")
        # 查询 etf/basic 搜索
        try:
            data = await fetch_json("/api/v1/tushare/etf/basic", {"ts_code": ""})
            items = (data or {}).get("items") or []
            # 去掉 "ETF联接C/A" 后缀后找匹配的 ETF 名称
            base = name.split("ETF联接")[0].strip()
            for it in items:
                etf_name = it.get("extname", "") or it.get("csname", "") or ""
                etf_full = it.get("cname", "") or ""
                if base and (base in etf_name or base in etf_full or base in keywords):
                    return it.get("ts_code", "")
            # 宽松匹配：名称关键词交集
            if base:
                base_parts = set(base)
                for it in items:
                    etf_name = it.get("extname", "") or it.get("csname", "") or ""
                    if len(base_parts & set(etf_name)) >= 3:
                        return it.get("ts_code", "")
        except Exception:
            pass

    return None


async def _fetch_fund_portfolio_deep(ts_code: str, fund_name: str = "") -> dict[str, Any]:
    """拉基金持仓，支持 ETF 联接穿透：如果基金是联接基金，钻取到底层 ETF 的个股持仓。

    返回：
      {ts_code, report_period, holdings: [...], penetrated: bool, target_etf: str|None}
    """
    # Step 1: 直接拉本级持仓
    pf = await _fetch_fund_portfolio(ts_code)

    if "error" not in pf:
        # 检查持仓中是否有 ETF 份额（占比很大的 .SH/.SZ）
        etf_holdings = [
            h for h in pf.get("holdings", [])
            if h["symbol"].endswith((".SH", ".SZ")) and h["ratio_pct"] > 10
        ]
        if etf_holdings:
            # 穿透 ETF
            etf_code = etf_holdings[0]["symbol"]
            feeder_ratio = etf_holdings[0]["ratio_pct"] / 100.0
            etf_pf = await _fetch_fund_portfolio(etf_code)
            if "error" not in etf_pf:
                # 将 ETF 的底层持仓按 feeder 比例折算
                scaled = []
                for h in etf_pf.get("holdings", []):
                    scaled.append({
                        "symbol": h["symbol"],
                        "mkv": h.get("mkv"),
                        "ratio_pct": round(h["ratio_pct"] * feeder_ratio, 2),
                    })
                return {
                    "ts_code": ts_code,
                    "report_period": etf_pf.get("report_period"),
                    "ann_date": etf_pf.get("ann_date"),
                    "holdings_count": len(scaled),
                    "holdings": scaled,
                    "penetrated": True,
                    "target_etf": etf_code,
                }

    # Step 2: portfolio 为空 → 尝试识别 ETF 联接
    target_etf = await _resolve_etf_feeder(ts_code, fund_name)
    if target_etf:
        etf_pf = await _fetch_fund_portfolio(target_etf)
        if "error" not in etf_pf:
            return {
                "ts_code": ts_code,
                "report_period": etf_pf.get("report_period"),
                "ann_date": etf_pf.get("ann_date"),
                "holdings_count": etf_pf.get("holdings_count", 0),
                "holdings": etf_pf.get("holdings", []),
                "penetrated": True,
                "target_etf": target_etf,
            }

    return pf


async def _fetch_fund_portfolio(ts_code: str) -> dict[str, Any]:
    """拉单只基金最新一期持仓。成功返回 {ts_code, report_period, holdings: [...]}，
    失败返回 {ts_code, error: ...}。"""
    try:
        data = await asyncio.wait_for(
            fetch_json("/api/v1/tushare/fund/portfolio",
                       {"ts_code": ts_code, "limit": 15}),
            timeout=PORTFOLIO_TIMEOUT,
        )
    except asyncio.TimeoutError:
        return {"ts_code": ts_code, "error": "timeout",
                "detail": f"拉取超时 ({PORTFOLIO_TIMEOUT}s)"}
    except Exception as e:
        return {"ts_code": ts_code, "error": "fetch_failed",
                "detail": str(e)[:200]}

    items = (data or {}).get("items") or []
    if not items:
        return {"ts_code": ts_code, "error": "no_portfolio",
                "detail": "无持仓数据（纯 ETF / 货币基金 / QDII 通常无此数据）"}

    # 同一期按 stk_mkv_ratio 降序
    end_date = items[0].get("end_date")
    same_period = [it for it in items if it.get("end_date") == end_date]
    same_period.sort(key=lambda x: -(x.get("stk_mkv_ratio") or 0))

    holdings = [
        {
            "symbol": it.get("symbol"),
            "mkv": it.get("mkv"),
            "ratio_pct": round((it.get("stk_mkv_ratio") or 0), 2),
        }
        for it in same_period[:15]
    ]
    return {
        "ts_code": ts_code,
        "report_period": end_date,
        "ann_date": items[0].get("ann_date"),
        "holdings_count": len(holdings),
        "holdings": holdings,
    }


# ─── 股票名称补全 ──────────────────────────────────────────────────────────

_name_cache: dict[str, str] | None = None
_name_cache_ts: float = 0.0
_NAME_CACHE_TTL = 3600  # 1 小时


async def _get_stock_names(symbols: list[str]) -> dict[str, str]:
    """批量获取股票名称——stock_basic 一次全量 + 并发 fallback。"""
    global _name_cache, _name_cache_ts
    now = time.time()

    if _name_cache is None or (now - _name_cache_ts) > _NAME_CACHE_TTL:
        _name_cache = {}
        _name_cache_ts = now

    missing = [s for s in symbols if s not in _name_cache]
    if not missing:
        return {s: _name_cache.get(s, s) for s in symbols}

    # 1) stock_basic 全量拉取（带 TTL 缓存，24h 内只拉一次）
    if _name_cache_ts == now and len(_name_cache) < 100:
        try:
            data = await fetch_json(
                "/api/v1/tushare/stock/basic",
                {"list_status": "L", "fields": "ts_code,name"},
            )
            items = (data or {}).get("items") or []
            for it in items:
                _name_cache[it.get("ts_code", "")] = it.get("name", "")
        except Exception:
            pass

    # 2) 仍未命中的，并发 8 路查 daily
    still_missing = [s for s in missing if s not in _name_cache]
    if still_missing:
        sem = asyncio.Semaphore(8)

        async def _fetch_one(sym: str):
            async with sem:
                try:
                    data = await fetch_json(
                        "/api/v1/tushare/stock/quote/daily",
                        {"ts_code": sym, "limit": 1},
                    )
                    items = (data or {}).get("items") or []
                    if items:
                        _name_cache[sym] = items[0].get("name", "")
                except Exception:
                    pass

        await asyncio.gather(*[_fetch_one(s) for s in still_missing])

    return {s: _name_cache.get(s, s) for s in symbols}


# ─── 行业分类 ──────────────────────────────────────────────────────────────

async def _get_sectors(symbols: list[str]) -> dict[str, str]:
    """获取股票所属申万一级行业（走 stock_daily_basic 的 industry 字段）。"""
    result: dict[str, str] = {}
    for s in symbols:
        try:
            data = await fetch_json(
                "/api/v1/tushare/stock/aux/daily-basic",
                {"ts_code": s, "limit": 1},
            )
            items = (data or {}).get("items") or []
            if items:
                # 尝试从 daily_basic 或 fina/indicator 拿 industry
                result[s] = items[0].get("industry", "") or ""
        except Exception:
            pass
    return result


# ─── 主端点 ────────────────────────────────────────────────────────────────

@router.get("/fund-overlap")
async def fund_overlap(
    codes: str = Query(..., description="逗号分隔的基金代码，如 001595,001302,014156"),
):
    """多基金持仓穿透分析。

    示例：
      GET /api/v1/composite/fund-overlap?codes=001595,001302,014156,011609
    """
    t0 = time.time()
    raw_codes = [c.strip() for c in codes.split(",") if c.strip()]
    if not raw_codes:
        return JSONResponse(status_code=400, content={"error": "no_codes"})
    if len(raw_codes) > 30:
        return JSONResponse(status_code=400,
                            content={"error": "too_many_codes",
                                     "detail": f"最多 30 只，收到 {len(raw_codes)}"})

    # 1. 解析所有基金代码
    resolutions = await asyncio.gather(*[_resolve_fund(c) for c in raw_codes])
    valid_funds = [r for r in resolutions if "ts_code" in r]
    failed_codes = [r for r in resolutions if "error" in r]

    if not valid_funds:
        return {
            "error": "no_valid_funds",
            "failed_codes": failed_codes,
        }

    # 2. 并发拉所有基金持仓
    portfolio_tasks = [
        _fetch_fund_portfolio_deep(f["ts_code"], f.get("fund_name", "")) for f in valid_funds
    ]
    portfolios = await asyncio.gather(*portfolio_tasks)

    # 3. 合并持仓
    # merged[ symbol ] = { total_ratio, fund_count, funds: [{fund_ts_code, ratio, mkv}] }
    merged: dict[str, dict] = defaultdict(
        lambda: {"total_ratio": 0.0, "fund_count": 0, "funds": []}
    )
    funds_output: list[dict] = []

    for fund, pf in zip(valid_funds, portfolios):
        fund_entry = {
            "code": fund.get("code", ""),
            "ts_code": fund.get("ts_code", ""),
            "fund_name": fund.get("fund_name", ""),
            "nav": fund.get("latest_nav"),
            "nav_date": fund.get("nav_date"),
        }
        if pf.get("penetrated"):
            fund_entry["penetrated"] = True
            fund_entry["target_etf"] = pf.get("target_etf")
        if "error" in pf:
            fund_entry["portfolio_error"] = pf["error"]
            fund_entry["portfolio_detail"] = pf.get("detail", "")
        else:
            fund_entry["report_period"] = pf.get("report_period")
            fund_entry["holdings_count"] = pf.get("holdings_count", 0)
            for h in pf.get("holdings", []):
                sym = h["symbol"]
                if not sym:
                    continue
                merged[sym]["total_ratio"] += h["ratio_pct"]
                merged[sym]["fund_count"] += 1
                merged[sym]["funds"].append({
                    "fund_ts_code": pf["ts_code"],
                    "fund_code": fund.get("code", ""),
                    "fund_name": fund.get("fund_name", ""),
                    "ratio_pct": h["ratio_pct"],
                    "mkv": h["mkv"],
                })
        funds_output.append(fund_entry)

    if not merged:
        return {
            "funds": funds_output,
            "merged": [],
            "overlap": [],
            "warnings": ["所有基金均无可解析的 A 股持仓（可能为 QDII/ETF/货币基金）"],
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
            "latency_ms": round((time.time() - t0) * 1000, 1),
        }

    # 4. 获取股票名称
    all_symbols = list(merged.keys())
    names = await _get_stock_names(all_symbols)

    # 5. 获取行业分类
    sectors = await _get_sectors(all_symbols)

    # 6. 构建输出
    # merged_holdings 按 total_ratio 降序
    sorted_holdings = sorted(merged.items(), key=lambda x: -x[1]["total_ratio"])
    merged_output = []
    overlap_output = []
    total_ratio_sum = sum(v["total_ratio"] for _, v in sorted_holdings)

    sector_dist: dict[str, float] = defaultdict(float)

    for sym, info in sorted_holdings:
        name = names.get(sym, sym)
        sec = sectors.get(sym, "")
        if sec:
            sector_dist[sec] += info["total_ratio"]

        entry = {
            "symbol": sym,
            "name": name,
            "sector": sec,
            "total_ratio_pct": round(info["total_ratio"], 2),
            "pct_of_all_holdings": round(info["total_ratio"] / total_ratio_sum * 100, 1) if total_ratio_sum > 0 else 0,
            "fund_count": info["fund_count"],
            "funds": info["funds"],
        }
        merged_output.append(entry)

        # 被 ≥2 只基金持有 → 记入重合
        if info["fund_count"] >= 2:
            overlap_output.append({
                "symbol": sym,
                "name": name,
                "total_ratio_pct": round(info["total_ratio"], 2),
                "fund_count": info["fund_count"],
                "fund_names": [f["fund_name"] or f["fund_ts_code"] for f in info["funds"]],
            })

    # 7. 集中度
    top3_ratio = sum(h["total_ratio_pct"] for h in merged_output[:3])
    top5_ratio = sum(h["total_ratio_pct"] for h in merged_output[:5])
    top10_ratio = sum(h["total_ratio_pct"] for h in merged_output[:10])

    # 8. 行业分布 Top 5
    sector_top = sorted(sector_dist.items(), key=lambda x: -x[1])[:10]
    sector_output = [
        {"sector": s, "total_ratio_pct": round(r, 2),
         "pct_of_all": round(r / total_ratio_sum * 100, 1) if total_ratio_sum > 0 else 0}
        for s, r in sector_top
    ]

    # 9. 告警
    warnings: list[str] = []
    if failed_codes:
        warnings.append(f"{len(failed_codes)} 只基金代码解析失败")
    no_data_funds = [f for f in funds_output if "portfolio_error" in f]
    if no_data_funds:
        warnings.append(
            f"{len(no_data_funds)} 只基金无持仓数据（{', '.join(f['code'] for f in no_data_funds)}）"
        )
    if top3_ratio > 30:
        warnings.append(f"前 3 大个股占总持仓权重 {round(top3_ratio, 1)}%，集中度偏高")
    overlap_count = len(overlap_output)
    if overlap_count > 5:
        warnings.append(f"{overlap_count} 只个股被 ≥2 只基金同时持有，存在重复暴露")

    return {
        "funds": funds_output,
        "funds_total": len(valid_funds),
        "funds_with_portfolio": sum(1 for f in funds_output if "portfolio_error" not in f),
        "merged_holdings": merged_output,
        "merged_count": len(merged_output),
        "overlap": overlap_output,
        "overlap_count": len(overlap_output),
        "sector_distribution": sector_output,
        "concentration": {
            "top3_ratio_pct": round(top3_ratio, 2),
            "top5_ratio_pct": round(top5_ratio, 2),
            "top10_ratio_pct": round(top10_ratio, 2),
            "total_holdings_ratio_pct": round(total_ratio_sum, 2),
        },
        "warnings": warnings,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "latency_ms": round((time.time() - t0) * 1000, 1),
    }
