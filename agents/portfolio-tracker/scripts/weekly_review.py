#!/usr/bin/env python3
"""Portfolio Tracker - 周复盘脚本.

Flow:
  1. (No trading-day check — Sundays fixed cadence.)
  2. 拉取近 5 个交易日的：
       - 全部持仓（基金 NAV、港股、A 股、黄金）的周度涨跌
       - 大盘指数对照（中证500 / 恒指）
  3. 论点档案 thesis-tracker（按 theses.md 关键 KPI 逐只对照）：
       - 每只持仓打三色 flag
       - 标记触发位 / 论点偏离信号
  4. 主题热度：AI / 贵金属 关键词在 aspd 全球新闻里的提及次数
  5. 风险暴露估算：AI 相关 / 贵金属相关 仓位占比（基于 holdings.yaml 分组）
  6. 下周关注点（财报 / 经济数据日历，从 trade-cal + 已知节奏推断）
  7. LLM 生成 ≤ 1500 字周报，含至少 3 张表
  8. 写 reports/{sunday-date}-weekly.md
  9. 邮件 ben.wangzj@gmail.com
 10. 写 sessions/{date}-weekly.md (≤300 字摘要)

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

from common import (  # noqa: E402
    call_llm,
    capital_flow_north_south,
    capital_flow_weekly_sector_consistency,
    em_holder_number,
    estimate_fund_nav_today,
    hk_fundamental_fallback,
    hk_pe_ttm,
    project_root,
    query_fin_data,
    send_mail,
    yyyy_mm_dd,
    yyyymmdd,
)

MAIL_TO = "ben.wangzj@gmail.com"
PROMPT_MAX_DOSSIER_CHARS = 3200
NEWS_LIMIT_FOR_THEME = 80  # 拉 80 条新闻做关键词匹配

# Holdings classification (与 holdings.yaml 一致)
A_SHARE_HOLDINGS = [("000426.SZ", "兴业银锡", "precious_leverage")]
HK_HOLDINGS = [
    ("00700.HK", "腾讯控股", "ai_satellite"),
    ("02722.HK", "重庆机电", "ai_satellite"),
    ("00285.HK", "比亚迪电子", "ai_satellite"),  # 2026-06-15 补漏（用户真实持仓）
]
FUND_HOLDINGS = [
    ("014156.OF", "中证500增强", "core"),
    ("016665.OF", "天弘高端制造", "ai_satellite"),
    ("021277.OF", "广发全球精选", "ai_satellite"),
    ("001302.OF", "前海开源金银珠宝", "precious_leverage"),
]

# Themes
AI_KEYWORDS = ["AI", "人工智能", "算力", "英伟达", "数据中心", "GPT", "大模型", "智能体", "光模块", "智谱", "OpenAI"]
GOLD_KEYWORDS = ["黄金", "白银", "央行购金", "贵金属", "金价", "银价", "矿企"]

# Triggers (与 closing_brief 同)
GOLD_COST_USD = 4350.0
GOLD_ADD_USD = 4000.0
GOLD_REDUCE_USD = 3700.0
NAV_001302_LADDER = [
    ("减仓 1/3", 2.55),
    ("再减 1/3", 2.69),
    ("清剩余", 2.85),
]
TENCENT_PE_LOW = 12.0
XYYX_PE_LOW = 15.0
XYYX_PE_HIGH = 28.0


# ---- Helpers ----
def trim(d, max_chars: int = PROMPT_MAX_DOSSIER_CHARS) -> str:
    s = json.dumps(d, ensure_ascii=False, indent=2, default=str)
    if len(s) > max_chars:
        s = s[:max_chars] + "\n... [truncated]"
    return s


def yyyymmdd_offset(base_yyyymmdd: str, day_offset: int) -> str:
    yr, mo, dy = int(base_yyyymmdd[:4]), int(base_yyyymmdd[4:6]), int(base_yyyymmdd[6:8])
    secs = time.mktime((yr, mo, dy, 0, 0, 0, 0, 0, 0))
    return time.strftime("%Y%m%d", time.localtime(secs + day_offset * 86400))


# ---- Data fetchers ----
def fetch_trade_cal_recent(end_yyyymmdd: str, days_back: int = 10) -> list[dict]:
    start = yyyymmdd_offset(end_yyyymmdd, -days_back)
    try:
        payload = query_fin_data(
            "/api/v1/tushare/stock/trade-cal",
            {"start_date": start, "end_date": end_yyyymmdd},
        )
        return payload.get("items") or []
    except Exception as exc:  # noqa: BLE001
        print(f"[trade-cal] ERROR: {exc}", flush=True)
        return []


def get_last_5_trade_days(end_yyyymmdd: str) -> list[str]:
    """Pull last 5 actual trading days ending at or before end_yyyymmdd."""
    cal = fetch_trade_cal_recent(end_yyyymmdd, days_back=15)
    open_days = [c["cal_date"] for c in cal if c.get("is_open") and c.get("cal_date", "") <= end_yyyymmdd]
    open_days.sort(reverse=True)
    return open_days[:5]


def fetch_index_5d(ts_code: str, end_yyyymmdd: str) -> dict:
    start = yyyymmdd_offset(end_yyyymmdd, -15)
    try:
        payload = query_fin_data(
            "/api/v1/tushare/index/quote/daily",
            {"ts_code": ts_code, "start_date": start, "end_date": end_yyyymmdd},
        )
        items = payload.get("items") or []
        return {"ts_code": ts_code, "items": items[:5]}
    except Exception as exc:  # noqa: BLE001
        return {"ts_code": ts_code, "error": str(exc)}


def fetch_stock_5d(ts_code: str, end_yyyymmdd: str) -> dict:
    start = yyyymmdd_offset(end_yyyymmdd, -15)
    try:
        payload = query_fin_data(
            "/api/v1/tushare/stock/daily",
            {"ts_code": ts_code, "start_date": start, "end_date": end_yyyymmdd},
        )
        return {"ts_code": ts_code, "items": (payload.get("items") or [])[:5]}
    except Exception as exc:  # noqa: BLE001
        return {"ts_code": ts_code, "error": str(exc)}


def fetch_hk_5d(ts_code: str, end_yyyymmdd: str) -> dict:
    start = yyyymmdd_offset(end_yyyymmdd, -15)
    try:
        payload = query_fin_data(
            "/api/v1/tushare/hk/quote/daily",
            {"ts_code": ts_code, "start_date": start, "end_date": end_yyyymmdd},
        )
        return {"ts_code": ts_code, "items": (payload.get("items") or [])[:5]}
    except Exception as exc:  # noqa: BLE001
        return {"ts_code": ts_code, "error": str(exc)}


def fetch_fund_5d(code: str) -> dict:
    """Use fund-dossier (includes nav_5d) for fund weekly metric."""
    bare = code.split(".")[0]
    try:
        d = query_fin_data("/api/v1/composite/fund-dossier", {"code": bare, "preset": "basic"})
        nav5 = d.get("nav_5d", {})
        portfolio = d.get("portfolio", {})
        return {
            "ts_code": code,
            "latest_nav": nav5.get("latest_nav"),
            "latest_date": nav5.get("latest_date"),
            "items": (nav5.get("items") or [])[:5],
            "portfolio_top": (portfolio.get("items") or [])[:5],
            "portfolio_report_period": portfolio.get("report_period"),
        }
    except Exception as exc:  # noqa: BLE001
        return {"ts_code": code, "error": str(exc)}


def fetch_gold_dossier() -> dict:
    try:
        return query_fin_data("/api/v1/composite/commodity-dossier", {"type": "gold"})
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def fetch_xyyx_basic(end_yyyymmdd: str) -> dict:
    start = yyyymmdd_offset(end_yyyymmdd, -15)
    try:
        payload = query_fin_data(
            "/api/v1/tushare/stock/daily-basic",
            {"ts_code": "000426.SZ", "start_date": start, "end_date": end_yyyymmdd},
        )
        return {"items": (payload.get("items") or [])[:5]}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def fetch_global_news(limit: int = NEWS_LIMIT_FOR_THEME) -> dict:
    try:
        return query_fin_data("/api/v1/aspd/news/global", {"limit": limit})
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "records": []}


# ---- 2026-06-09 新增：筹码集中度（股东户数 + 户均持股）----
def _extract_a_codes_from_dossier(dossier: dict, top_n: int = 5) -> list[tuple[str, str | None]]:
    """从 fund-dossier.portfolio.items 拣前 N 只 A 股 [(bare6, name), ...]。
    Skip 美股/港股/QDII intl 标的。"""
    if not isinstance(dossier, dict):
        return []
    portfolio = dossier.get("portfolio") or {}
    items = portfolio.get("items") or []
    out: list[tuple[str, str | None]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        sym = it.get("symbol") or it.get("ts_code") or ""
        name = it.get("name")
        if not sym:
            continue
        up = str(sym).upper()
        if up.endswith(".SH") or up.endswith(".SZ"):
            bare = up[:-3]
            if bare.isdigit() and len(bare) == 6:
                out.append((bare, name))
        elif sym.isdigit() and len(sym) == 6 and sym[0] in ("0", "3", "6"):
            out.append((sym, name))
        if len(out) >= top_n:
            break
    return out


def fetch_holder_signals(top_n: int = 5) -> dict:
    """筹码集中度信号（基于股东户数 + 户均持股环比）。

    为 014156（A股增强）+ 001302（金银珠宝）+ 持仓 A 股 000426 抓取每只前 N
    重仓股的股东户数历史。同时给"主力吸筹"判断标签。

    判定规则（最近一期）：
      - 户数 qoq_pct < -2% 且 avg_shares_qoq_pct > +2%  → '集中(吸筹)'
      - 户数 qoq_pct > +2% 且 avg_shares_qoq_pct < -2%  → '分散(派发)'
      - 否则 → '稳定'

    Returns:
        {
          "014156.OF": {
            "name": "中证500增强",
            "top5_a_codes": [...],
            "holders": {
              "002558": {
                "name": "...", "latest_date": "2026-03-31",
                "holder_num": 12345, "qoq_pct": -8.1,
                "avg_shares_qoq_pct": 9.2,
                "signal": "集中(吸筹)",
                "history": [{date, holder_num, qoq_pct, avg_shares, avg_shares_qoq_pct}, ...]
              },
            },
          },
          "001302.OF": {...},
          "000426.SZ": {...},   # 持仓本身（不是 top10）
        }
    """
    out: dict = {}
    # 1. 014156 / 001302 拣 top5 A 股
    for fcode, name in [("014156.OF", "中证500增强"), ("001302.OF", "前海开源金银珠宝")]:
        bare = fcode.split(".")[0]
        try:
            d = query_fin_data(
                "/api/v1/composite/fund-dossier", {"code": bare, "preset": "basic"}
            )
        except Exception as exc:  # noqa: BLE001
            out[fcode] = {"name": name, "error": str(exc), "holders": {}}
            continue
        top_a = _extract_a_codes_from_dossier(d, top_n=top_n)
        holders: dict = {}
        for stock_code, stock_name in top_a:
            try:
                res = em_holder_number(stock_code, periods=6)
            except Exception as exc:  # noqa: BLE001
                holders[stock_code] = {"name": stock_name, "error": str(exc)}
                continue
            history = res.get("history") or []
            latest = history[0] if history else None
            entry: dict = {
                "name": stock_name,
                "history": history[:4],   # 最近 4 期已足够说明 QoQ 趋势
            }
            if isinstance(latest, dict):
                qoq = latest.get("qoq_pct")
                avg_qoq = latest.get("avg_shares_qoq_pct")
                entry.update({
                    "latest_date": latest.get("date"),
                    "holder_num": latest.get("holder_num"),
                    "qoq_pct": qoq,
                    "avg_shares_qoq_pct": avg_qoq,
                })
                # 判定信号
                if isinstance(qoq, (int, float)) and isinstance(avg_qoq, (int, float)):
                    if qoq < -2 and avg_qoq > 2:
                        entry["signal"] = "集中(吸筹)"
                    elif qoq > 2 and avg_qoq < -2:
                        entry["signal"] = "分散(派发)"
                    else:
                        entry["signal"] = "稳定"
                else:
                    entry["signal"] = "数据不全"
            holders[stock_code] = entry
        out[fcode] = {
            "name": name,
            "top_n_a_codes": [c for c, _ in top_a],
            "holders": holders,
        }

    # 2. 兴业银锡 000426（直接持仓，价值投资硬看股东户数）
    for stock_code, stock_name in [("000426", "兴业银锡")]:
        try:
            res = em_holder_number(stock_code, periods=6)
        except Exception as exc:  # noqa: BLE001
            out[f"{stock_code}.SZ"] = {"name": stock_name, "error": str(exc)}
            continue
        history = res.get("history") or []
        latest = history[0] if history else None
        entry: dict = {"name": stock_name, "history": history[:4]}
        if isinstance(latest, dict):
            qoq = latest.get("qoq_pct")
            avg_qoq = latest.get("avg_shares_qoq_pct")
            entry.update({
                "latest_date": latest.get("date"),
                "holder_num": latest.get("holder_num"),
                "qoq_pct": qoq,
                "avg_shares_qoq_pct": avg_qoq,
            })
            if isinstance(qoq, (int, float)) and isinstance(avg_qoq, (int, float)):
                if qoq < -2 and avg_qoq > 2:
                    entry["signal"] = "集中(吸筹)"
                elif qoq > 2 and avg_qoq < -2:
                    entry["signal"] = "分散(派发)"
                else:
                    entry["signal"] = "稳定"
            else:
                entry["signal"] = "数据不全"
        out[f"{stock_code}.SZ"] = entry

    return out


# ---- Theme heat counting ----
def count_keywords(news_records: list[dict], keywords: list[str]) -> dict:
    hits: dict[str, int] = {k: 0 for k in keywords}
    sample_titles: list[str] = []
    for rec in news_records:
        title = (rec.get("title") or "") + " " + (rec.get("summary") or "")
        hit_any = False
        for k in keywords:
            if k in title:
                hits[k] += 1
                hit_any = True
        if hit_any and len(sample_titles) < 5:
            sample_titles.append(rec.get("title", ""))
    return {"total_hits": sum(hits.values()), "by_keyword": hits, "sample_titles": sample_titles}


# ---- Compute 5d return ----
def pct_chg_5d(items: list[dict], field: str = "close") -> dict:
    """Items should be DESC by date (latest first). Returns first vs last."""
    if not items or len(items) < 2:
        return {"available": False}
    first = items[0].get(field)
    last = items[-1].get(field)
    if not isinstance(first, (int, float)) or not isinstance(last, (int, float)) or not last:
        return {"available": False}
    pct = (first - last) / last * 100
    return {
        "available": True,
        "latest": first,
        "latest_date": items[0].get("trade_date") or items[0].get("nav_date"),
        "earliest": last,
        "earliest_date": items[-1].get("trade_date") or items[-1].get("nav_date"),
        "pct_change": round(pct, 2),
    }


def nav_pct_chg(items: list[dict]) -> dict:
    """fund nav uses unit_nav field."""
    return pct_chg_5d(items, field="unit_nav")


# ---- Thesis-tracker tri-color flag ----
def compute_thesis_flags(weekly: dict) -> list[dict]:
    """Per-holding: simple tri-color flag based on weekly move + triggers."""
    flags = []

    # 014156 (核心) — 仅看基金净值周度
    f_014156 = weekly["funds"]["014156.OF"]
    pct = f_014156.get("week_pct", {}).get("pct_change") if isinstance(f_014156, dict) else None
    flags.append({
        "code": "014156.OF",
        "name": "中证500增强",
        "weekly_pct": pct,
        "flag": _flag_by_pct(pct),
        "note": "核心 β+α 标的，看周度跟踪误差，季度复盘 vs 中证500",
    })

    # 黄金
    gold = weekly["gold"]
    gold_usd = None
    rt = gold.get("realtime_intl") if isinstance(gold, dict) else None
    if isinstance(rt, dict):
        gold_usd = rt.get("current_price")
    g_flag = "GREEN"
    g_note = "未取得伦敦金"
    if isinstance(gold_usd, (int, float)):
        diff = (gold_usd - GOLD_COST_USD) / GOLD_COST_USD * 100
        if gold_usd <= GOLD_REDUCE_USD:
            g_flag = "RED"
        elif gold_usd <= GOLD_ADD_USD:
            g_flag = "YELLOW"
        else:
            g_flag = "GREEN"
        g_note = f"现价 ${gold_usd:.2f} vs cost ${GOLD_COST_USD:.0f}（{diff:+.1f}%）"
    flags.append({"code": "GOLD", "name": "黄金", "weekly_pct": None, "flag": g_flag, "note": g_note})

    # 001302 — NAV ladder
    f_1302 = weekly["funds"]["001302.OF"]
    nav_1302 = f_1302.get("latest_nav") if isinstance(f_1302, dict) else None
    pct_1302 = f_1302.get("week_pct", {}).get("pct_change") if isinstance(f_1302, dict) else None
    if isinstance(nav_1302, (int, float)):
        hits = [l for l, t in NAV_001302_LADDER if nav_1302 >= t]
        flag = "RED" if len(hits) >= 3 else "YELLOW" if hits else "GREEN"
        note = f"净值 {nav_1302:.3f} 已触发 {len(hits)} 档"
    else:
        flag, note = "GREEN", "未取得净值"
    flags.append({"code": "001302.OF", "name": "前海开源金银珠宝", "weekly_pct": pct_1302, "flag": flag, "note": note})

    # 016665 / 021277 (AI 卫星基金) — 按周度涨跌打 flag
    for code, name in [("016665.OF", "天弘高端制造"), ("021277.OF", "广发全球精选")]:
        f = weekly["funds"].get(code, {})
        pct = f.get("week_pct", {}).get("pct_change") if isinstance(f, dict) else None
        flags.append({
            "code": code,
            "name": name,
            "weekly_pct": pct,
            "flag": _flag_by_pct(pct),
            "note": "AI 卫星 — 主题匹配度需季报披露后人工核",
        })

    # 港股 00700 / 02722 — 用 hk_pe_ttm + hk_fundamental_fallback 补强 note
    for code, name in [("00700.HK", "腾讯控股"), ("02722.HK", "重庆机电")]:
        h = weekly["hk"].get(code, {})
        pct = h.get("week_pct", {}).get("pct_change") if isinstance(h, dict) else None
        latest_close = None
        if isinstance(h, dict) and h.get("items"):
            first = h["items"][0]
            if isinstance(first, dict):
                latest_close = first.get("close")

        # 港股 PE-TTM
        pe_info = None
        try:
            pe_info = hk_pe_ttm(code, price=latest_close)
        except Exception as exc:  # noqa: BLE001
            pe_info = {"error": f"hk_pe_ttm_failed: {exc}"}

        # 财务 fallback
        fund_info = None
        try:
            fund_info = hk_fundamental_fallback(code, name=name)
        except Exception as exc:  # noqa: BLE001
            fund_info = {"error": f"fallback_failed: {exc}"}

        note_parts: list[str] = []
        if isinstance(pe_info, dict) and isinstance(pe_info.get("pe_ttm"), (int, float)):
            note_parts.append(
                f"PE-TTM={pe_info['pe_ttm']:.2f}（eps_ttm={pe_info.get('eps_ttm')} @ {pe_info.get('eps_end_date')}）"
            )
        elif isinstance(pe_info, dict) and pe_info.get("error"):
            note_parts.append(f"PE-TTM 不可用（{pe_info.get('error')}）")

        if isinstance(fund_info, dict):
            if fund_info.get("error") == "hk_fundamentals_sparse":
                note_parts.append("Tushare 港股财务覆盖稀疏，需手工去披露易补")
            elif fund_info.get("operate_income_yoy") is not None:
                note_parts.append(
                    f"营收同比 {fund_info.get('operate_income_yoy')}%，归母净利同比 {fund_info.get('holder_profit_yoy')}%"
                )

        if not note_parts:
            note_parts.append("AI 卫星 — 季报后追 thesis")

        flags.append({
            "code": code,
            "name": name,
            "weekly_pct": pct,
            "flag": _flag_by_pct(pct),
            "pe_ttm": pe_info.get("pe_ttm") if isinstance(pe_info, dict) else None,
            "fundamentals": fund_info,
            "note": " | ".join(note_parts),
        })

    # 000426 兴业银锡
    xy = weekly["a_share"].get("000426.SZ", {})
    pct = xy.get("week_pct", {}).get("pct_change") if isinstance(xy, dict) else None
    basic = weekly.get("xyyx_basic", {}).get("items", [])
    pe_ttm = None
    if basic and isinstance(basic[0], dict):
        pe_ttm = basic[0].get("pe_ttm")
    pe_flag = "GREEN"
    pe_note = "PE 不可用"
    if isinstance(pe_ttm, (int, float)):
        if pe_ttm > XYYX_PE_HIGH:
            pe_flag = "RED"
            pe_note = f"PE-TTM {pe_ttm:.2f} 高于 {XYYX_PE_HIGH}（高估警示）"
        elif pe_ttm < XYYX_PE_LOW:
            pe_flag = "GREEN"
            pe_note = f"PE-TTM {pe_ttm:.2f} 低于 {XYYX_PE_LOW}（低估）"
        else:
            pe_flag = "GREEN"
            pe_note = f"PE-TTM {pe_ttm:.2f} 在合理区间 {XYYX_PE_LOW}-{XYYX_PE_HIGH}"
    combined_flag = _stricter(pe_flag, _flag_by_pct(pct))
    flags.append({
        "code": "000426.SZ",
        "name": "兴业银锡",
        "weekly_pct": pct,
        "flag": combined_flag,
        "note": pe_note,
    })

    return flags


def _flag_by_pct(pct: float | None) -> str:
    if pct is None:
        return "GREEN"
    if abs(pct) <= 5:
        return "GREEN"
    if abs(pct) <= 15:
        return "YELLOW"
    return "RED"


def _stricter(a: str, b: str) -> str:
    rank = {"GREEN": 0, "YELLOW": 1, "RED": 2}
    return a if rank[a] >= rank[b] else b


def compute_risk_exposure(flags: list[dict]) -> dict:
    """Crude AI vs Gold exposure estimate based on names."""
    ai_codes = {"00700.HK", "02722.HK", "016665.OF", "021277.OF"}
    gold_codes = {"GOLD", "001302.OF", "000426.SZ"}
    core_codes = {"014156.OF"}
    return {
        "ai_satellite_codes": sorted(ai_codes),
        "precious_metal_codes": sorted(gold_codes),
        "core_codes": sorted(core_codes),
        "ai_count": len(ai_codes),
        "precious_count": len(gold_codes),
        "_note": "权重比例需手动核对——本字段只列代码集合，便于人工估算",
    }


# ---- Prompt build ----
def build_prompt(sunday_iso: str, last_5_days: list[str], data: dict, flags: list[dict], themes: dict, exposure: dict) -> str:
    weekly_str = trim(data["weekly"])
    flags_str = trim(flags)
    themes_str = trim(themes)
    exposure_str = trim(exposure)
    gold_str = trim(data["gold"])
    # holder_signals 较大（~14k chars），明显提高上限以避免截断关键 QoQ 数据
    holder_str = trim(data.get("holder_signals", {}), max_chars=15000)
    capital_weekly_str = trim(data.get("capital_flow_weekly", {}), max_chars=8000)

    return (
        f"你是中长期价值投资 portfolio 跟踪助理。今日 {sunday_iso}（周日），需做**本周周复盘**。\n"
        f"本周交易日（按 DESC）：{', '.join(last_5_days)}。\n"
        "请基于下方真实数据生成**周复盘报告**。\n\n"
        "## 写作铁律\n"
        "- 总字数 ≤ 2400 字（中文计字），结构紧凑\n"
        "- 至少 5 张 markdown 表（邮件 HTML 渲染好）\n"
        "- **绝对不要**出现接口名、字段路径、数据源代号（dossier、capital_flow_weekly、holder_signals、Tushare、东财、a-stock-data 等）\n"
        "- **数据缺失或为空直接跳过**，不要写「数据不可用」「暂无」「待补」之类的占位\n"
        "- 数字禁止编造\n"
        "- **降幻铁律**：(1) **严禁外推因果链**——「AI 命中次数高」**不等于**「AI 主题已成主线」，除非有持仓表现/资金流佐证才能下定性结论；(2) **严禁把单周趋势夸大成长期判断**——「南向 5 日净买 +100 亿」只说本周事实，不要扩成「外资持续加仓港股」（5 天 ≠ 长期）；(3) **触发位 / 三色 flag 升降级**必须明确来自上方计算好的字段，不要根据感觉重新判定；(4) **下周关注**只能基于已知日历（财报披露日 / 数据公布日）和触发位距离，不写「下周关注 AI 行情」这种没有时间锚的猜测\n\n"
        "## 结构（按此顺序）\n"
        "   ## 一、本周总览（1 段，3-5 句话）\n"
        "   ## 二、持仓周度表现（表 1）\n"
        "     表头：代码 | 名称 | 最新价/净值 | 周涨跌% | 三色 flag | 关键观察\n"
        "   ## 三、论点档案追踪（表 2）\n"
        "     按 theses.md 关键 KPI 逐只对照，每只 1-2 句话说明论点是否仍成立\n"
        "     表头：代码 | 论点核心 | 本周触发位/失败条件检查 | 结论\n"
        "   ## 四、主题热度评估（数据来自全球新闻关键词命中）\n"
        "     - AI 主题：命中次数 + 1 句话**事实级**总结（如「本周 AI 相关新闻命中 32 次」）。**严禁**写「AI 主题加速形成主线」「市场对 AI 共识增强」这类外推，除非 014156/016665 等 AI 相关持仓本周涨幅排前 30% 才能下结论\n"
        "     - 贵金属主题：命中次数 + 1 句话事实总结。同样禁止把「关键词命中」等同于「市场主线」\n"
        "   ## 五、筹码集中度信号（表 3，~200-300 字）\n"
        "     基于股东户数环比 + 户均持股环比，逐只判断 014156 + 002207 top5 重仓股 + 兴业银锡 000426 是主力吸筹（集中）还是派发（分散）。\n"
        "     表头：代码 | 名称 | 报告期 | 户数 QoQ% | 户均持股 QoQ% | 信号 | 备注\n"
        "     重点关注 signal=「集中(吸筹)」的标的 — 户数减少+户均持股升 = 长线吸筹信号 ✅\n"
        "   ## 六、周度资金趋势（**~300-400 字 + 2 张表**）\n"
        "     **两张表**：\n"
        "     - 表 4（南北向资金 5d）表头：方向 | 今日 | 5日累计 | 趋势判断（持续流入🟢/震荡🟡/持续流出🔴）\n"
        "       南向 5d 累计 > +100 亿 = 🟢持续流入；-50 至 +100 = 🟡震荡；< -50 = 🔴持续流出。\n"
        "     - 表 5（行业累计强弱 15d）表头：行业 | 累计涨幅% | 状态\n"
        "       基于 15 日累计涨幅给 top5 强势和 top5 弱势。\n"
        "     段尾给 1 句话：北向 top10 频次高的 1-2 只标的 — 体现资金持续偏好。\n"
        "     **重点对照你的持仓板块**：兴业银锡=有色金属/小金属 / 014156=中证500 / 016665+021277=AI高端制造 / 001302=贵金属 / 腾讯=互联网。\n"
        "   ## 七、风险暴露（表 6）\n"
        "     表头：主题 | 持仓代码集合 | 占组合大致比例（写「需人工核」即可） | 集中度评价\n"
        "   ## 八、下周关注\n"
        "     - 已知的财报/经济数据（基于常识与持仓节奏，如腾讯下次财报、美国 CPI 公布等可推断的）。**必须有具体日期或时间窗**（如「腾讯 Q1 财报预计 5 月中下旬」），不写「下周关注科技股财报」这种没有锚点的笼统话\n"
        "     - 触发位逼近的标的（明确列出距离）。**只列**上文计算好的 `_distance_to_trigger` 或类似字段；如果距离 > 10% 不要列入「逼近」\n"
        "     - **严禁**写「下周关注地缘风险」「关注美联储动向」这类常年都成立的废话\n"
        "   ## 八-bis、公募基金重叠度（表 6-bis，2026-06-12 新增）\n"
        "     - 列出 hits ≥ 2 的共识股（多只基金重仓的标的），引用 `fund_overlap.top_consensus` 字段\n"
        "     - 风险标识：risk_flag=HIGH 时强调「暴露集中」并建议调整\n"
        "     - 表头：股票代码 | 命中基金数 | 总权重% | 风险评价\n"
        "     - 若 risk_flag=LOW 且 n_consensus_stocks ≤ 2，1 句话写「重叠度健康」即可\n"
        "   ## 九、结论与操作\n"
        "     - 三色 flag 升级/降级的标的\n"
        "     - 筹码集中度信号触发的潜在加仓 watch\n"
        "     - 资金面（南北向 + 行业趋势）对持仓的支撑/警示\n"
        "     - 是否需要 thesis-tracker 深度评估\n"
        "   ## 十、未来 3 周事件日历（2026-06-12 新增，必含）\n"
        "     - 引用 `watchlist_calendar.events` 数据块\n"
        "     - 表头：日期 | 代码 | 事件类型 | 细节\n"
        "     - **必须按 event_date 升序**\n"
        "     - 业绩预告 / 业绩快报 / 限售解禁 / 分红除权除息 / 重要公告 都列\n"
        "     - 若窗口内无事件，本段写「未来 3 周持仓相关事件较少」即可\n"
        "   ## 十-tris、黄金中长期论据（2026-06-15 新增，仅在持有黄金时写）\n"
        "     - **金银比** `gold_context.gold_silver_ratio.current_ratio`：50-80 正常，<50 牛市顶预警，>80 衰退预期\n"
        "     - **金价分位** `gold_context.price_percentile.pct_in_window`：在 3 年窗口的百分位，>80 高位需谨慎\n"
        "     - **美 10Y TIPS 实际利率** `gold_context.real_rate_tips_10y`：与金价负相关，高分位 = 金价压力\n"
        "     - **CFTC COMEX 黄金非商业净多** `gold_context.cftc_cot_gold`（周报）：\n"
        "       - net 分位 > 80 = 投机多头拥挤，反向风险升；< 20 = 资金回避，逆向值博\n"
        "       - **关键洞察**：若价格高位但 CFTC 净多不高，说明上涨非投机驱动（央行 / 实物 / 美元贬值预期），质量信号\n"
        "     - **001302 跟金价 90 日相关性** `gold_context.fund_tracking.corr_90d`：判断基金是否纯实物跟踪\n"
        "       - 相关 ≥0.85 = 跟踪紧密；0.6-0.85 = 含黄金股暴露；<0.6 = 主投黄金股，与金价跟踪弱\n"
        "     - **综合 macro_flag**：MACRO_BULLISH / MACRO_NEUTRAL / MACRO_CAUTIOUS\n"
        "     - 这 5 层是\"金价基本面\"的中长期锚，不是日内信号\n"
        "   ## 十-bis、沪金溢价 + AU 持仓 OI Δ（2026-06-15 新增，仅在持有黄金时写）\n"
        "     - **spread**：引用 `gold_spread.spread.spread_usd_per_oz`（主信号，Au99.99 现货 vs hf_XAU 现货）\n"
        "       - 正常区间 ±3 USD/oz；> +10 = 高溢价（国内需求强 / 看涨）；< -5 = 折价（套利）\n"
        "       - **明确标注**这是「现货-现货」口径，不是「期货-现货」（fut_spread_ref 仅作参考，含 contango）\n"
        "     - **OI Δ**：引用 `gold_spread.oi_summary.flag` + `note`（多空双减 = 出清，多增空减 = 看涨共识）\n"
        "       - SHFE 黄金 fut_holding 只有「期货公司 / 非期货」两类聚合，OI 信号本质看 oi_chg 方向\n"
        "     - **如果**两者都是 NORMAL/DELEVERAGING/缺失，1 句话「沪金无异常溢价、持仓平稳」即可；不展开\n"
        "   ## 十一、附录·数据采集\n"
        "     允许在此段列技术性元信息（数据源命中情况、口径说明等）；没有就跳过\n\n"
        "## 输出格式\n"
        "- 不要前缀，不要 H1，直接从 ## 二 开头之前用一段总览\n\n"
        "=== 本周持仓 + 大盘数据 ===\n"
        f"{weekly_str}\n\n"
        "=== 三色 flag（已计算）===\n"
        f"{flags_str}\n\n"
        "=== 主题热度（关键词命中）===\n"
        f"{themes_str}\n\n"
        "=== 风险暴露分组 ===\n"
        f"{exposure_str}\n\n"
        "=== 黄金 commodity dossier ===\n"
        f"{gold_str}\n\n"
        "=== 筹码集中度信号 (a-stock-data 独家：股东户数 + 户均持股环比) ===\n"
        f"{holder_str}\n\n"
        "=== 周度资金趋势（南北向 5d + 行业累计 15d + 北向 top10 频次）===\n"
        f"{capital_weekly_str}\n\n"
        "=== 公募基金重叠度（4 只持仓基金 top10 交集，2026-06-12 新增）===\n"
        f"{trim(data.get('fund_overlap', {}), max_chars=3000)}\n\n"
        "=== 未来 3 周持仓事件日历（业绩预告 / 解禁 / 分红 / 公告，2026-06-12 新增）===\n"
        f"{trim(data.get('watchlist_calendar', {}), max_chars=3000)}\n\n"
        "=== 沪金溢价 + AU 持仓 OI Δ（Au99.99 现货 vs hf_XAU 现货，2026-06-15 新增）===\n"
        f"{trim(data.get('gold_spread', {}), max_chars=2000)}\n\n"
        "=== 黄金中长期论据（金银比 + 价格分位 + 实际利率 + 基金跟踪，2026-06-15 新增）===\n"
        f"{trim(data.get('gold_context', {}), max_chars=2500)}\n"
    )


# ---- Persist ----
def write_report(date_str: str, body_md: str, meta: dict) -> Path:
    reports_dir = project_root() / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"{date_str}-weekly.md"
    body = (
        f"# Portfolio Weekly Review — {date_str}\n\n"
        f"**Generated**: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"**Backend**: {meta.get('backend')} ({meta.get('elapsed', 0):.1f}s)\n"
        f"**Mail**: to={meta.get('mail_to')} ok={meta.get('mail_ok')} simulated={meta.get('mail_simulated')}\n\n"
        "---\n\n"
        f"{body_md.strip()}\n\n"
        "---\n\n"
        "## 数据采集元信息\n\n"
        f"- 本周交易日: {meta.get('last_5_days')}\n"
        f"- 数据摘要: `{json.dumps(meta.get('data_summary'), ensure_ascii=False)}`\n"
        f"- 主题热度: `{json.dumps(meta.get('themes_summary'), ensure_ascii=False)}`\n"
    )
    path.write_text(body, encoding="utf-8")
    return path


def write_session_summary(date_str: str, brief_head: str, flags: list[dict], themes: dict) -> Path:
    sessions_dir = project_root() / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    path = sessions_dir / f"{date_str}-weekly.md"
    flag_lines = []
    for f in flags:
        emoji = {"GREEN": "🟢", "YELLOW": "🟡", "RED": "🔴"}.get(f.get("flag", "GREEN"), "🟢")
        flag_lines.append(f"- {emoji} {f.get('code')} {f.get('name')}: {f.get('note', '')}")
    body = (
        f"# Weekly Session Summary — {date_str}\n\n"
        f"## 三色 flag 速览\n"
        + "\n".join(flag_lines)
        + "\n\n## 主题热度\n"
        f"- AI 命中: {themes.get('ai', {}).get('total_hits', 0)}\n"
        f"- 贵金属命中: {themes.get('gold', {}).get('total_hits', 0)}\n\n"
        f"## 报告前 200 字\n\n{brief_head[:200]}\n"
    )
    path.write_text(body, encoding="utf-8")
    return path


def main() -> int:
    overall_t0 = time.time()
    today_iso = yyyy_mm_dd()
    today_yyyymmdd = yyyymmdd()

    print(f"[1/8] Resolving last 5 trading days (anchor={today_yyyymmdd}) ...", flush=True)
    last_5 = get_last_5_trade_days(today_yyyymmdd)
    if not last_5:
        # fallback if calendar broken
        last_5 = [yyyymmdd_offset(today_yyyymmdd, -i) for i in range(0, 5)]
        print(f"      ⚠️  calendar fallback: {last_5}", flush=True)
    else:
        print(f"      ✅ trading days: {last_5}", flush=True)
    end_yyyymmdd = last_5[0]  # latest trade day

    print("[2/8] Fetching index 5d ...", flush=True)
    indices = {
        "中证500": fetch_index_5d("000905.SH", end_yyyymmdd),
        "上证": fetch_index_5d("000001.SH", end_yyyymmdd),
        "恒生指数": fetch_index_5d("HSI.HI", end_yyyymmdd),  # may fail; fine
    }
    for k, v in indices.items():
        if isinstance(v, dict) and v.get("items"):
            v["week_pct"] = pct_chg_5d(v["items"], "close")

    print("[3/8] Fetching A-share 5d (000426 兴业银锡) ...", flush=True)
    a_share: dict = {}
    for code, _, _ in A_SHARE_HOLDINGS:
        d = fetch_stock_5d(code, end_yyyymmdd)
        if d.get("items"):
            d["week_pct"] = pct_chg_5d(d["items"], "close")
        a_share[code] = d
    xyyx_basic = fetch_xyyx_basic(end_yyyymmdd)

    print("[4/8] Fetching HK 5d (00700, 02722) ...", flush=True)
    hk: dict = {}
    for code, _, _ in HK_HOLDINGS:
        d = fetch_hk_5d(code, end_yyyymmdd)
        if d.get("items"):
            d["week_pct"] = pct_chg_5d(d["items"], "close")
        hk[code] = d

    print("[5/8] Fetching fund 5d NAV (4 funds via fund-dossier) ...", flush=True)
    funds: dict = {}
    for code, _, _ in FUND_HOLDINGS:
        d = fetch_fund_5d(code)
        if d.get("items"):
            d["week_pct"] = nav_pct_chg(d["items"])
        funds[code] = d

    print("[6/8] Fetching gold + global news ...", flush=True)
    gold = fetch_gold_dossier()
    news = fetch_global_news()
    news_records = news.get("records", []) if isinstance(news, dict) else []
    themes = {
        "ai": count_keywords(news_records, AI_KEYWORDS),
        "gold": count_keywords(news_records, GOLD_KEYWORDS),
        "news_count": len(news_records),
    }
    print(f"      news={len(news_records)} ai_hits={themes['ai']['total_hits']} gold_hits={themes['gold']['total_hits']}", flush=True)

    # 2026-06-09: 周度资金流向（南北向 5d + 周度行业累计 + 北向 top10 频次）
    print("[6.4/8] Fetching weekly capital flow (north/south 5d + sector consistency) ...", flush=True)
    try:
        capital_weekly_ns = capital_flow_north_south(days=5, end_yyyymmdd=end_yyyymmdd)
    except Exception as exc:  # noqa: BLE001
        print(f"      weekly north/south failed (graceful): {exc}", flush=True)
        capital_weekly_ns = {"error": str(exc)}
    try:
        capital_weekly_trend = capital_flow_weekly_sector_consistency(days=15)
    except Exception as exc:  # noqa: BLE001
        print(f"      weekly sector consistency failed (graceful): {exc}", flush=True)
        capital_weekly_trend = {"error": str(exc)}
    ns_today = capital_weekly_ns.get("south", {}).get("today", {}) if isinstance(capital_weekly_ns, dict) else {}
    print(
        f"      weekly cf: south_today_net={ns_today.get('net_yi')}亿 "
        f"south_5d_cum={capital_weekly_ns.get('south', {}).get('cumulative_net_yi') if isinstance(capital_weekly_ns, dict) else None}亿 "
        f"trend_up_count={len(capital_weekly_trend.get('trend_up_industries', []) or [])} "
        f"north_freq_count={len(capital_weekly_trend.get('north_top_stocks_frequency', []) or [])}",
        flush=True,
    )

    # 2026-06-12: 基金重叠度 + 持仓事件日历
    print("[6.45/8] Fetching fund-overlap + watchlist-calendar ...", flush=True)
    try:
        fund_overlap = query_fin_data(
            "/api/v1/composite/fund-overlap",
            {"codes": "001302,014156,016665,011609"},
        )
    except Exception as exc:  # noqa: BLE001
        print(f"      fund_overlap failed (graceful): {exc}", flush=True)
        fund_overlap = {"error": str(exc)}
    try:
        watchlist_calendar = query_fin_data(
            "/api/v1/composite/watchlist-calendar",
            {
                "codes": "000426.SZ,00700.HK,02722.HK,00285.HK,01357.HK,03396.HK,01907.HK,01347.HK,00981.HK",
                "days": 21,  # 周报往后看 3 周
            },
        )
    except Exception as exc:  # noqa: BLE001
        print(f"      watchlist_calendar failed (graceful): {exc}", flush=True)
        watchlist_calendar = {"error": str(exc)}
    s = fund_overlap.get("summary", {}) if isinstance(fund_overlap, dict) else {}
    wc_s = watchlist_calendar.get("summary", {}) if isinstance(watchlist_calendar, dict) else {}
    print(
        f"      fund_overlap: consensus={s.get('n_consensus_stocks')} max_hits={s.get('max_consensus_hits')} risk={s.get('risk_flag')}",
        flush=True,
    )
    print(f"      watchlist_calendar: events={wc_s.get('total_events')} types={wc_s.get('event_types')}", flush=True)

    # 2026-06-15: 沪金 vs 伦敦金价差 + AU 持仓 OI Δ（仅在持有黄金资产时有用）
    print("[6.46/8] Fetching gold-spread (沪金溢价 + AU 持仓 OI Δ)...", flush=True)
    try:
        gold_spread = query_fin_data("/api/v1/composite/gold-spread", {})
    except Exception as exc:  # noqa: BLE001
        print(f"      gold_spread failed (graceful): {exc}", flush=True)
        gold_spread = {"error": str(exc)}
    gs_sum = gold_spread.get("summary", {}) if isinstance(gold_spread, dict) else {}
    print(f"      gold_spread: spread_flag={gs_sum.get('spread_flag')} oi_flag={gs_sum.get('oi_flag')}", flush=True)

    # 2026-06-15: 黄金中长期论据（金银比 + 价格分位 + 实际利率 + 基金跟踪）
    print("[6.47/8] Fetching gold-context (金银比 + 价格分位 + 实际利率 + 001302 跟踪)...", flush=True)
    try:
        gold_context = query_fin_data("/api/v1/composite/gold-context", {})
    except Exception as exc:  # noqa: BLE001
        print(f"      gold_context failed (graceful): {exc}", flush=True)
        gold_context = {"error": str(exc)}
    gc_sum = gold_context.get("summary", {}) if isinstance(gold_context, dict) else {}
    print(f"      gold_context: macro={gc_sum.get('macro_flag')} bull={gc_sum.get('bull_count')} bear={gc_sum.get('bear_count')}", flush=True)

    # 2026-06-09: 筹码集中度信号（a-stock-data 独家：股东户数 + 户均持股 QoQ）
    print("[6.5/8] Fetching holder-number signals (014156 / 001302 top5 + 000426) ...", flush=True)
    try:
        holder_signals = fetch_holder_signals(top_n=5)
    except Exception as exc:  # noqa: BLE001
        print(f"      holder signals failed (graceful): {exc}", flush=True)
        holder_signals = {"error": str(exc)}
    # 统计有效 signal 数
    sig_count = 0
    for v in holder_signals.values():
        if isinstance(v, dict):
            if v.get("signal"):
                sig_count += 1
            for hv in (v.get("holders") or {}).values():
                if isinstance(hv, dict) and hv.get("signal"):
                    sig_count += 1
    print(f"      holder signals: {sig_count} stocks with signal labels", flush=True)

    weekly = {
        "indices": indices,
        "a_share": a_share,
        "hk": hk,
        "funds": funds,
        "trade_days": last_5,
    }
    data = {
        "weekly": weekly,
        "xyyx_basic": xyyx_basic,
        "gold": gold,
        "holder_signals": holder_signals,
        "capital_flow_weekly": {
            "north_south_5d": capital_weekly_ns,
            "trend_consistency": capital_weekly_trend,
        },
        "fund_overlap": fund_overlap,
        "watchlist_calendar": watchlist_calendar,
        "gold_spread": gold_spread,
        "gold_context": gold_context,
    }

    print("[7/8] Computing thesis flags + risk exposure + building prompt ...", flush=True)
    flags = compute_thesis_flags({**weekly, "xyyx_basic": xyyx_basic, "gold": gold})
    exposure = compute_risk_exposure(flags)
    prompt = build_prompt(today_iso, last_5, data, flags, themes, exposure)
    print(f"      prompt length: {len(prompt)} chars; flag summary: {[(f['code'], f['flag']) for f in flags]}", flush=True)

    print("[8/8] Calling LLM + writing reports + mail ...", flush=True)
    llm = call_llm(prompt)
    if not llm["ok"]:
        print(f"      ❌ LLM failed. attempts={llm['attempts']}", flush=True)
        print(f"      stderr head: {llm['stderr'][:300]!r}", flush=True)
        return 2
    backend = llm["backend"]
    body_md = llm["content"]
    elapsed = llm["elapsed"]
    print(f"      ✅ {backend} ok in {elapsed:.1f}s ({len(body_md)} chars)", flush=True)

    # 统计 holder_signals 里的吸筹/派发信号
    holder_concentrate = 0
    holder_disperse = 0
    for v in holder_signals.values():
        if isinstance(v, dict):
            if v.get("signal") == "集中(吸筹)":
                holder_concentrate += 1
            elif v.get("signal") == "分散(派发)":
                holder_disperse += 1
            for hv in (v.get("holders") or {}).values():
                if isinstance(hv, dict):
                    if hv.get("signal") == "集中(吸筹)":
                        holder_concentrate += 1
                    elif hv.get("signal") == "分散(派发)":
                        holder_disperse += 1

    data_summary = {
        "hk_ok": sum(1 for v in hk.values() if "error" not in v),
        "funds_ok": sum(1 for v in funds.values() if "error" not in v),
        "indices_ok": sum(1 for v in indices.values() if "error" not in v),
        "gold_ok": "error" not in gold,
        "news_count": len(news_records),
        "holder_concentrate_signals": holder_concentrate,
        "holder_disperse_signals": holder_disperse,
        "cf_south_cum_5d_yi": (
            capital_weekly_ns.get("south", {}).get("cumulative_net_yi")
            if isinstance(capital_weekly_ns, dict) else None
        ),
        "cf_north_today_yi": (
            capital_weekly_ns.get("north", {}).get("today", {}).get("top10_total_amount_yi")
            if isinstance(capital_weekly_ns, dict) else None
        ),
        "cf_trend_up_count": len(capital_weekly_trend.get("trend_up_industries", []) or []) if isinstance(capital_weekly_trend, dict) else 0,
        "cf_north_top_freq_count": len(capital_weekly_trend.get("north_top_stocks_frequency", []) or []) if isinstance(capital_weekly_trend, dict) else 0,
    }
    themes_summary = {
        "ai_hits": themes["ai"]["total_hits"],
        "gold_hits": themes["gold"]["total_hits"],
    }
    meta = {
        "backend": backend,
        "elapsed": elapsed,
        "last_5_days": last_5,
        "data_summary": data_summary,
        "themes_summary": themes_summary,
        "mail_to": MAIL_TO,
    }
    report_path = write_report(today_iso, body_md, meta | {"mail_ok": None, "mail_simulated": None})
    print(f"      report saved: {report_path}", flush=True)

    subject = f"[资金流向新增][周复盘 {today_iso}] 投资组合周度复盘"
    body = (
        f"{body_md}\n\n"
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
    write_report(today_iso, body_md, meta)

    # DingTalk 推送（2026-06-10 新增）
    try:
        from common import push_dingtalk
        dt = push_dingtalk(
            title=f"投资简报｜周复盘 {today_iso}",
            body_md=f"# 📊 投资简报｜周复盘 {today_iso}\n\n{body_md}\n\n---\n_自动推送 by portfolio-tracker cron_",
        )
        print(f"      dingtalk: {dt}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"      dingtalk exception (graceful): {exc}", flush=True)

    session_path = write_session_summary(today_iso, body_md, flags, themes)
    print(f"      session summary saved: {session_path}", flush=True)

    print("\n===== WEEKLY (head 400 chars) =====", flush=True)
    print(body_md[:400], flush=True)
    print("===== END =====", flush=True)
    print(f"\nTotal elapsed: {time.time() - overall_t0:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
