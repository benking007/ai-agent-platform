#!/usr/bin/env python3
"""Portfolio Tracker - 收盘简报脚本.

Flow:
  1. Trading-day check via fin-data trade-cal (skip weekends/holidays).
  2. Pull market indices (上证/深证/创业板/中证500) close.
  3. Pull HK holdings (00700, 02722) close + 兴业银锡 000426 close + PE-TTM.
  4. Pull fund NAV (014156/001302/016665/021277) latest.
  5. Pull HKGGT south-bound top10 + check if any holding made the list.
  6. Pull 兴业银锡 龙虎榜 if listed.
  7. Compute trigger flags (gold zones / 001302 ladder / PE bands).
  8. Build structured prompt → LLM → <= 800 字 brief with 三色 flag per holding.
  9. Persist to reports/{date}-closing.md + email + optional graceful failover.

Designed to be idempotent + safe to retry. Prints progress for cron logs.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: I001
    capital_flow_market_today,  # noqa: E402
    a_realtime_quote,
    call_llm,
    capital_flow_concept_today,
    capital_flow_for_holdings,
    capital_flow_north_south,
    capital_flow_sector_today,
    em_slist_sectors,
    estimate_fund_nav_today,
    hk_fundamental_fallback,
    hk_pe_ttm,
    hk_realtime_quote,
    project_root,
    query_fin_data,
    send_mail,
    ths_hot_stocks_today,
    yyyy_mm_dd,
    yyyymmdd,
)

MAIL_TO = "ben.wangzj@gmail.com"
PROMPT_MAX_DOSSIER_CHARS = 6000

# Indices to fetch (Tushare daily 代码) — Tushare daily 16:00-18:00 才落库
INDICES = {
    "上证": "000001.SH",
    "深证": "399001.SZ",
    "创业板": "399006.SZ",
    "中证500": "000905.SH",
}

# 同上但用于实时接口（腾讯 qt.gtimg.cn 风格），15:30 cron 时大盘 daily 尚未同步，
# 必须走 realtime 才能拿到当日真实收盘。
INDICES_REALTIME = {
    "上证": "sh000001",
    "深证": "sz399001",
    "创业板": "sz399006",
    "中证500": "sh000905",
}

# Triggers
GOLD_COST_USD = 4350.0
GOLD_ADD_USD = 4000.0
GOLD_REDUCE_USD = 3700.0

NAV_001302_LADDER = [
    ("减仓 1/3", 2.55),
    ("再减 1/3", 2.69),
    ("清剩余", 2.85),
]

# PE-TTM bands (上轨/下轨 - per theses.md)
TENCENT_PE_LOW = 12.0  # 论点偏离 trigger
TENCENT_PE_HIGH = 22.0  # 估值偏高警示
XYYX_PE_LOW = 15.0
XYYX_PE_HIGH = 28.0

HK_HOLDINGS = [
    ("00700.HK", "腾讯控股"),
    ("02722.HK", "重庆机电"),
]
FUNDS = [
    ("014156.OF", "中证500增强"),
    ("001302.OF", "前海开源金银珠宝"),
    ("016665.OF", "天弘高端制造"),
    ("021277.OF", "广发全球精选"),
]


# ---- Trading-day check (reused style from morning_brief) ----
def is_trading_day(date_str_yyyymmdd: str) -> tuple[bool, dict]:
    try:
        payload = query_fin_data(
            "/api/v1/tushare/stock/trade-cal",
            {"start_date": date_str_yyyymmdd, "end_date": date_str_yyyymmdd},
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[trade-cal] ERROR: {exc} — assuming trading day")
        return True, {"error": str(exc)}
    items = payload.get("items") or []
    if not items:
        print(f"[trade-cal] empty items for {date_str_yyyymmdd} — assuming trading day")
        return True, payload
    return bool(items[0].get("is_open")), payload


def trim_dossier(d: dict | list, max_chars: int = PROMPT_MAX_DOSSIER_CHARS) -> str:
    s = json.dumps(d, ensure_ascii=False, indent=2)
    if len(s) > max_chars:
        s = s[:max_chars] + "\n... [truncated]"
    return s


# ---- Data fetchers (each guarded; never crash) ----
def fetch_index_close(today_yyyymmdd: str) -> dict:
    """Fetch latest close for each tracked index.

    2026-06-10 修正：优先用 /api/v1/realtime/quotes（腾讯 qt.gtimg.cn），15:30
    cron 跑时 Tushare daily 还没同步进库（一般 16:00-18:00 才更新），用 daily 会
    把 T-1 数据当成"今日收盘"播报，结论会写反。realtime 失败时再回退到 daily。
    """
    result: dict = {}

    # ---- 1) Realtime path (preferred) ----
    rt_symbols = ",".join(INDICES_REALTIME.values())
    try:
        payload = query_fin_data("/api/v1/realtime/quotes", {"symbols": rt_symbols})
        items = payload.get("items") or []
        by_symbol = {it.get("symbol"): it for it in items if isinstance(it, dict)}
        for label, sym in INDICES_REALTIME.items():
            it = by_symbol.get(sym)
            if it and isinstance(it.get("last"), (int, float)):
                result[label] = {
                    "ts_code": INDICES[label],
                    "trade_date": today_yyyymmdd,
                    "close": it.get("last"),
                    "pct_chg": it.get("change_percent"),
                    "vol": it.get("volume"),
                    "_source": "realtime/quotes",
                    "_time": it.get("time"),
                }
    except Exception as exc:  # noqa: BLE001
        # 全部失败则下面 daily 兜底；不报错
        result["_realtime_error"] = str(exc)

    # ---- 2) Daily fallback for any label still missing ----
    missing = [lbl for lbl in INDICES if lbl not in result]
    if missing:
        end = today_yyyymmdd
        yr, mo, dy = int(end[:4]), int(end[4:6]), int(end[6:8])
        start_dt = time.strftime(
            "%Y%m%d",
            time.gmtime(time.mktime((yr, mo, dy, 0, 0, 0, 0, 0, 0)) - 10 * 86400),
        )
        for label in missing:
            code = INDICES[label]
            try:
                payload = query_fin_data(
                    "/api/v1/tushare/index/quote/daily",
                    {"ts_code": code, "start_date": start_dt, "end_date": end},
                )
                items = payload.get("items") or []
                if items:
                    latest = items[0]
                    result[label] = {
                        "ts_code": code,
                        "trade_date": latest.get("trade_date"),
                        "close": latest.get("close"),
                        "pct_chg": latest.get("pct_chg"),
                        "vol": latest.get("vol"),
                        "_source": "tushare/daily",
                    }
                else:
                    result[label] = {"error": "empty items", "_source": "tushare/daily"}
            except Exception as exc:  # noqa: BLE001
                result[label] = {"error": str(exc), "_source": "tushare/daily"}

    return result


def fetch_hk_dossiers() -> dict:
    out: dict = {}
    for code, name in HK_HOLDINGS:
        bare = code.split(".")[0]
        try:
            out[code] = query_fin_data(
                "/api/v1/composite/hk-stock-dossier", {"code": bare, "preset": "basic"}
            )
            out[code]["_label"] = name
        except Exception as exc:  # noqa: BLE001
            out[code] = {"error": str(exc), "_label": name}
        # 若 fundamentals 缺失或没有 eps_ttm，调 fallback 补强
        fund = (out[code] or {}).get("fundamentals") or {}
        needs_fallback = (
            not isinstance(fund, dict)
            or fund.get("error") == "no_fundamentals"
            or not fund.get("eps_ttm")
        )
        if needs_fallback:
            try:
                out[code]["fundamentals_fallback"] = hk_fundamental_fallback(code, name)
            except Exception as exc:  # noqa: BLE001
                out[code]["fundamentals_fallback"] = {"error": str(exc)}
        # 港股实时盘中价（2026-06-09 新增）：dossier 的 quote_5d 只有 T-1，
        # 收盘简报时 HK 仍在交易（≤16:00），必须用 realtime/quotes 拉当前价。
        try:
            rt = hk_realtime_quote(code)
        except Exception as exc:  # noqa: BLE001
            rt = {"error": f"hk_realtime_exception: {exc}"}
        out[code]["realtime"] = rt
        if isinstance(rt, dict) and isinstance(rt.get("last"), (int, float)):
            out[code]["price_for_display"] = float(rt["last"])
            out[code]["price_source"] = rt.get("source")
            out[code]["price_timestamp"] = rt.get("price_timestamp")
            out[code]["price_stale"] = bool(rt.get("_stale"))
            cp = rt.get("change_percent")
            if isinstance(cp, (int, float)):
                out[code]["change_percent_today"] = float(cp)
        else:
            # fallback：保留 dossier 的 T-1 daily 作为展示价
            q5d = (out[code] or {}).get("quote_5d") or {}
            items = q5d.get("items") if isinstance(q5d, dict) else None
            if items and isinstance(items[0], dict) and isinstance(items[0].get("close"), (int, float)):
                out[code]["price_for_display"] = float(items[0]["close"])
                out[code]["price_source"] = "daily_t-1_fallback"
                out[code]["price_timestamp"] = items[0].get("trade_date")
                out[code]["price_stale"] = True
                out[code]["change_percent_today"] = items[0].get("pct_change")
    return out


def fetch_xyyx(today_yyyymmdd: str) -> dict:
    """Fetch 兴业银锡 realtime + daily close + daily-basic (PE-TTM)."""
    ts = "000426.SZ"
    # 10-day window
    yr, mo, dy = int(today_yyyymmdd[:4]), int(today_yyyymmdd[4:6]), int(today_yyyymmdd[6:8])
    start_dt = time.strftime(
        "%Y%m%d", time.gmtime(time.mktime((yr, mo, dy, 0, 0, 0, 0, 0, 0)) - 10 * 86400)
    )
    result: dict = {"ts_code": ts, "name": "兴业银锡"}

    # 实时盘中价（2026-06-09 新增）：tushare daily 在 A 股收盘后约 18:00+ 才入库，
    # 17:00 跑收盘简报时 daily 还停在 T-1（6/8）。必须用 realtime/quotes 拿 6/9 当日实时。
    try:
        rt = a_realtime_quote(ts)
    except Exception as exc:  # noqa: BLE001
        rt = {"ts_code": ts, "error": f"a_realtime_exception: {exc}", "_stale": True}
    result["realtime"] = rt
    if isinstance(rt, dict) and isinstance(rt.get("last"), (int, float)) and not rt.get("_stale"):
        result["price_for_display"] = float(rt["last"])
        result["price_source"] = rt.get("source")
        result["price_timestamp"] = rt.get("price_timestamp")
        cp = rt.get("change_percent")
        if isinstance(cp, (int, float)):
            result["change_percent_today"] = float(cp)
        result["price_stale"] = False

    try:
        daily = query_fin_data(
            "/api/v1/tushare/stock/daily",
            {"ts_code": ts, "start_date": start_dt, "end_date": today_yyyymmdd},
        )
        items = daily.get("items") or []
        result["daily_latest"] = items[0] if items else None
    except Exception as exc:  # noqa: BLE001
        result["daily_error"] = str(exc)

    # 若 realtime 失败，退化为 daily T-1 close
    if "price_for_display" not in result:
        d_latest = result.get("daily_latest")
        if isinstance(d_latest, dict) and isinstance(d_latest.get("close"), (int, float)):
            result["price_for_display"] = float(d_latest["close"])
            result["price_source"] = "daily_t-1_fallback"
            result["price_timestamp"] = d_latest.get("trade_date")
            result["change_percent_today"] = d_latest.get("pct_chg")
            result["price_stale"] = True

    try:
        basic = query_fin_data(
            "/api/v1/tushare/stock/daily-basic",
            {"ts_code": ts, "start_date": start_dt, "end_date": today_yyyymmdd},
        )
        items = basic.get("items") or []
        result["basic_latest"] = items[0] if items else None
    except Exception as exc:  # noqa: BLE001
        result["basic_error"] = str(exc)
    # 龙虎榜
    try:
        top_list = query_fin_data(
            "/api/v1/tushare/flow/top-list",
            {"trade_date": today_yyyymmdd, "ts_code": ts},
        )
        result["top_list"] = top_list.get("items", [])
    except Exception as exc:  # noqa: BLE001
        result["top_list_error"] = str(exc)
    return result


def fetch_fund_navs() -> dict:
    """Fetch each fund's latest 5-day NAV via fund-dossier + today's two-layer
    NAV estimate (top10 + sector_proxy)."""
    out: dict = {}
    for code, name in FUNDS:
        bare = code.split(".")[0]
        try:
            d = query_fin_data(
                "/api/v1/composite/fund-dossier", {"code": bare, "preset": "basic"}
            )
            nav5 = d.get("nav_5d", {})
            entry = {
                "name": name,
                "latest_nav": nav5.get("latest_nav"),
                "latest_date": nav5.get("latest_date"),
                "items": (nav5.get("items") or [])[:5],
            }
        except Exception as exc:  # noqa: BLE001
            entry = {"name": name, "error": str(exc)}
        # Enhanced two-layer estimate for ALL funds (was previously 001302-only)
        try:
            est = estimate_fund_nav_today(code)
            entry["estimate_today"] = {
                "estimated_nav_today": est.get("estimated_nav_today"),
                "estimation_method": est.get("estimation_method"),
                "top10_count": est.get("top10_count"),
                "top10_resolved": est.get("top10_resolved"),
                "top10_source": est.get("top10_source"),
                "report_period": est.get("report_period"),
                "top10_coverage_pct": est.get("top10_coverage_pct"),
                "top10_weighted_pct": est.get("top10_weighted_pct"),
                "sector_mode": est.get("sector_mode"),
                "sector_source_used": est.get("sector_source_used"),
                "sector_weighted_pct": est.get("sector_weighted_pct"),
                "sector_contribution_pct": est.get("sector_contribution_pct"),
                "combined_pct": est.get("combined_pct"),
                "total_coverage_pct": est.get("total_coverage_pct"),
                "estimate_error": est.get("error"),
            }
        except Exception as exc:  # noqa: BLE001
            entry["estimate_today"] = {"estimate_error": str(exc)}
        out[code] = entry
    return out


def fetch_south_top10(today_yyyymmdd: str) -> dict:
    """Pull south-bound top10. Returns {items: [...], holdings_in_top10: [...]}."""
    try:
        payload = query_fin_data(
            "/api/v1/tushare/hk/ggt/top10", {"trade_date": today_yyyymmdd}
        )
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "holdings_in_top10": []}
    items = payload.get("items", [])
    holding_codes = {code for code, _ in HK_HOLDINGS}
    holdings_in_top10 = [
        i for i in items if i.get("ts_code") in holding_codes
    ]
    return {"count": len(items), "items": items[:20], "holdings_in_top10": holdings_in_top10}


def fetch_gold() -> dict:
    try:
        return query_fin_data("/api/v1/composite/commodity-dossier", {"type": "gold"})
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


# ---- 2026-06-09 新增：题材脉络 + 板块归属（a-stock-data 独家端点）----
def _extract_a_codes_from_fund(fund_dossier: dict, top_n: int = 5) -> list[str]:
    """从 fund-dossier.portfolio.items 抽取前 N 只 A 股代码（6 位 bare）。

    返回纯数字代码列表，跳过 .OF/.HK/美股代码（带 .O/.N）。
    """
    if not isinstance(fund_dossier, dict):
        return []
    portfolio = fund_dossier.get("portfolio") or {}
    items = portfolio.get("items") or []
    out: list[str] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        sym = it.get("symbol") or it.get("ts_code") or ""
        if not sym:
            continue
        up = str(sym).upper()
        # 仅保留 A 股（.SH / .SZ 或 6 位纯数字 0/3/6 开头）
        if up.endswith(".SH") or up.endswith(".SZ"):
            bare = up[:-3]
            if bare.isdigit() and len(bare) == 6:
                out.append(bare)
        elif sym.isdigit() and len(sym) == 6 and sym[0] in ("0", "3", "6"):
            out.append(sym)
        if len(out) >= top_n:
            break
    return out


def fetch_theme_attribution(funds: dict) -> dict:
    """题材脉络 + 板块归属（独家、零鉴权，a-stock-data 端点）。

    内容：
      1. 当日同花顺强势股 reason tags（~125 只）— 全市场题材脉络
      2. 持仓核心 A 股的板块归属对照（兴业银锡 000426 + 014156/001302 top5 重仓）
      3. 在强势股列表里匹配核心持仓，给出"今日是否上榜 + 题材标签"

    Returns:
        {
          "ths_hot": {date, count, top_tags_summary, ...},
          "hot_hits": [{code, name, reason_tags}],   # 持仓股今日上榜的
          "sectors_focus": {code: em_slist_sectors output},
        }
    """
    out: dict = {}

    # (1) 当日强势股
    hot = ths_hot_stocks_today()
    out["ths_hot"] = {
        "date": hot.get("date"),
        "count": hot.get("count"),
        "error": hot.get("error"),
    }
    hot_stocks = hot.get("stocks") or []

    # (2) 在强势股里匹配核心持仓
    focus_codes: list[str] = ["000426"]
    # 014156 / 001302 top5（A 股）
    for fcode in ("014156.OF", "001302.OF"):
        finfo = funds.get(fcode)
        try:
            d = query_fin_data(
                "/api/v1/composite/fund-dossier",
                {"code": fcode.split(".")[0], "preset": "basic"},
            )
        except Exception:  # noqa: BLE001
            d = {}
        focus_codes.extend(_extract_a_codes_from_fund(d, top_n=5))
    # 016665 / 021277 是 QDII（top10 是美股为主），从 holdings.yaml top10_static 拣 A 股
    try:
        from common import _load_holdings_yaml as _lh  # type: ignore
        h_cfg = _lh()
        for fcode in ("016665.OF", "021277.OF"):
            top_static = (h_cfg.get(fcode) or {}).get("top10_static") or {}
            items = top_static.get("items") or []
            for it in items:
                sym = (it or {}).get("symbol") or ""
                up = str(sym).upper()
                if up.endswith(".SH") or up.endswith(".SZ"):
                    bare = up[:-3]
                    if bare.isdigit() and len(bare) == 6:
                        focus_codes.append(bare)
    except Exception:  # noqa: BLE001
        pass

    # 去重保序
    seen = set()
    focus_codes_dedup: list[str] = []
    for c in focus_codes:
        if c and c not in seen:
            seen.add(c)
            focus_codes_dedup.append(c)
    # 限流：最多 12 个 slist 请求（每只 ~1.3s = 15s）
    focus_codes_dedup = focus_codes_dedup[:12]

    # 命中检查
    hot_by_code = {s.get("code"): s for s in hot_stocks if isinstance(s, dict)}
    hits: list[dict] = []
    for c in focus_codes_dedup:
        h = hot_by_code.get(c)
        if h:
            hits.append({
                "code": c,
                "name": h.get("name"),
                "reason_tags": h.get("reason_tags"),
            })
    out["hot_hits"] = hits

    # (3) sectors_focus — 关键持仓的板块归属
    sectors_focus: dict = {}
    for c in focus_codes_dedup:
        try:
            res = em_slist_sectors(c)
            # 仅保留前 8 个板块（按返回顺序，通常包括最强相关行业 + 概念）
            sectors_focus[c] = {
                "total": res.get("total"),
                "concept_tags": (res.get("concept_tags") or [])[:8],
                "boards": (res.get("sectors") or [])[:8],
                "error": res.get("error"),
            }
        except Exception as exc:  # noqa: BLE001
            sectors_focus[c] = {"error": str(exc)}
    out["sectors_focus"] = sectors_focus

    # 总览 tags（top reason 词频，简单计）
    tag_counter: dict[str, int] = {}
    for s in hot_stocks:
        rs = (s.get("reason_tags") or "")
        # 题材以 "+" 切分
        for t in rs.split("+"):
            t = t.strip()
            if t:
                tag_counter[t] = tag_counter.get(t, 0) + 1
    top_tags = sorted(tag_counter.items(), key=lambda x: -x[1])[:12]
    out["ths_hot"]["top_tags_summary"] = [
        {"tag": k, "count": v} for k, v in top_tags
    ]
    return out


# ---- 2026-06-09 新增：资金流向汇总 ----
def _holdings_a_codes_for_alert(funds: dict) -> list[str]:
    """组装持仓 A 股代码集合用于资金流预警：
    - 000426 兴业银锡（直持）
    - 014156 中证500增强 + 001302 金银珠宝 的 top5 重仓 A 股
    """
    codes: list[str] = ["000426"]
    for fcode in ("014156.OF", "001302.OF"):
        try:
            d = query_fin_data(
                "/api/v1/composite/fund-dossier",
                {"code": fcode.split(".")[0], "preset": "basic"},
            )
        except Exception:  # noqa: BLE001
            continue
        for it in (d.get("portfolio") or {}).get("items") or []:
            if not isinstance(it, dict):
                continue
            sym = it.get("symbol") or it.get("ts_code") or ""
            up = str(sym).upper()
            if up.endswith(".SH") or up.endswith(".SZ"):
                bare = up[:-3]
                if bare.isdigit() and len(bare) == 6:
                    codes.append(bare)
            elif sym.isdigit() and len(sym) == 6 and sym[0] in ("0", "3", "6"):
                codes.append(sym)
            if len([c for c in codes if c]) >= 11:
                break
    # 去重保序，限 11 只（000426 + 至多 10 只重仓）
    seen = set()
    out: list[str] = []
    for c in codes:
        if c and c not in seen:
            seen.add(c)
            out.append(c)
        if len(out) >= 11:
            break
    return out


def fetch_capital_flow(today_yyyymmdd: str, funds: dict) -> dict:
    """汇总资金流向：南北向 + 板块 + 题材 + 持仓预警。"""
    out: dict = {}

    # 南北向（5 日趋势）
    try:
        out["north_south"] = capital_flow_north_south(days=5, end_yyyymmdd=today_yyyymmdd)
    except Exception as exc:  # noqa: BLE001
        out["north_south"] = {"error": str(exc)}

    # 全市场主力净流入分项（2026-06-10 新增，Tushare moneyflow_mkt_dc）
    try:
        out["market"] = capital_flow_market_today(end_yyyymmdd=today_yyyymmdd)
    except Exception as exc:  # noqa: BLE001
        out["market"] = {"error": str(exc)}

    # 行业板块（涨跌 top5 + EM 主力净流入 best-effort）
    try:
        out["sector"] = capital_flow_sector_today(end_yyyymmdd=today_yyyymmdd)
    except Exception as exc:  # noqa: BLE001
        out["sector"] = {"error": str(exc)}

    # 题材（fin-data topics + EM 概念 best-effort）
    try:
        out["concept"] = capital_flow_concept_today(end_yyyymmdd=today_yyyymmdd)
    except Exception as exc:  # noqa: BLE001
        out["concept"] = {"error": str(exc)}

    # 持仓个股主力净流入（aspd/moneyflow/daily120）
    try:
        codes = _holdings_a_codes_for_alert(funds)
        out["holding_moneyflow"] = capital_flow_for_holdings(codes)
        out["holding_moneyflow_codes"] = codes
    except Exception as exc:  # noqa: BLE001
        out["holding_moneyflow"] = {"error": str(exc)}

    return out


# ---- iFind 持仓新闻摘要（2026-06-10 新增） ----
# 持仓基金（用于 em_pingzhong 抓最新仓位 + 经理 + 同类排名）
FUND_HOLDING_CODES = [
    "002207",   # 前海开源金银珠宝 C
    "014156",   # 国泰海通中证500 增强 C
    "016665",   # 天弘全球高端制造 QDII C
    "021277",   # 广发全球精选 QDII C
    "022184",   # 富国全球科技互联网 QDII C
    "011609",   # 易方达科创50 联接 C
    "160424",   # 华安创业板50 ETF 联接 C
]


def fetch_fund_pingzhong() -> dict:
    """从东财天天基金 pingzhongdata 拉持仓基金的最新仓位 / 经理 / 同类排名等。

    免 key、无配额，12h 缓存。
    """
    try:
        from scripts.em_pingzhong_fund import summarize_for_report
    except Exception as exc:  # noqa: BLE001
        return {"error": f"em_pingzhong import failed: {exc}", "items": []}

    items = []
    for code in FUND_HOLDING_CODES:
        try:
            items.append(summarize_for_report(code))
        except Exception as exc:  # noqa: BLE001
            items.append({"code": code, "error": str(exc)})
    return {"items": items, "_n": len(items)}


IFIND_NEWS_TARGETS = [
    # 持仓
    ("腾讯控股", "00700"),
    ("重庆机电", "02722"),
    ("兴业银锡", "000426"),
    ("002207 前海金银珠宝", None),
    ("016665 天弘全球高端制造 AI 算力", None),
    ("021277 广发全球精选 AI 科技", None),
    ("022184 富国全球科技互联网", None),
    # 港股观察池（user is iFind paid → unlimited quota）
    ("比亚迪电子 00285", "00285"),
    ("美图 01357", "01357"),
    ("联想控股 03396", "03396"),
    ("中国旭阳 01907", "01907"),
    ("华虹半导体 01347", "01347"),
    ("中芯国际 00981", "00981"),
]


def fetch_ifind_news(days: int = 3, size: int = 3) -> dict:
    """走 iFind search_news 拿持仓核心标的近 N 天语义新闻。

    每次 cron 跑消耗 5 次 iFind 配额（不缓存，新闻是时效数据）。
    """
    try:
        from scripts.ifind_helpers import get_news_for_holding, IFIND_AVAILABLE
    except Exception as exc:  # noqa: BLE001
        return {"error": f"ifind_helpers import failed: {exc}", "items": []}

    if not IFIND_AVAILABLE:
        return {"error": "ifind unavailable", "items": []}

    out_items = []
    for label, _code in IFIND_NEWS_TARGETS:
        try:
            text = get_news_for_holding(label, days=days, size=size)
            out_items.append({"label": label, "snippet": text[:1200]})
        except Exception as exc:  # noqa: BLE001
            out_items.append({"label": label, "error": str(exc)})
    return {"items": out_items, "_days": days, "_count_per_target": size}


def extract_gold_usd(gold_dossier: dict) -> float | None:
    rt = gold_dossier.get("realtime_intl") if isinstance(gold_dossier, dict) else None
    if rt and isinstance(rt, dict):
        v = rt.get("current_price")
        if isinstance(v, (int, float)):
            return float(v)
    return None


def extract_pe_ttm(hk_dossier: dict) -> float | None:
    """Pull PE-TTM from hk-stock-dossier (may live under valuation / basic)."""
    if not isinstance(hk_dossier, dict):
        return None
    for key in ("valuation", "basic", "snapshot"):
        sub = hk_dossier.get(key)
        if isinstance(sub, dict):
            v = sub.get("pe_ttm") or sub.get("pe") or sub.get("pe_ratio")
            if isinstance(v, (int, float)):
                return float(v)
    return None


# ---- Trigger computation ----
def compute_triggers(
    gold: dict,
    funds: dict,
    xyyx: dict,
    hk: dict,
) -> dict:
    status: dict = {}

    # Gold
    usd = extract_gold_usd(gold)
    if usd is not None:
        diff = (usd - GOLD_COST_USD) / GOLD_COST_USD * 100
        if usd <= GOLD_REDUCE_USD:
            flag, act = "RED", f"激进减仓位 (${usd:.2f} ≤ ${GOLD_REDUCE_USD:.0f})"
        elif usd <= GOLD_ADD_USD:
            flag, act = "YELLOW", f"加仓区 (${usd:.2f} ≤ ${GOLD_ADD_USD:.0f})"
        else:
            flag, act = "GREEN", f"现价 ${usd:.2f} 高于 cost ${GOLD_COST_USD:.0f}，按兵不动"
        status["gold"] = {
            "usd_per_oz": usd,
            "cost_basis": GOLD_COST_USD,
            "diff_pct": round(diff, 2),
            "flag": flag,
            "action": act,
        }
    else:
        status["gold"] = {"error": "未取得伦敦金实时价"}

    # 001302 NAV ladder — 优先用 top10 加权估算的"今日净值"做触发位检查
    info_1302 = funds.get("001302.OF", {})
    nav_1302 = info_1302.get("latest_nav")
    est_1302 = None
    try:
        est_1302 = estimate_fund_nav_today("001302.OF")
    except Exception as exc:  # noqa: BLE001
        est_1302 = {"error": f"estimate_failed: {exc}"}

    nav_for_check = None
    nav_source = None
    nav_date_for_check = info_1302.get("latest_date") if isinstance(info_1302, dict) else None
    if isinstance(est_1302, dict) and isinstance(
        est_1302.get("estimated_nav_today"), (int, float)
    ):
        nav_for_check = float(est_1302["estimated_nav_today"])
        nav_source = "estimated_top10_weighted"
    elif isinstance(nav_1302, (int, float)) and nav_1302:
        nav_for_check = float(nav_1302)
        nav_source = "latest_published"

    if nav_for_check is not None:
        hits = [label for label, th in NAV_001302_LADDER if nav_for_check >= th]
        next_unhit = next(
            ((label, th) for label, th in NAV_001302_LADDER if nav_for_check < th), None
        )
        if hits:
            flag = "YELLOW" if len(hits) < 3 else "RED"
            act = (
                f"已触发 {len(hits)} 档: {', '.join(hits)} — 当前净值 {nav_for_check:.3f}"
                f" ({nav_source})"
            )
        else:
            flag = "GREEN"
            distance_pct = (
                (next_unhit[1] - nav_for_check) / nav_for_check * 100 if next_unhit else None
            )
            if next_unhit:
                act = (
                    f"净值 {nav_for_check:.3f} ({nav_source}) 距下一档 "
                    f"{next_unhit[0]} ({next_unhit[1]}) 还差 {distance_pct:.1f}%"
                )
            else:
                act = "净值正常"
        status["fund_001302"] = {
            "latest_nav_published": nav_1302 if isinstance(nav_1302, (int, float)) else None,
            "latest_date": nav_date_for_check,
            "nav_for_check": round(nav_for_check, 4),
            "nav_source": nav_source,
            "estimated_today": (
                est_1302.get("estimated_nav_today") if isinstance(est_1302, dict) else None
            ),
            "estimation_method": (
                est_1302.get("estimation_method") if isinstance(est_1302, dict) else None
            ),
            "weighted_stock_pct": (
                est_1302.get("weighted_stock_pct") if isinstance(est_1302, dict) else None
            ),
            "total_top10_ratio_pct": (
                est_1302.get("total_top10_ratio_pct") if isinstance(est_1302, dict) else None
            ),
            "sector_weighted_pct": (
                est_1302.get("sector_weighted_pct") if isinstance(est_1302, dict) else None
            ),
            "sector_contribution_pct": (
                est_1302.get("sector_contribution_pct") if isinstance(est_1302, dict) else None
            ),
            "total_coverage_pct": (
                est_1302.get("total_coverage_pct") if isinstance(est_1302, dict) else None
            ),
            "ladder": [
                {"label": label, "threshold": th, "hit": nav_for_check >= th}
                for label, th in NAV_001302_LADDER
            ],
            "flag": flag,
            "action": act,
        }
    else:
        status["fund_001302"] = {
            "error": "未取得 001302 最新净值",
            "estimate_error": est_1302.get("error") if isinstance(est_1302, dict) else None,
        }

    # 兴业银锡 PE band
    basic = xyyx.get("basic_latest") or {}
    pe_ttm = basic.get("pe_ttm") if isinstance(basic, dict) else None
    if isinstance(pe_ttm, (int, float)):
        if pe_ttm < XYYX_PE_LOW:
            flag, act = "GREEN", f"PE-TTM {pe_ttm:.2f} 低于下轨 {XYYX_PE_LOW}（低估）"
        elif pe_ttm > XYYX_PE_HIGH:
            flag, act = "RED", f"PE-TTM {pe_ttm:.2f} 高于上轨 {XYYX_PE_HIGH}（高估警示）"
        else:
            flag, act = "GREEN", f"PE-TTM {pe_ttm:.2f} 在合理 {XYYX_PE_LOW}-{XYYX_PE_HIGH} 区间"
        status["xyyx_pe"] = {"pe_ttm": pe_ttm, "band": [XYYX_PE_LOW, XYYX_PE_HIGH], "flag": flag, "action": act}
    else:
        status["xyyx_pe"] = {"error": "未取得 PE-TTM"}

    # 腾讯 PE band — 优先用 hk_pe_ttm helper（eps_ttm / 实时价 自行计算）
    tencent_dossier = hk.get("00700.HK", {}) if isinstance(hk, dict) else {}
    pe_700 = extract_pe_ttm(tencent_dossier)
    pe_source = "dossier" if isinstance(pe_700, (int, float)) else None
    pe_detail: dict | None = None

    if not isinstance(pe_700, (int, float)):
        # 1) 优先用 fetch_hk_dossiers 注入的实时价（price_for_display, 来自
        # hk_realtime_quote / 腾讯 qt.gtimg.cn）
        price_hint = None
        price_hint_source = None
        if isinstance(tencent_dossier, dict):
            pfd = tencent_dossier.get("price_for_display")
            if isinstance(pfd, (int, float)) and not tencent_dossier.get("price_stale"):
                price_hint = float(pfd)
                price_hint_source = tencent_dossier.get("price_source")
            # 2) 退化：从 dossier 的 quote / snapshot 等子字段挖 close
            if price_hint is None:
                for sub_key in ("quote", "snapshot", "basic", "realtime"):
                    sub = tencent_dossier.get(sub_key)
                    if isinstance(sub, dict) and not sub.get("error"):
                        price_hint = (
                            sub.get("close") or sub.get("last") or sub.get("price")
                        )
                        if price_hint:
                            price_hint_source = f"dossier.{sub_key}"
                            break
            # 3) 最终退化：dossier 的 T-1 daily
            if price_hint is None:
                q5d = tencent_dossier.get("quote_5d") or {}
                if isinstance(q5d, dict):
                    items = q5d.get("items") or []
                    if items and isinstance(items[0], dict):
                        price_hint = items[0].get("close")
                        price_hint_source = "dossier.quote_5d_t-1"
        try:
            pe_detail = hk_pe_ttm("00700.HK", price=price_hint)
            if isinstance(pe_detail, dict) and price_hint_source:
                pe_detail["price_hint_source"] = price_hint_source
        except Exception as exc:  # noqa: BLE001
            pe_detail = {"error": f"hk_pe_ttm_failed: {exc}"}
        if isinstance(pe_detail, dict) and isinstance(pe_detail.get("pe_ttm"), (int, float)):
            pe_700 = float(pe_detail["pe_ttm"])
            pe_source = "hk_pe_ttm_helper"

    if isinstance(pe_700, (int, float)):
        if pe_700 < TENCENT_PE_LOW:
            flag, act = "RED", f"PE-TTM {pe_700:.2f} 低于 {TENCENT_PE_LOW}（触发论点重评）"
        elif pe_700 > TENCENT_PE_HIGH:
            flag, act = "YELLOW", f"PE-TTM {pe_700:.2f} 高于 {TENCENT_PE_HIGH}（估值偏高）"
        else:
            flag, act = "GREEN", f"PE-TTM {pe_700:.2f} 在合理 {TENCENT_PE_LOW}-{TENCENT_PE_HIGH} 区间"
        status["tencent_pe"] = {
            "pe_ttm": round(pe_700, 4),
            "band": [TENCENT_PE_LOW, TENCENT_PE_HIGH],
            "source": pe_source,
            "detail": pe_detail,
            "flag": flag,
            "action": act,
        }
    else:
        status["tencent_pe"] = {
            "note": "PE-TTM 在 dossier 中未直接暴露，hk_pe_ttm helper 也未取得",
            "detail": pe_detail,
        }

    # 龙虎榜
    top_list = xyyx.get("top_list", [])
    status["xyyx_top_list"] = {
        "listed": bool(top_list),
        "count": len(top_list),
        "items": top_list[:5],
    }

    # 兴业银锡 A 股实时价 snapshot — 2026-06-09 新增（同 HK 逻辑）：
    # tushare daily 17:00 还停在 T-1（6/8）；realtime/quotes 才有 6/9 实时。
    a_snapshot: dict = {}
    if isinstance(xyyx, dict):
        entry = {
            "name": xyyx.get("name", "兴业银锡"),
            "price": xyyx.get("price_for_display"),
            "source": xyyx.get("price_source"),
            "timestamp": xyyx.get("price_timestamp"),
            "change_percent_today": xyyx.get("change_percent_today"),
            "stale": xyyx.get("price_stale"),
        }
        if xyyx.get("price_stale"):
            entry["note"] = "WARNING_T-1_daily_fallback"
        elif xyyx.get("price_source") == "realtime_quotes_tencent":
            entry["note"] = "REALTIME_OK"
        a_snapshot["000426.SZ"] = entry
    status["a_realtime_snapshot"] = a_snapshot

    # 港股实时价 snapshot — 2026-06-09 新增，让 LLM 用 6/9 当下而不是 6/8 daily
    hk_snapshot: dict = {}
    if isinstance(hk, dict):
        for code, name in HK_HOLDINGS:
            d = hk.get(code) or {}
            if not isinstance(d, dict):
                continue
            entry = {
                "name": name,
                "price": d.get("price_for_display"),
                "source": d.get("price_source"),
                "timestamp": d.get("price_timestamp"),
                "change_percent_today": d.get("change_percent_today"),
                "stale": d.get("price_stale"),
            }
            # 加 stale 标志的可读 flag
            if d.get("price_stale"):
                entry["note"] = "WARNING_T-1_daily_fallback"
            elif d.get("price_source") == "realtime_quotes_tencent":
                entry["note"] = "REALTIME_OK"
            hk_snapshot[code] = entry
    status["hk_realtime_snapshot"] = hk_snapshot

    return status


# ---- Prompt build ----
def build_prompt(date_str: str, data: dict, triggers: dict) -> str:
    indices = trim_dossier(data.get("indices", {}))
    hk = trim_dossier(data.get("hk", {}))
    xyyx = trim_dossier(data.get("xyyx", {}))
    funds = trim_dossier(data.get("funds", {}))
    south = trim_dossier(data.get("south", {}))
    gold = trim_dossier(data.get("gold", {}))
    trig = trim_dossier(triggers)
    theme = trim_dossier(data.get("theme", {}), max_chars=3500)
    capital = trim_dossier(data.get("capital_flow", {}), max_chars=14000)

    # 注入统一的日期标签映射 — LLM 写日期时一律照抄此表，不允许自行推断
    try:
        from trading_date import data_dates_map
        date_map = {
            "ASH": data_dates_map("ASH", n=6),
            "HK":  data_dates_map("HK",  n=6),
            "US":  data_dates_map("US",  n=6),
        }
    except Exception as exc:
        date_map = {"_error": str(exc)}
    date_map_json = trim_dossier(date_map, max_chars=2000)

    return (
        f"你是中长期价值投资 portfolio 跟踪助理。今日 {date_str} A 股已收盘。\n"
        "请基于下方真实数据生成一份**收盘资产配置简报**。\n\n"
        "## 写作铁律（严格遵守）\n"
        "- 总字数 ≤ 3000 字（中文计字），结构紧凑\n"
        "- **绝对不要**在正文里出现接口名、字段路径、数据源代号（如 capital_flow.sector、moneyflow_hsgt、_em_status、Tushare、东财、push2、aspd、daily120 等）\n"
        "- **数据缺失或为空时直接跳过该条**，不要写「数据不可用」「暂无」「empty」「null」「N/A」「待补」之类的占位；有多少数据写多少\n"
        "- 数字必须来自下方数据块，禁止编造\n"
        "- 港股价格 / A 股个股价格优先用 realtime_snapshot 的 price（实时收盘）；不要用 5 日 / 日线里的 T-1 价\n"
        "- 基金净值用预估的 combined_pct 摆出来\n"
        "- **日期标签铁律**：任何时候输出日期，**只能**用下面两个来源——(a) 数据块字段里已经预格式化好的 `_date_md`/`_t_label`（直接照抄即可），(b) 顶部 `=== 日期标签映射 (data_dates_map) ===` 表里的 `T / T-1 / T-2 / ...` 映射值。**严禁**自己做日期推算（不要从 trade_date 字段的 YYYYMMDD 自己算 M/D；不要参考「今日」做减法）。若字段既没有 `_date_md` 也对不上映射表，则跳过日期标号、仅写金额\n"
        "- **降幻铁律**：(1) **严禁外推因果链**——如果数据/新闻里没明确说「X 导致 Y」，不要在事实描述里写出因果，把它放到「个人推断」段并标明；(2) **严禁捏造数字**——价位、涨跌幅、估值倍数、占比等，原数据里没有的一律不写；(3) **严禁把简单涨跌脑补成主旋律**——「兴业银锡跌 1%」不要扩成「白银板块走弱、有色调整」，除非数据里有行业涨跌幅佐证；(4) **结论必须有支撑**——「保持」「加仓」「警示」每条都必须能溯源到上文具体字段或触发位\n\n"
        "## 结构（按此顺序，紧凑无空行）\n"
        "   ## 总览\n"
        "     一句话：大盘风格 + 持仓主调\n"
        "   ## 大盘速览\n"
        "     上证/深证/创业板/中证500 收盘 + 涨跌 + 一句话风险偏好评价\n"
        "   ## 资金流向（~500-600 字，按「三周期 + 背离 + 共振」框架写）\n"
        "     **方法论铁律（capital-flow-analysis）**：① 忘掉单日数字——禁止「今日主力净流入 X 亿→机构推动 / 抢跑 / 散户接盘」这类每天都成立的单日定性空话；每个判断必须落到 **5 日 / 20 日累计趋势 + 是否背离 + 周期是否共振**。② 背离 > 同向：价格与资金反向才是信号。③ 不共振就明说「信号矛盾、观察为主」，不要硬凑方向。\n"
        "     - **月线·战略（定方向）**：北向 5 日 / 20 日累计净买 + 两融余额趋势（升 / 降 / 平）→ 判市场风险偏好向好 / 向淡 / 震荡；南向用 🟢🟡🔴（5 日累计 > +100 亿=🟢 / -50 至 +100=🟡 / < -50=🔴）。全市场主力分项（超大单 / 大单 / 中单 / 小单）只作佐证，**看 5 日趋势不看单日**\n"
        "     - **周线·战役（定板块）**：行业 / 概念主力净流入 top3，**优先点出「指数横盘 / 微调但资金持续流入」的板块**（主力悄悄建仓）；东财 + 同花顺双源共识标「✅ 高置信」+ 列名字；只有「大涨 + 流入」的标「⚠️ 防游资一日游」\n"
        "     - **日线·战术（仅持仓个股，找背离）**：兴业银锡 + 002207 重仓股主力净流入，逐只今日 + 5d 累计 + 三色；**重点抓背离**——股价创新低但主力流出额收窄=抛压枯竭(🟢 洗盘嫌疑)；股价创新高但主力连续净流出=顶背离(🔴 出货嫌疑)；🔴 单日净流出 > 5000 万单独强调\n"
        "     - **共振结论（必写）**：一句话点明月线 / 周线 / 日线是否同向共振；共振 → 给方向，不共振 → 写「观察为主」\n"
        "     - **题材脉络**：同花顺当日 top5 题材，逐个 1 句驱动逻辑，重点圈出与持仓相关的\n"
        "   ## 持仓三色 flag 表（每只一行：🟢/🟡/🔴 + 收盘价/净值 + 1 句话）\n"
        "     014156 中证500、002207 前海金银珠宝、016665 天弘高端制造、021277 广发全球精选、022186 富国全球科技、011609 易方达科创50、160424 华安创业板50、00700 腾讯、02722 重庆机电、000426 兴业银锡、黄金\n"
        "   ## 触发位检查\n"
        "     黄金（vs $4350/4000/3700）、002207（vs 2.55/2.69/2.85 三档梯度）、兴业银锡 PE-TTM（vs 15-28）、腾讯 PE-TTM（vs 12-22）\n"
        "   ## 一致预期 EPS / 前向 PE（100-200 字）\n"
        "     从一致预期数据里挑出 A 股持仓的 1-2 句话：\n"
        "     - 2026 / 2027 年机构一致预期 EPS 均值，前向 PE 与历史区间对比\n"
        "     - 三色 flag（低估 🟢 / 合理 🟡 / 高估 🔴）\n"
        "     - 机构覆盖数（n_institutions）反映共识强度\n"
        "     - 行业 PE 横向对比（个股 vs 行业平均）\n"
        "     无数据则跳过\n"
        "   ## 重大事件\n"
        "     南向 top10 是否有持仓个股、兴业银锡是否上龙虎榜——有就列，没有这段就跳过\n"
        "   ## 今日题材脉络（200-300 字）\n"
        "     全市场主旋律 + 持仓上榜个股的上榜原因 + 兴业银锡所属板块（白银/有色等）今日涨跌做论点验证。\n"
        "     **格式强约束**：每个题材必须先列 fin-data 实际命中的字段（题材名 + 涨幅% + 龙头股），再用 1 句话点评；点评里如果出现「主线」「轮动」「资金抢筹」等定性词，必须在该句末尾加（数据支撑：xxx）说明依据。如果数据里只有题材名没有量化指标，**不要**编造涨幅或主力净流入。\n"
        "   ## 基金动态（100-200 字）\n"
        "     基于基金最新仓位 / 经理 / 同类排名数据，挑 1-3 条值得提的：\n"
        "     - 仓位异动（单日变化 > 5pct）→ 经理主动调仓信号\n"
        "     - 同类排名变化（前 5% → 前 20% 或反向）→ alpha 变化\n"
        "     - 净值最新一日涨跌（与持仓自报的预估对照）\n"
        "     无明显变化则跳过该段\n"
        "   ## 持仓新闻要点（100-200 字）\n"
        "     从新闻数据里提取每只持仓近 3 日关键事件 / 关键词（股权激励、业绩预增、机构调研等），\n"
        "     仅保留可能影响论点的 1-2 条；纯涨跌点评不写；无新闻就跳过该只。\n"
        "     **降幻强约束**：每条新闻必须明确分两层——📰 原文（逐字摘录关键句，**不加任何因果推论**）／ ⚠️ 个人推断（明确以「个人推断：」开头，写对论点的可能影响；没把握就不写推断）。**禁止凭印象编造**：原文没有「重大合同」「大订单」「机构调研 N 次」等具体表述就不要写。\n"
        "   ## 操作建议\n"
        "     触发档位明确说，未触发就说保持\n"
        "   ## 风险提示\n"
        "     1 行\n"
        "   ## 附录·数据时效性一览\n"
        "     一定要在此段输出一张固定结构的时效性表，让用户一眼判断哪些数据是 T 日 / 哪些 T-1 / 哪些 T+1：\n"
        "     ```\n"
        "     | 数据维度 | 口径 | 备注 |\n"
        "     |---|---|---|\n"
        "     | 大盘指数收盘 | T 日（实时收盘） | — |\n"
        "     | 港股个股价 | T 日（盘中实时） | 港股 16:00 才收盘 |\n"
        "     | A 股个股价 | T 日（收盘价） | — |\n"
        "     | 黄金价格 | T 日（实时） | 24h 连续 |\n"
        "     | 板块/概念资金流 | T-1 日 | 完整 T 日 18:00 补推 |\n"
        "     | 北向南向资金 | T-1 日 | 完整 T 日 18:00 补推 |\n"
        "     | 基金估算净值 | T 日（预估） | 真实净值 T+1 18:00 公布 |\n"
        "     | 持仓新闻 | T 日（实时） | 来自同花顺语义检索 |\n"
        "     | 基金最新仓位 | T-1 日 | 仓位测算图按日更新 |\n"
        "     | 一致预期 EPS | 月度（机构发布） | — |\n"
        "     ```\n"
        "     如果有数据维度未出现在正文则在表里也省略。\n\n"
        "## 输出格式\n"
        "- 直接输出正文，不要前缀、不要 H1 标题\n"
        "- 文末加一行：「💡 资金流 T 日真实数据 18:00 单独补推」\n\n"
        "=== 日期标签映射 (data_dates_map) — 写日期时只能用这张表或字段里的 _date_md ===\n"
        f"{date_map_json}\n\n"
        "=== 触发位与三色 flag 结构 ===\n"
        f"{trig}\n\n"
        "=== 大盘指数收盘 ===\n"
        f"{indices}\n\n"
        "=== 港股持仓 dossier (00700, 02722) ===\n"
        f"{hk}\n\n"
        "=== 兴业银锡 000426 ===\n"
        f"{xyyx}\n\n"
        "=== 基金 NAV ===\n"
        f"{funds}\n\n"
        "=== 港股通南向 top10 + 命中持仓 ===\n"
        f"{south}\n\n"
        "=== 黄金 commodity dossier ===\n"
        f"{gold}\n\n"
        "=== 今日题材脉络 + 板块归属 (a-stock-data 独家) ===\n"
        f"{theme}\n\n"
        "=== 资金流向（南北向 + 板块 + 题材 + 持仓预警，新增）===\n"
        f"{capital}\n\n"
        "=== iFind 持仓语义新闻（同花顺，近 3 天，仅供论点验证）===\n"
        f"{trim_dossier(data.get('ifind_news', {}), max_chars=4500)}\n\n"
        "=== 基金最新仓位 / 经理 / 同类排名（接近实时，仓位测算图最新交易日）===\n"
        f"{trim_dossier(data.get('fund_pingzhong', {}), max_chars=4000)}\n\n"
        "=== A 股持仓个股一致预期 EPS + 前向 PE（机构共识）===\n"
        f"{trim_dossier(data.get('eps_forecast', []), max_chars=3000)}\n\n"
        "=== 基金分红除息事件（近 14 天，防净值假跌误判）===\n"
        f"{trim_dossier(data.get('fund_divs', {}), max_chars=1500)}\n\n"
        "=== A 股持仓 / 观察池业绩预告（近 7 天）===\n"
        f"{trim_dossier(data.get('forecasts', {}), max_chars=2500)}\n"
    )


def write_report(date_str: str, brief: str, meta: dict) -> Path:
    reports_dir = project_root() / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"{date_str}-closing.md"
    body = (
        f"# Portfolio Closing Brief — {date_str}\n\n"
        f"**Generated**: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"**Backend**: {meta.get('backend')} ({meta.get('elapsed', 0):.1f}s)\n"
        f"**Mail**: to={meta.get('mail_to')} ok={meta.get('mail_ok')} simulated={meta.get('mail_simulated')}\n\n"
        "---\n\n"
        f"{brief.strip()}\n\n"
        "---\n\n"
        "## 数据采集元信息\n\n"
        f"- 触发位状态: `{json.dumps(meta.get('triggers'), ensure_ascii=False)}`\n"
        f"- 数据采集摘要: `{json.dumps(meta.get('data_summary'), ensure_ascii=False)}`\n"
    )
    path.write_text(body, encoding="utf-8")
    return path


def main() -> int:
    overall_t0 = time.time()
    today_yyyymmdd = yyyymmdd()
    today_iso = yyyy_mm_dd()

    print(f"[1/7] Trading-day check for {today_yyyymmdd} ...", flush=True)
    is_open, _ = is_trading_day(today_yyyymmdd)
    if not is_open:
        print("      非交易日 — 跳过", flush=True)
        return 0
    print("      ✅ 交易日，继续", flush=True)

    print("[2/7] Fetching index closes ...", flush=True)
    indices = fetch_index_close(today_yyyymmdd)
    print(f"      {sum(1 for v in indices.values() if 'error' not in v)}/{len(indices)} ok", flush=True)

    print("[3/7] Fetching HK holdings + 兴业银锡 + funds ...", flush=True)
    hk = fetch_hk_dossiers()
    xyyx = fetch_xyyx(today_yyyymmdd)
    funds = fetch_fund_navs()
    print(
        f"      hk={sum(1 for v in hk.values() if 'error' not in v)}/{len(hk)} "
        f"funds={sum(1 for v in funds.values() if 'error' not in v)}/{len(funds)} "
        f"xyyx_daily={'ok' if 'daily_error' not in xyyx else 'ERR'}",
        flush=True,
    )

    print("[4/7] Fetching south-bound top10 + gold ...", flush=True)
    south = fetch_south_top10(today_yyyymmdd)
    gold = fetch_gold()
    print(
        f"      south items={south.get('count', 0)} holdings_in_top10={len(south.get('holdings_in_top10', []))} gold={'ok' if 'error' not in gold else 'ERR'}",
        flush=True,
    )

    # 2026-06-09: 题材脉络 + 板块归属（a-stock-data 独家端点）
    print("[4.5/7] Fetching theme attribution (ths_hot + em_slist) ...", flush=True)
    try:
        theme = fetch_theme_attribution(funds)
    except Exception as exc:  # noqa: BLE001
        print(f"      theme fetch failed (graceful): {exc}", flush=True)
        theme = {"error": str(exc), "ths_hot": {}, "hot_hits": [], "sectors_focus": {}}
    print(
        f"      theme: ths_hot count={theme.get('ths_hot', {}).get('count')} "
        f"持仓上榜={len(theme.get('hot_hits', []))} "
        f"板块归属={len(theme.get('sectors_focus', {}))} 只",
        flush=True,
    )

    # 2026-06-09: 资金流向（南北向 + 板块 + 题材 + 持仓预警）
    print("[4.6/7] Fetching capital flow (north/south + sector + concept + holdings) ...", flush=True)
    try:
        capital = fetch_capital_flow(today_yyyymmdd, funds)
    except Exception as exc:  # noqa: BLE001
        print(f"      capital flow failed (graceful): {exc}", flush=True)
        capital = {"error": str(exc)}
    ns = capital.get("north_south", {})
    n_net = ns.get("north", {}).get("net_today", {}) if isinstance(ns, dict) else {}
    s_today = ns.get("south", {}).get("today", {}) if isinstance(ns, dict) else {}
    sect = capital.get("sector", {})
    hm = capital.get("holding_moneyflow", {}) or {}
    hm_sources = {it.get("_source_used") for it in (hm.get("items") or [])}
    print(
        f"      north_net today={n_net.get('net_amount_yi')}亿 5d_cum={ns.get('north', {}).get('cumulative_net_yi')}亿 "
        f"south_net today={s_today.get('net_yi')}亿 5d_cum={ns.get('south', {}).get('cumulative_net_yi')}亿 "
        f"sector={sect.get('_source_used')} concept={capital.get('concept', {}).get('_source_used')} "
        f"hm_sources={hm_sources} alerts={len(hm.get('alerts', []))}",
        flush=True,
    )

    # 2026-06-11: A 股持仓个股一致预期 EPS + 前向 PE（不依赖 triggers，函数内自取实时价）
    print("[4.6/7] Fetching A-share EPS forecast (forward PE) ...", flush=True)
    try:
        from scripts.eps_forecast_tracker import fetch_holdings_eps
        eps_forecast = fetch_holdings_eps({})
    except Exception as exc:  # noqa: BLE001
        print(f"      eps_forecast failed (graceful): {exc}", flush=True)
        eps_forecast = []
    print(f"      eps_forecast items: {len(eps_forecast)}", flush=True)

    # 2026-06-11: 业绩预告检测
    print("[4.61/7] Checking forecast events ...", flush=True)
    try:
        from scripts.forecast_event_tracker import check_holdings_and_watchlist
        forecasts = check_holdings_and_watchlist(days=7)
    except Exception as exc:  # noqa: BLE001
        print(f"      forecasts failed (graceful): {exc}", flush=True)
        forecasts = {}
    print(f"      forecasts: holdings={forecasts.get('n_holdings_hit', 0)} watch={forecasts.get('n_watchlist_hit', 0)}", flush=True)

    # 2026-06-11: 基金分红除息识别（防净值假跌误判）
    print("[4.62/7] Fetching fund div events ...", flush=True)
    try:
        from scripts.fund_div_tracker import check_recent_divs
        fund_divs = check_recent_divs(lookback_days=14)
    except Exception as exc:  # noqa: BLE001
        print(f"      fund_divs failed (graceful): {exc}", flush=True)
        fund_divs = {"alerts": [], "n_alerts": 0}
    print(f"      fund_divs alerts: {fund_divs.get('n_alerts', 0)}", flush=True)

    # 2026-06-10: 东财天天基金 pingzhong（基金最新仓位 + 经理 + 同类排名）
    print("[4.65/7] Fetching fund pingzhong (positions/manager/rank) ...", flush=True)
    try:
        fund_pz = fetch_fund_pingzhong()
    except Exception as exc:  # noqa: BLE001
        print(f"      fund_pz failed (graceful): {exc}", flush=True)
        fund_pz = {"error": str(exc), "items": []}
    print(f"      fund_pz items: {len(fund_pz.get('items', []))}", flush=True)

    # 2026-06-10: iFind 持仓语义新闻摘要
    print("[4.7/7] Fetching iFind holdings news ...", flush=True)
    try:
        ifind_news = fetch_ifind_news(days=3, size=3)
    except Exception as exc:  # noqa: BLE001
        print(f"      ifind news failed (graceful): {exc}", flush=True)
        ifind_news = {"error": str(exc), "items": []}
    print(
        f"      ifind_news targets={len(ifind_news.get('items', []))}",
        flush=True,
    )

    data = {
        "indices": indices,
        "hk": hk,
        "xyyx": xyyx,
        "funds": funds,
        "south": south,
        "gold": gold,
        "theme": theme,
        "capital_flow": capital,
        "ifind_news": ifind_news,
        "fund_pingzhong": fund_pz,
        "eps_forecast": eps_forecast,
        "fund_divs": fund_divs,
        "forecasts": forecasts,
    }

    print("[5/7] Computing triggers ...", flush=True)
    triggers = compute_triggers(gold, funds, xyyx, hk)
    print(f"      triggers: {json.dumps(triggers, ensure_ascii=False)[:300]}", flush=True)

    print("[6/7] Building prompt + calling LLM ...", flush=True)
    prompt = build_prompt(today_iso, data, triggers)
    print(f"      prompt length: {len(prompt)} chars", flush=True)
    llm = call_llm(prompt)
    if not llm["ok"]:
        print(f"      ❌ LLM failed. attempts={llm['attempts']}", flush=True)
        print(f"      stderr head: {llm['stderr'][:300]!r}", flush=True)
        return 2
    backend = llm["backend"]
    brief = llm["content"]
    elapsed = llm["elapsed"]
    print(f"      ✅ {backend} ok in {elapsed:.1f}s ({len(brief)} chars)", flush=True)

    # 报告语言 lint（2026-06-11 新增）
    try:
        from scripts.report_lint import lint_report, format_warning
        lint_issues = lint_report(brief)
        warn = format_warning(lint_issues)
        if warn:
            print(f"      ⚠️ lint: {lint_issues['total']} hits ({len(lint_issues['tech_hits'])} tech / {len(lint_issues['placeholder_hits'])} placeholder)", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"      lint error (graceful): {exc}", flush=True)

    print("[7/7] Writing report + sending mail ...", flush=True)
    data_summary = {
        "indices_ok": sum(1 for v in indices.values() if "error" not in v),
        "hk_ok": sum(1 for v in hk.values() if "error" not in v),
        "funds_ok": sum(1 for v in funds.values() if "error" not in v),
        "south_items": south.get("count", 0),
        "south_hit_holdings": len(south.get("holdings_in_top10", [])),
        "xyyx_top_list_count": len((xyyx.get("top_list") or [])),
        "gold_ok": "error" not in gold,
        "theme_ths_hot_count": theme.get("ths_hot", {}).get("count"),
        "theme_hot_hits": len(theme.get("hot_hits", [])),
        "theme_sectors_focus_count": len(theme.get("sectors_focus", {})),
        # capital flow
        "cf_north_today_yi": (
            capital.get("north_south", {}).get("north", {}).get("today", {}).get("top10_total_amount_yi")
            if isinstance(capital, dict) else None
        ),
        "cf_south_net_today_yi": (
            capital.get("north_south", {}).get("south", {}).get("today", {}).get("net_yi")
            if isinstance(capital, dict) else None
        ),
        "cf_south_cum_5d_yi": (
            capital.get("north_south", {}).get("south", {}).get("cumulative_net_yi")
            if isinstance(capital, dict) else None
        ),
        "cf_em_status": capital.get("sector", {}).get("_em_status") if isinstance(capital, dict) else None,
        "cf_holding_alerts": len(capital.get("holding_moneyflow", {}).get("alerts", []) or []) if isinstance(capital, dict) else 0,
        "cf_topics_count": len(capital.get("concept", {}).get("topics", []) or []) if isinstance(capital, dict) else 0,
    }
    meta = {
        "backend": backend,
        "elapsed": elapsed,
        "triggers": triggers,
        "data_summary": data_summary,
        "mail_to": MAIL_TO,
    }
    report_path = write_report(today_iso, brief, meta | {"mail_ok": None, "mail_simulated": None})
    print(f"      report saved: {report_path}", flush=True)

    subject = f"[资金数据补全][收盘 {today_iso}] 资产配置简报"
    body = (
        f"{brief}\n\n"
        f"---\n报告路径: {report_path}\n"
        f"生成耗时: {elapsed:.1f}s ({backend})\n"
        f"总耗时: {time.time() - overall_t0:.1f}s\n"
    )
    try:
        mail_result = send_mail(MAIL_TO, subject, body)
    except Exception as exc:  # noqa: BLE001
        print(f"      mail exception (graceful): {exc}", flush=True)
        mail_result = {"ok": False, "reason": f"exception: {exc}"}
    print(f"      mail: {mail_result}", flush=True)

    meta["mail_ok"] = mail_result.get("ok")
    meta["mail_simulated"] = mail_result.get("simulated")
    write_report(today_iso, brief, meta)

    # DingTalk 推送（2026-06-10 新增）
    try:
        from common import push_dingtalk
        dt = push_dingtalk(
            title=f"投资简报｜收盘 {today_iso}",
            body_md=f"# 📊 投资简报｜收盘 {today_iso}\n\n{brief}\n\n---\n_自动推送 by portfolio-tracker cron_",
        )
        print(f"      dingtalk: {dt}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"      dingtalk exception (graceful): {exc}", flush=True)

    print("\n===== BRIEF =====", flush=True)
    print(brief, flush=True)
    print("===== END =====", flush=True)
    print(f"\nTotal elapsed: {time.time() - overall_t0:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
