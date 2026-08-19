#!/usr/bin/env python3
"""Stock Tracker — 09:00 早盘操作指南 (reversal v2).

Flow:
  1. Trading-day check via fin-data trade-cal (skip weekends/holidays).
  2. Gather context:
     a. 昨日日报 reports/{prev}-daily.md（DeepSeek 21:15 写的）
     b. data/portfolio_summary.json（持仓总视图）
     c. 当日盘前数据：隔夜美股 / 北向资金 / 大盘指数期货 / 板块异动 / 隔夜要闻
     d. 持仓个股最新行情
     e. 昨日 reversal v2 选股命中名单
  3. 调 call_llm (claude → codex fallback) 生成"操作指南"。
     - 强约束：买入 / 卖出 / 调仓 / 观察池升级 四节
     - 止盈 / 止损 / T+20 到期 分类
  4. 落盘 reports/morning-brief-{date}.md.
  5. 调用 dispatch.py 推送钉钉 + 邮件 (默认 ben.wangzj@gmail.com).
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    call_llm, is_trading_day, previous_trading_day, project_root,
    query_fin_data, realtime_quotes,
)
from dispatch import dispatch  # noqa: E402

BEIJING_TZ = timezone(timedelta(hours=8))
MAIL_TO = "ben.wangzj@gmail.com"
PROMPT_MAX_BLOCK_CHARS = 4500
PREV_TRADE_LOOKBACK_DAYS = 10


def _confirmed_trading_day(date_str_yyyymmdd: str) -> bool:
    """True only when trade-cal explicitly marks the date open (not error/empty fallback)."""
    is_open, payload = is_trading_day(date_str_yyyymmdd)
    if not is_open or not isinstance(payload, dict) or payload.get("error"):
        return False
    items = payload.get("items") or []
    if not items:
        return False
    return bool(items[0].get("is_open"))


def resolve_previous_trading_day(
    today_yyyymmdd: str, lookback: int = PREV_TRADE_LOOKBACK_DAYS
) -> tuple[str | None, str]:
    """Find the latest open session before today. Never silently fall back to today.

    1) ``previous_trading_day`` (API window)
    2) Walk back ``lookback`` calendar days with a confirmed-open check
    3) Both fail → (None, "数据缺失")
    """
    prev = previous_trading_day(today_yyyymmdd)
    if prev:
        return prev, "trade-cal"
    d = datetime.strptime(today_yyyymmdd, "%Y%m%d")
    for i in range(1, lookback + 1):
        cand = (d - timedelta(days=i)).strftime("%Y%m%d")
        try:
            if _confirmed_trading_day(cand):
                return cand, f"lookback-{i}d"
        except Exception:  # noqa: BLE001
            continue
    return None, "数据缺失"


def _today_iso() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _today_yyyymmdd() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y%m%d")


# ---- Data gathering ----
def trim_block(d, max_chars: int = PROMPT_MAX_BLOCK_CHARS) -> str:
    s = json.dumps(d, ensure_ascii=False, indent=2) if not isinstance(d, str) else d
    if len(s) > max_chars:
        s = s[:max_chars] + "\n... [truncated]"
    return s


def fetch_prev_daily(prev_iso: str) -> tuple[str | None, str]:
    """Return (text, source-path) for yesterday's daily report; text=None if missing."""
    candidates = [
        project_root() / "reports" / f"{prev_iso}-daily.md",
        project_root() / "reports" / f"{prev_iso}-paradigm-switch.md",
    ]
    for p in candidates:
        if p.exists():
            try:
                return p.read_text(encoding="utf-8"), str(p)
            except Exception:  # noqa: BLE001
                continue
    return None, "missing"


def fetch_portfolio_summary() -> tuple[dict | None, str]:
    p = project_root() / "data" / "portfolio_summary.json"
    if not p.exists():
        return None, "missing"
    try:
        return json.loads(p.read_text(encoding="utf-8")), str(p)
    except Exception as exc:  # noqa: BLE001
        return None, f"parse_error: {exc}"


def fetch_yesterday_picks(prev_yyyymmdd: str) -> tuple[list | None, str]:
    p = project_root() / "data" / f"reversal_v2_pick_{prev_yyyymmdd}.json"
    if not p.exists():
        return None, "missing"
    try:
        return json.loads(p.read_text(encoding="utf-8")), str(p)
    except Exception as exc:  # noqa: BLE001
        return None, f"parse_error: {exc}"


def fetch_overnight_us() -> dict:
    """Snapshot US overnight (SPY / QQQ / 标普 / 纳指)."""
    out: dict = {}
    for code in ("SPY", "QQQ", "DIA", "IWM"):
        try:
            out[code] = query_fin_data(
                "/api/v1/composite/us-stock-dossier",
                {"code": code, "preset": "basic"},
            )
        except Exception as exc:  # noqa: BLE001
            out[code] = {"error": str(exc)}
    return out


def fetch_global_news(limit: int = 30) -> dict:
    try:
        return query_fin_data("/api/v1/aspd/news/global", {"limit": limit})
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def fetch_north_flow() -> dict:
    """Try multiple endpoint shapes; tolerate any individual failure."""
    try:
        return query_fin_data(
            "/api/v1/tushare/stock/moneyflow-hsgt",
            {"start_date": _today_yyyymmdd(), "end_date": _today_yyyymmdd()},
        )
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def fetch_market_dossier() -> dict:
    try:
        return query_fin_data("/api/v1/composite/market-dossier", {})
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def fetch_macro_anchors() -> dict:
    """宏观锚点：美股三大指数 + 美 10Y/TIPS + 黄金 macro_flag。

    Output shape:
        {
            "us_index": {
                "SPX": {"last": ..., "pct_20d": ..., "pct_60d": ..., "pct_90d": ..., "pct_from_90d_high": ...},
                "IXIC": {...}, "DJI": {...}
            },
            "us_rates": {
                "us_10y_pct": 4.46, "us_10y_chg_7d": +0.05,
                "tips_10y_pct": 2.21, "tips_10y_chg_7d": +0.08,
                "as_of": "20260618"
            },
            "gold_macro_flag": "MACRO_CAUTIOUS"  # or None
        }
    """
    out: dict = {"us_index": {}, "us_rates": {}, "gold_macro_flag": None}

    # ── US indices (SPX / IXIC / DJI), past ~120 calendar days → derive 20/60/90D
    for ts_code in ("SPX", "IXIC", "DJI"):
        try:
            r = query_fin_data(
                "/api/v1/tushare/index/quote/global",
                {"ts_code": ts_code, "limit": 95},
            )
            items = r.get("items") or []
            if not items:
                out["us_index"][ts_code] = {"error": "no data"}
                continue
            # items returned newest-first by tushare convention
            latest = items[0]
            last = float(latest.get("close") or 0)
            block = {"last": last, "trade_date": latest.get("trade_date")}
            for n in (20, 60, 90):
                if len(items) > n:
                    past = items[n]
                    p = float(past.get("close") or 0)
                    if p > 0:
                        block[f"pct_{n}d"] = round((last / p - 1) * 100, 2)
            # 距 90 日高
            window = items[:90] if len(items) >= 90 else items
            highs = [float(it.get("high") or 0) for it in window]
            high90 = max(highs) if highs else 0
            if high90 > 0:
                block["high_90d"] = high90
                block["pct_from_90d_high"] = round((last / high90 - 1) * 100, 2)
            out["us_index"][ts_code] = block
        except Exception as exc:  # noqa: BLE001
            out["us_index"][ts_code] = {"error": str(exc)}

    # ── US 10Y / TIPS 10Y — fetch ~10 calendar days and compute 7d change
    from datetime import datetime, timedelta
    end = datetime.now()
    start = end - timedelta(days=14)
    sd, ed = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    for key, path in (
        ("us_10y", "/api/v1/tushare/rate/us-tycr"),
        ("tips_10y", "/api/v1/tushare/rate/us-trycr"),
    ):
        try:
            r = query_fin_data(path, {"start_date": sd, "end_date": ed})
            items = r.get("items") or []
            if not items:
                continue
            # newest-first by date
            items.sort(key=lambda x: x.get("date", ""), reverse=True)
            latest = items[0]
            y10 = float(latest.get("y10") or 0)
            out["us_rates"][f"{key}_pct"] = y10
            out["us_rates"]["as_of"] = latest.get("date")
            # 7d change: find the row >= 7 days back
            if len(items) >= 6:
                ref = items[min(6, len(items) - 1)]
                ref_y10 = float(ref.get("y10") or 0)
                if ref_y10:
                    out["us_rates"][f"{key}_chg_7d"] = round(y10 - ref_y10, 2)
        except Exception as exc:  # noqa: BLE001
            out["us_rates"][f"{key}_error"] = str(exc)

    # ── Gold macro_flag (5-pillar synthesis)
    try:
        g = query_fin_data("/api/v1/composite/gold-context", {})
        summary = g.get("summary") or {}
        flag = summary.get("macro_flag")
        if flag:
            out["gold_macro_flag"] = flag
            out["gold_bull_bear"] = {
                "bull": summary.get("bull_count"),
                "bear": summary.get("bear_count"),
            }
            # also propagate the headline interpretation lines for context
            interp = g.get("interpretation")
            if interp:
                # interp can come back as a stringified list — normalize
                if isinstance(interp, str) and interp.startswith("["):
                    try:
                        import ast
                        interp = ast.literal_eval(interp)
                    except Exception:  # noqa: BLE001
                        pass
                out["gold_interpretation"] = interp
    except Exception as exc:  # noqa: BLE001
        out["gold_error"] = str(exc)

    return out


def fetch_holdings_quotes(portfolio: dict | None) -> dict:
    if not portfolio:
        return {}
    items = portfolio.get("open_positions", {}).get("items", []) or []
    symbols = [it.get("symbol") for it in items if it.get("symbol")]
    return realtime_quotes(symbols) if symbols else {}


# ---- Prompt ----
def build_prompt(
    today_iso: str,
    prev_iso: str,
    prev_daily: str | None,
    portfolio: dict | None,
    holdings_quotes: dict,
    picks: list | None,
    overnight: dict,
    news: dict,
    north: dict,
    market: dict,
    macro: dict | None = None,
) -> str:
    portfolio_block = trim_block(portfolio or {}, max_chars=3500)
    holdings_q_block = trim_block(holdings_quotes or {}, max_chars=1500)
    picks_block = trim_block(picks or [], max_chars=2500)
    overnight_block = trim_block(overnight or {}, max_chars=2500)

    # Compress news to title + time + 摘要
    if isinstance(news, dict) and isinstance(news.get("records"), list):
        compact = []
        for r in news["records"][:15]:
            compact.append({
                "title": r.get("title") or r.get("digest"),
                "time": r.get("show_time") or r.get("pub_time"),
            })
        news_block = trim_block(compact, max_chars=2200)
    else:
        news_block = trim_block(news, max_chars=2200)
    north_block = trim_block(north or {}, max_chars=1500)
    market_block = trim_block(market or {}, max_chars=2500)
    macro_block = trim_block(macro or {}, max_chars=1800)
    prev_daily_block = (prev_daily or "_(昨日日报缺失，本次依赖结构化数据)_")[:5500]

    return (
        f"你是 A 股实战策略助理 ST，当前策略「超跌反转 v2 (reversal-v2)」。\n"
        f"今天是 {today_iso}（盘前 09:00 时段）。\n\n"
        "请基于下方真实数据生成一份**当日开盘操作指南**。\n\n"
        "## 写作铁律\n"
        "- 总字数 ≤ 900 字\n"
        "- 客观、可执行；每个动作必须有理由 + 触发条件\n"
        "- 数字必须来自下方数据块，**严禁编造**\n"
        "- **数据缺失或为空直接跳过**该条，不要写「数据不可用」「暂无」之类的占位\n"
        "- 中长线价值投资是核心，短线波段（reversal v2）是卫星策略；判断时分清\n"
        "- 不要外推因果链：原文未提因果就不要写「X→Y」；判断必须明确标「ST 判断：」\n\n"
        "## 输出结构（按此顺序，章节用 ## 二级标题）\n"
        "**第一节：市场速判**\n"
        "- 1-2 句话：隔夜美股 / 北向资金 / 大盘的开盘倾向\n"
        "- 重点指出影响 reversal v2 持仓 / 候选的事件\n\n"
        "**第二节：宏观环境**\n"
        "- 美股三大指数（SPX/IXIC/DJI）现价 + 60D 涨幅 + 距 90D 高（一行紧凑列出）\n"
        "- 美 10Y / TIPS 10Y 收益率 + 7 日变化\n"
        "- 黄金 macro_flag（如有）+ 1 句话定性\n"
        "- **判断规则**：若三大指数距 90D 高 < 3% 且 60D > +10% → 高位，避免追涨美股相关标的；\n"
        "  若美 10Y > 4.5%（鹰派强势） → 新兴市场承压，A 股小盘成长慎重；\n"
        "  若 gold_macro_flag = MACRO_CAUTIOUS/BEAR → 贵金属杠杆持仓注意减仓节奏\n"
        "- 数据缺失则跳过对应子条，不写「暂无」\n\n"
        "**第三节：买入清单**\n"
        "- 来自昨日 reversal v2 hits（picks_block）的可建仓标的\n"
        "- 每条：代码 / 名称 / 拟买入价（开盘附近）/ 仓位（5% × NAV，按当前 NAV 折算股数）/ 理由\n"
        "- 若 picks 为空 → 写「空仓观察，按兵不动」\n\n"
        "**第四节：卖出清单**\n"
        "- 分类：止盈触发 / 止损触发 / T+20 到期 / 业绩变脸\n"
        "- 每条：position_id（如果数据有）/ 代码 / 名称 / 卖出理由 / 拟成交价\n"
        "- 注意：reversal v2 设计是 T+20 到期硬性评估；D+5 内浮亏 -5%~-8% 不止损\n"
        "- 仅当 portfolio 数据显示需要时才出现；否则写「持仓全部继续持有，无操作」\n\n"
        "**第五节：调仓建议**\n"
        "- 若同时出现买入 + 卖出，按现金优先级排序\n"
        "- 或市场风险升高 → 提示降低 NAV 利用率\n"
        "- 若无 → 写「无调仓动作」\n\n"
        "**第六节：观察池升级**\n"
        "- 已经在 picks 里但因现金 / 业绩警示未直接建仓的标的\n"
        "- 当日是否升级到「重点观察」（等回踩）或「降级丢弃」\n\n"
        "**第七节：风险提示**\n"
        "- 1-2 行：今日主要风险（业绩雷 / 地缘 / 板块过热 / 持仓集中 / 宏观利率突变等）\n\n"
        "## 输出格式\n"
        "- 直接输出正文，不要前缀或解释。\n"
        "- 用 ## 二级标题分节，表格优先用紧凑列表（IM 显示友好）。\n\n"
        f"=== 昨日 ({prev_iso}) ST 日报全文 ===\n{prev_daily_block}\n\n"
        f"=== 持仓总视图 portfolio_summary.json ===\n{portfolio_block}\n\n"
        f"=== 持仓股开盘前最新行情 ===\n{holdings_q_block}\n\n"
        f"=== 昨日 reversal v2 选股命中名单 picks ===\n{picks_block}\n\n"
        f"=== 隔夜美股快照（SPY/QQQ/DIA/IWM）===\n{overnight_block}\n\n"
        f"=== 北向资金 / 沪深港通快照 ===\n{north_block}\n\n"
        f"=== 大盘 market-dossier ===\n{market_block}\n\n"
        f"=== 宏观锚点（美股三大指数 + 美 10Y/TIPS + 黄金 macro_flag）===\n{macro_block}\n\n"
        f"=== 隔夜 7×24 财经资讯（标题 + 时间）===\n{news_block}\n"
    )


# ---- Report writing ----
def write_report(today_iso: str, brief: str, meta: dict) -> Path:
    reports_dir = project_root() / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"morning-brief-{today_iso}.md"
    body = (
        f"# ST 早盘操作指南 — {today_iso}\n\n"
        f"**生成**: {datetime.now(BEIJING_TZ).strftime('%Y-%m-%d %H:%M:%S %Z')}  ｜ "
        f"**LLM**: {meta.get('backend')} ({meta.get('elapsed', 0):.1f}s)\n"
        f"**数据**: 昨日日报={meta.get('prev_daily_src')} ｜ "
        f"持仓={meta.get('portfolio_src')} ｜ picks={meta.get('picks_src')}\n\n"
        "---\n\n"
        f"{brief.strip()}\n\n"
        "---\n\n"
        "## 数据采集元信息\n\n"
        f"- 推送结果: dingtalk={meta.get('dingtalk_ok')} mail={meta.get('mail_ok')}\n"
        f"- 持仓数: {meta.get('open_count')}\n"
        f"- 当前 NAV: {meta.get('current_nav')}\n"
        f"- 昨日 picks 命中: {meta.get('picks_count')}\n"
    )
    path.write_text(body, encoding="utf-8")
    return path


# ---- Main ----
def main() -> int:
    t0 = time.time()
    today_iso = _today_iso()
    today_yyyymmdd = _today_yyyymmdd()

    print(f"[1/7] 交易日校验 {today_yyyymmdd} ...", flush=True)
    is_open, _ = is_trading_day(today_yyyymmdd)
    if not is_open:
        print("      非交易日 — 跳过", flush=True)
        return 0
    print("      ✅ 交易日", flush=True)

    prev_yyyymmdd, prev_src = resolve_previous_trading_day(today_yyyymmdd)
    if not prev_yyyymmdd:
        prev_iso = "数据缺失"
        print(
            f"[2/7] 上一交易日 = 数据缺失（{PREV_TRADE_LOOKBACK_DAYS} 个自然日内无有效交易日）",
            flush=True,
        )
    else:
        prev_iso = f"{prev_yyyymmdd[:4]}-{prev_yyyymmdd[4:6]}-{prev_yyyymmdd[6:]}"
        print(f"[2/7] 上一交易日 = {prev_iso} ({prev_src})", flush=True)

    print("[3/7] 收集结构化数据 ...", flush=True)
    if prev_yyyymmdd:
        prev_daily, prev_daily_src = fetch_prev_daily(prev_iso)
        picks, picks_src = fetch_yesterday_picks(prev_yyyymmdd)
    else:
        prev_daily, prev_daily_src = None, "数据缺失"
        picks, picks_src = None, "数据缺失"
    portfolio, portfolio_src = fetch_portfolio_summary()
    holdings_quotes = fetch_holdings_quotes(portfolio)
    overnight = fetch_overnight_us()
    news = fetch_global_news()
    north = fetch_north_flow()
    market = fetch_market_dossier()
    macro = fetch_macro_anchors()
    print(f"      prev_daily={prev_daily_src} portfolio={portfolio_src} picks={picks_src}", flush=True)
    print(f"      picks_count={len(picks) if picks else 0} holdings_quotes={len(holdings_quotes)}", flush=True)
    macro_summary = {
        k: (v.get("last") if isinstance(v, dict) else v)
        for k, v in (macro.get("us_index") or {}).items()
    }
    print(
        f"      macro: us_index={macro_summary} us_10y={macro.get('us_rates', {}).get('us_10y_pct')} "
        f"tips_10y={macro.get('us_rates', {}).get('tips_10y_pct')} gold_flag={macro.get('gold_macro_flag')}",
        flush=True,
    )

    print("[4/7] 构建 prompt ...", flush=True)
    prompt = build_prompt(
        today_iso=today_iso, prev_iso=prev_iso,
        prev_daily=prev_daily, portfolio=portfolio,
        holdings_quotes=holdings_quotes, picks=picks,
        overnight=overnight, news=news, north=north, market=market,
        macro=macro,
    )
    print(f"      prompt length: {len(prompt)} chars", flush=True)

    print("[5/7] 调 LLM (claude → codex fallback) ...", flush=True)
    llm = call_llm(prompt)
    if not llm["ok"]:
        print(f"      ❌ LLM failed. attempts={llm['attempts']}", flush=True)
        print(f"      stderr head: {llm['stderr'][:300]!r}", flush=True)
        # 仍落盘失败提示，但不发钉钉/邮件
        brief = (
            "## 系统提示\n\n"
            "今日早盘 LLM 调用失败（claude + codex 均不可用）。\n"
            "请人工查 cron 日志 / 网络 / 凭证。\n\n"
            f"调用详情: {llm}"
        )
        backend = "fallback_text"
        elapsed = llm.get("elapsed", 0)
    else:
        brief = llm["content"]
        backend = llm["backend"]
        elapsed = llm["elapsed"]
        print(f"      ✅ {backend} ok in {elapsed:.1f}s ({len(brief)} chars)", flush=True)

    print("[6/7] 落盘报告 ...", flush=True)
    meta = {
        "backend": backend, "elapsed": elapsed,
        "prev_daily_src": prev_daily_src,
        "portfolio_src": portfolio_src,
        "picks_src": picks_src,
        "open_count": (portfolio or {}).get("open_positions", {}).get("count"),
        "current_nav": (portfolio or {}).get("nav", {}).get("current_nav"),
        "picks_count": len(picks) if picks else 0,
        "dingtalk_ok": None, "mail_ok": None,
    }
    report_path = write_report(today_iso, brief, meta)
    print(f"      report: {report_path}", flush=True)

    if not llm["ok"]:
        # 不向用户推送失败页
        print("[7/7] LLM 失败，跳过推送", flush=True)
        return 2

    print("[7/7] 推送钉钉 + 邮件 ...", flush=True)
    title = f"ST 早盘操作指南 {today_iso}"
    try:
        # Build a content with header for richer mail body
        full_content = report_path.read_text(encoding="utf-8")
        result = dispatch(
            title=title, md_path=report_path, md_content=full_content,
            channels=["dingtalk", "email"], mail_to=MAIL_TO,
        )
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": str(exc)}
    print(f"      dispatch: {json.dumps(result, ensure_ascii=False)[:500]}", flush=True)

    # Rewrite report with dispatch outcome reflected
    meta["dingtalk_ok"] = result.get("channels", {}).get("dingtalk", {}).get("ok")
    meta["mail_ok"] = result.get("channels", {}).get("email", {}).get("ok")
    write_report(today_iso, brief, meta)

    print(f"\nTotal elapsed: {time.time() - t0:.1f}s", flush=True)
    # NOTE: Brief contains emoji; do NOT print to stdout because fin-data cron logs
    # use utf8mb3 and choke on 4-byte chars. The full brief lives in report_path.
    print(
        f"[morning_brief_v2] DONE backend={backend} elapsed={elapsed:.1f}s "
        f"brief_chars={len(brief)} dingtalk_ok={meta['dingtalk_ok']} "
        f"mail_ok={meta['mail_ok']} report={report_path}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
