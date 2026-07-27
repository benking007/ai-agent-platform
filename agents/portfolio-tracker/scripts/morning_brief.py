#!/usr/bin/env python3
"""Portfolio Tracker - 早盘简报脚本.

Flow:
  1. Trading-day check via fin-data trade-cal (skip weekends/holidays).
  2. Pull dossiers for key holdings (Tencent 00700, Chongqing-Mechinery 02722).
  3. Pull commodity gold dossier (USD/oz vs cost basis triggers).
  4. Pull overnight global news headlines (5-10 items, last 12h).
  5. Compute trigger-position flags (gold 4350/4000/3700; 001302 NAV 2.55/2.69/2.85).
  6. Build a structured prompt and ask LLM to generate <= 600-char brief.
  7. Persist to reports/{date}-morning.md.
  8. Optionally email to ben.wangzj@gmail.com (subject "[早盘 YYYY-MM-DD] 资产配置简报").

Designed to be idempotent + safe to retry. Prints progress for cron logs.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

# Make sibling common.py importable when run via cron / arbitrary cwd
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    call_llm,
    project_root,
    query_fin_data,
    send_mail,
    yyyy_mm_dd,
    yyyymmdd,
)

MAIL_TO = "ben.wangzj@gmail.com"
PROMPT_MAX_DOSSIER_CHARS = 4500  # per dossier
NEWS_LIMIT = 10

# Triggers: keep aligned with holdings.yaml & MEMORY.md
GOLD_COST_USD = 4350.0
GOLD_ADD_USD = 4000.0
GOLD_REDUCE_USD = 3700.0
NAV_001302_TRIGGERS = [
    ("减仓 1/3 (修复一半)", 2.55),
    ("再减 1/3 (回到起跌)", 2.69),
    ("清剩余 (创新高)", 2.85),
]


def is_trading_day(date_str_yyyymmdd: str) -> tuple[bool, dict]:
    """Returns (is_open, raw_payload)."""
    try:
        payload = query_fin_data(
            "/api/v1/tushare/stock/trade-cal",
            {"start_date": date_str_yyyymmdd, "end_date": date_str_yyyymmdd},
        )
    except Exception as exc:  # noqa: BLE001
        # Defensive: if calendar query fails, assume trading and let downstream surface errors
        print(f"[trade-cal] ERROR: {exc} — assuming trading day")
        return True, {"error": str(exc)}
    items = payload.get("items") or []
    if not items:
        print(f"[trade-cal] empty items for {date_str_yyyymmdd} — assuming trading day")
        return True, payload
    return bool(items[0].get("is_open")), payload


def trim_dossier(d: dict, max_chars: int = PROMPT_MAX_DOSSIER_CHARS) -> str:
    """Stringify + trim for prompt safety."""
    s = json.dumps(d, ensure_ascii=False, indent=2)
    if len(s) > max_chars:
        s = s[:max_chars] + "\n... [truncated]"
    return s


def fetch_holdings_data() -> dict:
    """Pull all data we need for the morning brief."""
    data: dict = {}

    # Tencent
    try:
        data["tencent"] = query_fin_data(
            "/api/v1/composite/hk-stock-dossier", {"code": "00700", "preset": "basic"}
        )
    except Exception as exc:  # noqa: BLE001
        data["tencent"] = {"error": str(exc)}

    # Chongqing Mechinery
    try:
        data["chongqing_mechinery"] = query_fin_data(
            "/api/v1/composite/hk-stock-dossier", {"code": "02722", "preset": "basic"}
        )
    except Exception as exc:  # noqa: BLE001
        data["chongqing_mechinery"] = {"error": str(exc)}

    # Gold
    try:
        data["gold"] = query_fin_data("/api/v1/composite/commodity-dossier", {"type": "gold"})
    except Exception as exc:  # noqa: BLE001
        data["gold"] = {"error": str(exc)}

    # Global news (overnight / latest) — 拉够样本量给 news_processor 过滤
    try:
        raw = query_fin_data("/api/v1/aspd/news/global", {"limit": 80})
        data["news_raw"] = raw  # 保留原始用于 debug / 备查
        # 过滤 + 打主题标签 + 按持仓相关度排序
        try:
            from news_processor import process_overnight_news
            records = (raw or {}).get("records", []) if isinstance(raw, dict) else []
            data["news_processed"] = process_overnight_news(records, hours=14, top_k=12)
        except Exception as exc:  # noqa: BLE001
            data["news_processed"] = {"error": f"processor_failed: {exc}"}
    except Exception as exc:  # noqa: BLE001
        data["news_raw"] = {"error": str(exc)}
        data["news_processed"] = {"error": str(exc)}

    # 持仓 + 观察池近 14 天事件日历（业绩预告 / 解禁 / 分红 / 公告）
    try:
        codes = "000426.SZ,00700.HK,02722.HK,00285.HK,01357.HK,03396.HK,01907.HK,01347.HK,00981.HK"
        data["watchlist_calendar"] = query_fin_data(
            "/api/v1/composite/watchlist-calendar",
            {"codes": codes, "days": 14},
        )
    except Exception as exc:  # noqa: BLE001
        data["watchlist_calendar"] = {"error": str(exc)}

    return data


def extract_gold_usd(gold_dossier: dict) -> float | None:
    rt = gold_dossier.get("realtime_intl") if isinstance(gold_dossier, dict) else None
    if rt and isinstance(rt, dict):
        v = rt.get("current_price")
        if isinstance(v, (int, float)):
            return float(v)
    return None


def count_news_items(data: dict) -> int:
    """Count usable news items from current or legacy holdings-data shapes."""
    news_processed = data.get("news_processed")
    if isinstance(news_processed, dict) and "error" not in news_processed:
        top_items = news_processed.get("top_items")
        if isinstance(top_items, list):
            return len(top_items)

    news_raw = data.get("news_raw")
    if isinstance(news_raw, dict) and "error" not in news_raw:
        records = news_raw.get("records")
        if isinstance(records, list):
            return len(records)

    legacy_news = data.get("news")
    if isinstance(legacy_news, dict) and "error" not in legacy_news:
        records = legacy_news.get("records")
        if isinstance(records, list):
            return len(records)

    return 0


def compute_trigger_status(data: dict) -> dict:
    """Compute trigger-position flags. Returns dict for prompt + report."""
    status = {
        "gold": {},
        "fund_001302": {"note": "净值需通过 fund-nav API 拉取（当前最新可得净值，预估走 top10 加权）"},
    }

    gold_usd = extract_gold_usd(data.get("gold", {}))
    if gold_usd is not None:
        diff_pct = (gold_usd - GOLD_COST_USD) / GOLD_COST_USD * 100
        if gold_usd <= GOLD_REDUCE_USD:
            flag = "RED"
            action = f"激进减仓位 (现价 ${gold_usd:.2f} 已破 ${GOLD_REDUCE_USD:.0f})"
        elif gold_usd <= GOLD_ADD_USD:
            flag = "YELLOW"
            action = f"加仓区 (现价 ${gold_usd:.2f} 已破 ${GOLD_ADD_USD:.0f})"
        else:
            flag = "GREEN"
            action = "现价高于成本，按兵不动"
        status["gold"] = {
            "current_usd_per_oz": gold_usd,
            "cost_basis_usd": GOLD_COST_USD,
            "diff_pct": round(diff_pct, 2),
            "flag": flag,
            "action": action,
            "add_zone_below": GOLD_ADD_USD,
            "reduce_aggressive_below": GOLD_REDUCE_USD,
        }
    else:
        status["gold"] = {"error": "未取得伦敦金实时价"}

    return status


def build_prompt(date_str: str, data: dict, trigger_status: dict) -> str:
    tencent_str = trim_dossier(data.get("tencent", {}))
    cqm_str = trim_dossier(data.get("chongqing_mechinery", {}))
    gold_str = trim_dossier(data.get("gold", {}))
    trigger_str = json.dumps(trigger_status, ensure_ascii=False, indent=2)

    # 用 news_processor 处理后的结构化数据；失败时退回原始 records
    news_proc = data.get("news_processed", {}) if isinstance(data.get("news_processed"), dict) else {}
    if news_proc and "top_items" in news_proc:
        news_hint = news_proc.get("_hint_for_llm", "")
        news_window = news_proc.get("window", "")
        news_meta = (
            f"# 时间窗口：{news_window}\n"
            f"# 过滤前 {news_proc.get('total_before_filter')} 条 → 时间窗内 {news_proc.get('total_after_filter')} → 有主题标签 {news_proc.get('total_with_topic')}\n"
            f"# 主题分布：{news_proc.get('by_topic_counts')}\n"
        )
        news_str = news_meta + "\n" + json.dumps(news_proc.get("top_items", []), ensure_ascii=False, indent=2)
    else:
        # fallback：旧 logic 兜底
        raw = data.get("news_raw", {}) if isinstance(data.get("news_raw"), dict) else {}
        news_records = raw.get("records", [])[:NEWS_LIMIT]
        news_hint = ""
        news_str = json.dumps(news_records, ensure_ascii=False, indent=2)

    return (
        f"你是中长期价值投资 portfolio 跟踪助理。今日是 {date_str}。\n"
        "请基于下方真实数据生成一份**早盘资产配置简报**。\n\n"
        "## 写作铁律\n"
        "- 总字数 ≤ 700 字\n"
        "- **绝对不要**出现接口名、字段路径、数据源代号（dossier、Tushare、东财、aspd、push2 等）\n"
        "- **数据缺失或为空直接跳过**该条，不要写「数据不可用」「暂无」「待补」之类的占位\n"
        "- 数字必须来自下方数据块，**严禁编造**\n"
        "- **严禁外推因果链**：如果新闻原文没明说「X 导致 Y」，不要在原文段写「X→Y」；推断必须明确标「个人推断：」\n"
        + news_hint + "\n"
        "## 结构（按此顺序）\n"
        "- 一句话总览\n"
        "- 持仓速览：腾讯 00700 / 重庆机电 02722（各 1-2 行：现价/动量/关键数据）\n"
        "- 黄金：现价 USD/oz vs 成本 $4350，触发位状态（🟢/🟡/🔴）\n"
        "- **隔夜全球要闻（必须严格按下方格式）**：挑 2-3 条 relevance_score 最高的，每条分两段：\n"
        "  📰 原文摘要：[逐字摘录或最低限度改写，不加因果链]\n"
        "  ⚠️ 个人推断：[明确以「个人推断：」开头，说明对持仓的可能影响；如果没把握不写]\n"
        "  [来源: 东方财富 7×24, HH:MM]\n"
        "- **持仓事件日历**：如果近 14 天有事件，列出 1-3 条最重要的（用数据块里 watchlist_calendar.events）；按 event_date 排序，格式「日期 / 代码 / 事件类型 / 关键细节」；无未来事件就跳过\n"
        "- 操作建议：是否触发触发位；无则一句话说明保持\n"
        "- 风险提示：1 行\n\n"
        "## 输出格式\n"
        "- 直接输出正文，不要前缀、不要 markdown 标题层级\n\n"
        "=== 触发位状态（结构化）===\n"
        f"{trigger_str}\n\n"
        "=== 腾讯 00700.HK dossier ===\n"
        f"{tencent_str}\n\n"
        "=== 重庆机电 02722.HK dossier ===\n"
        f"{cqm_str}\n\n"
        "=== 黄金 commodity dossier ===\n"
        f"{gold_str}\n\n"
        "=== 隔夜要闻（已按相关度排序，含主题标签 + 时间窗口）===\n"
        f"{news_str}\n\n"
        "=== 持仓事件日历（近 14 天：业绩预告/解禁/分红/重要公告）===\n"
        f"{trim_dossier(data.get('watchlist_calendar', {}), max_chars=2500)}\n"
    )


def write_report(date_str: str, brief: str, meta: dict) -> Path:
    reports_dir = project_root() / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"{date_str}-morning.md"
    body = (
        f"# Portfolio Morning Brief — {date_str}\n\n"
        f"**Generated**: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"**Backend**: {meta.get('backend')} ({meta.get('elapsed', 0):.1f}s)\n"
        f"**Mail**: to={meta.get('mail_to')} ok={meta.get('mail_ok')} simulated={meta.get('mail_simulated')}\n\n"
        "---\n\n"
        f"{brief.strip()}\n\n"
        "---\n\n"
        "## 数据采集元信息\n\n"
        f"- 触发位状态: `{json.dumps(meta.get('trigger_status'), ensure_ascii=False)}`\n"
        f"- 数据源:\n"
        f"  - 腾讯 dossier: {'ok' if 'error' not in meta.get('data_summary', {}).get('tencent', {}) else 'ERROR'}\n"
        f"  - 重庆机电 dossier: {'ok' if 'error' not in meta.get('data_summary', {}).get('chongqing_mechinery', {}) else 'ERROR'}\n"
        f"  - 黄金 dossier: {'ok' if 'error' not in meta.get('data_summary', {}).get('gold', {}) else 'ERROR'}\n"
        f"  - 全球新闻: {meta.get('data_summary', {}).get('news_count', 'n/a')} 条\n"
    )
    path.write_text(body, encoding="utf-8")
    return path


def main() -> int:
    overall_t0 = time.time()
    today_yyyymmdd = yyyymmdd()
    today_iso = yyyy_mm_dd()

    print(f"[1/6] Trading-day check for {today_yyyymmdd} ...", flush=True)
    is_open, cal_payload = is_trading_day(today_yyyymmdd)
    if not is_open:
        print(f"      非交易日 (cal_payload={cal_payload}) — 跳过", flush=True)
        return 0
    print("      ✅ 交易日，继续", flush=True)

    print("[2/6] Fetching holdings data ...", flush=True)
    data = fetch_holdings_data()
    data_summary = {
        "tencent": {"error": data["tencent"].get("error")} if "error" in data["tencent"] else {},
        "chongqing_mechinery": {"error": data["chongqing_mechinery"].get("error")} if "error" in data["chongqing_mechinery"] else {},
        "gold": {"error": data["gold"].get("error")} if "error" in data["gold"] else {},
        "news_count": count_news_items(data),
    }
    print(f"      data summary: {data_summary}", flush=True)

    print("[3/6] Computing trigger-position status ...", flush=True)
    trigger_status = compute_trigger_status(data)
    print(f"      trigger status: {json.dumps(trigger_status, ensure_ascii=False)}", flush=True)

    print("[4/6] Building prompt ...", flush=True)
    prompt = build_prompt(today_iso, data, trigger_status)
    print(f"      prompt length: {len(prompt)} chars", flush=True)

    print("[5/6] Calling LLM (claude → codex fallback) ...", flush=True)
    llm = call_llm(prompt)
    if not llm["ok"]:
        print(f"      ❌ LLM failed. attempts={llm['attempts']}", flush=True)
        print(f"      stderr head: {llm['stderr'][:300]!r}", flush=True)
        return 2
    backend = llm["backend"]
    brief = llm["content"]

    try:
        from scripts.report_lint import lint_report
        _li = lint_report(brief)
        if _li["total"]:
            print(f"      ⚠️ lint: {_li['total']} hits ({len(_li['tech_hits'])} tech / {len(_li['placeholder_hits'])} placeholder)", flush=True)
    except Exception as _e:  # noqa: BLE001
        print(f"      lint error (graceful): {_e}", flush=True)
    elapsed = llm["elapsed"]
    print(f"      ✅ {backend} ok in {elapsed:.1f}s ({len(brief)} chars)", flush=True)

    print("[6/6] Writing report + sending mail ...", flush=True)
    meta = {
        "backend": backend,
        "elapsed": elapsed,
        "trigger_status": trigger_status,
        "data_summary": data_summary,
        "mail_to": MAIL_TO,
    }
    # write report first (preserve product even if mail fails)
    report_path = write_report(today_iso, brief, meta | {"mail_ok": None, "mail_simulated": None})
    print(f"      report saved: {report_path}", flush=True)

    mail_subject = f"[早盘 {today_iso}] 资产配置简报"
    mail_body = (
        f"{brief}\n\n"
        f"---\n报告路径: {report_path}\n"
        f"生成耗时: {elapsed:.1f}s ({backend})\n"
        f"总耗时: {time.time() - overall_t0:.1f}s\n"
    )
    mail_result = send_mail(MAIL_TO, mail_subject, mail_body)
    print(f"      mail: {mail_result}", flush=True)

    # Rewrite report with mail outcome reflected
    meta["mail_ok"] = mail_result.get("ok")
    meta["mail_simulated"] = mail_result.get("simulated")
    write_report(today_iso, brief, meta)

    # DingTalk 推送（2026-06-10 新增）
    try:
        from common import push_dingtalk
        dt = push_dingtalk(
            title=f"投资简报｜早盘 {today_iso}",
            body_md=f"# 📊 投资简报｜早盘 {today_iso}\n\n{brief}\n\n---\n_自动推送 by portfolio-tracker cron_",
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
