#!/usr/bin/env python3
"""Portfolio Tracker — 资金流向 T 日补推（每个交易日 18:00 跑）

目的：closing_brief 15:30 跑时 Tushare moneyflow* 还没出 T 日数据，
只能拿 T-1。本脚本 18:00 跑（T 日 moneyflow 已全量入库），专门补一份
"T 日资金流真实数据"，推 DingTalk + 邮件。

数据：
  1. moneyflow_mkt_dc      大盘主力净流入分项（含 style_hint）
  2. moneyflow_hsgt        南北向真实净买
  3. moneyflow_ind_dc + ind_ths  行业资金流双源 + 共识
  4. moneyflow_dc/ths 概念 + 共识
  5. aspd EM / Tushare 持仓个股资金流（三级退避）

不调 iFind（不消耗配额）。报告 ~500 字。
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
    capital_flow_concept_today,
    capital_flow_for_holdings,
    capital_flow_market_today,
    capital_flow_north_south,
    capital_flow_sector_today,
    push_dingtalk,
    send_mail,
    yyyy_mm_dd,
    yyyymmdd,
    query_fin_data,
)

MAIL_TO = "ben.wangzj@gmail.com"

# 持仓 A 股代码（用于 capital_flow_for_holdings）
A_HOLDING_CODES = [
    "000426",   # 兴业银锡
    # 014156 中证500 / 002207 金银珠宝 是基金，没个股资金流
    # 011609 / 160424 也是基金
]


def project_root() -> Path:
    return SCRIPT_DIR.parent


def is_trading_day(today_yyyymmdd: str) -> bool:
    try:
        payload = query_fin_data(
            "/api/v1/tushare/trade-cal",
            {"start_date": today_yyyymmdd, "end_date": today_yyyymmdd, "exchange": "SSE"},
        )
        items = payload.get("items") if isinstance(payload, dict) else None
        if items:
            return bool(items[0].get("is_open"))
    except Exception as exc:  # noqa: BLE001
        print(f"      trade-cal check failed (gracefully assuming trading day): {exc}", flush=True)
    return True  # 默认假设是交易日（避免脚本因 API 抖动而跳过）


def build_prompt(today_iso: str, data: dict) -> str:
    return (
        f"你是中长期价值投资 portfolio 助理。{today_iso} A 股 18:00 资金流补推。\n"
        "请基于下方真实 T 日数据生成**资金流向补充简报**（300-500 字）。\n\n"
        "## 写作铁律\n"
        "- **只关注资金面**，不重复 15:30 收盘简报的内容（不复述触发位、持仓三色等）\n"
        "- **绝对不要**出现接口名、字段路径、数据源代号（Tushare、东财、同花顺接口名、moneyflow、capital_flow、mkt_dc 等）\n"
        "- **数据缺失或为空直接跳过**该条，不要写「数据不可用」「暂无」「empty」之类的占位；有多少数据写多少\n"
        "- 数字禁止编造\n\n"
        "## 结构（紧凑无空行）\n"
        "## 1. 大盘真实主力\n"
        "  今日主力净流入 X 亿，拆超大单 / 大单 / 中单 / 小单分项；一句话风格判读（机构推动 / 抢跑 / 净流出）\n\n"
        "## 2. 北向南向真实净买\n"
        "  今日北向净买 + 今日南向净流入 + 5 日累计趋势 + 三色 flag\n\n"
        "## 3. 行业资金流共识\n"
        "  东财 + 同花顺主力净流入交集（高置信项单独列名字 ✅）；如无共识也列出各自 top3\n"
        "  一句话指出资金面主线（金融避险 / AI 算力 / 消费 / 周期 / 高股息）\n\n"
        "## 4. 概念资金流共识\n"
        "  双源 top3 + 共识项\n\n"
        "## 5. 持仓资金面\n"
        "  逐只列：今日 / 5d / 20d 主力净流入。🔴 红灯标记单日 >5000 万净流出。\n"
        "  论点视角：资金面是否与持仓 thesis 一致？\n\n"
        "## 6. 一句话操作提示\n"
        "  纯资金面判读、不重复触发位检查\n\n"
        "## 7. 风险提示（1 行）\n\n"
        "## 8. 附录·数据采集\n"
        "  这一段允许列技术性元信息（如「大盘主力: T 日 / 北向: T 日 / 持仓个股: 三级退避 / ...」）\n"
        "  仅在有值时列出，没有就跳过整段\n\n"
        f"=== market 全市场主力 ===\n{json.dumps(data.get('market', {}), ensure_ascii=False, default=str)[:1500]}\n\n"
        f"=== north_south 北向南向 ===\n{json.dumps(data.get('north_south', {}), ensure_ascii=False, default=str)[:2500]}\n\n"
        f"=== sector 行业 ===\n{json.dumps(data.get('sector', {}), ensure_ascii=False, default=str)[:3000]}\n\n"
        f"=== concept 概念 ===\n{json.dumps(data.get('concept', {}), ensure_ascii=False, default=str)[:3000]}\n\n"
        f"=== holding_moneyflow 持仓个股 ===\n{json.dumps(data.get('holding_moneyflow', {}), ensure_ascii=False, default=str)[:2000]}\n"
    )


def write_report(date_str: str, brief: str, meta: dict) -> Path:
    reports_dir = project_root() / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"{date_str}-capital-flow.md"
    body = (
        f"# Portfolio Capital Flow Supplement — {date_str}\n\n"
        f"**Generated**: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"**Backend**: {meta.get('backend')} ({meta.get('elapsed', 0):.1f}s)\n\n"
        "---\n\n"
        f"{brief.strip()}\n\n"
        "---\n\n"
        "## 数据采集元信息\n\n"
        f"- 资金流数据完整性: `{json.dumps(meta.get('data_summary'), ensure_ascii=False)}`\n"
    )
    path.write_text(body, encoding="utf-8")
    return path


def main() -> int:
    t0 = time.time()
    today_iso = yyyy_mm_dd()
    today_y = yyyymmdd()

    print(f"[1/5] trading-day check for {today_y}", flush=True)
    if not is_trading_day(today_y):
        print("      非交易日，跳过", flush=True)
        return 0

    print("[2/5] fetching capital flow (T-day data, all sources)", flush=True)
    data = {}
    for key, fn, args in [
        ("market", capital_flow_market_today, [today_y]),
        ("north_south", capital_flow_north_south, []),
        ("sector", capital_flow_sector_today, [today_y]),
        ("concept", capital_flow_concept_today, [today_y]),
        ("holding_moneyflow", capital_flow_for_holdings, [A_HOLDING_CODES]),
    ]:
        try:
            data[key] = fn(*args)
        except Exception as exc:  # noqa: BLE001
            data[key] = {"error": str(exc)}
            print(f"      {key} fetch failed: {exc}", flush=True)

    # 数据完整性摘要
    mkt = data.get("market", {})
    ns = data.get("north_south", {})
    sect = data.get("sector", {})
    cpt = data.get("concept", {})
    hm = data.get("holding_moneyflow", {})
    data_summary = {
        "mkt_main_net_yi": mkt.get("main_net_yi"),
        "mkt_trade_date": mkt.get("trade_date"),
        "north_today_yi": ns.get("north", {}).get("net_today", {}).get("net_amount_yi"),
        "south_today_yi": ns.get("south", {}).get("today", {}).get("net_yi"),
        "sector_consensus": sect.get("consensus_inflow_industries"),
        "concept_consensus": cpt.get("consensus_inflow_concepts"),
        "holding_alerts": len(hm.get("alerts", []) or []),
    }
    print(f"      summary: {data_summary}", flush=True)

    print("[3/5] LLM brief", flush=True)
    prompt = build_prompt(today_iso, data)
    print(f"      prompt length={len(prompt)} chars", flush=True)
    llm = call_llm(prompt)
    if not llm["ok"]:
        print(f"      ❌ LLM failed: {llm.get('stderr', '')[:200]}", flush=True)
        return 2
    brief = llm["content"]

    try:
        from scripts.report_lint import lint_report
        _li = lint_report(brief)
        if _li["total"]:
            print(f"      ⚠️ lint: {_li['total']} hits", flush=True)
    except Exception as _e:  # noqa: BLE001
        print(f"      lint error (graceful): {_e}", flush=True)
    print(f"      ✅ {llm['backend']} in {llm['elapsed']:.1f}s ({len(brief)} chars)", flush=True)

    print("[4/5] write report", flush=True)
    meta = {
        "backend": llm["backend"],
        "elapsed": llm["elapsed"],
        "data_summary": data_summary,
    }
    report_path = write_report(today_iso, brief, meta)
    print(f"      report: {report_path}", flush=True)

    print("[5/5] mail + DingTalk", flush=True)
    subject = f"[资金流补推 {today_iso}] T 日真实数据"
    try:
        mail_result = send_mail(MAIL_TO, subject, brief)
        print(f"      mail: {mail_result}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"      mail failed: {exc}", flush=True)

    try:
        dt = push_dingtalk(
            title=f"投资简报｜资金流 {today_iso}",
            body_md=f"# 💰 投资简报｜资金流 T 日补推 {today_iso}\n\n{brief}\n\n---\n_T 日真实数据；自动推送 by portfolio-tracker cron_",
        )
        print(f"      dingtalk: {dt}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"      dingtalk failed: {exc}", flush=True)

    print(f"[done] total elapsed={time.time()-t0:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
