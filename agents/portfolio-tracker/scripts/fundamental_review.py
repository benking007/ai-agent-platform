#!/usr/bin/env python3
"""Portfolio Tracker - 周度基本面复核（iFind 主导）

每周日 19:00 运行（早于 weekly_review 20:00，避免撞 LLM）。

聚焦"中长期论点验证"——走 iFind 拿数据：
  1. 持仓核心标的近 7 天**深度新闻**（不缓存，5 次调用）
  2. 持仓核心标的**重大事件**（缓存 1 天，5 次调用）
  3. 行业 / 宏观经济指标（缓存 25 天，缓存命中后基本 0 消耗）：
       - 央行黄金储备月度（论点：黄金长期支撑）
       - 全球银矿产量月度（论点：兴业银锡 + 002207）
       - AI 算力投资额（论点：016665 / 022186 / 021277）
       - 中证500 估值水平（论点：014156）
  4. 月度全持仓 ESG 复核（每月 1 号窗口跑，缓存 30 天）
  5. 港美股观察池 NL 查询（联想集团、比亚迪电子的港股竞品；缓存简短）

预计配额消耗：
  - 持仓新闻 5 次 + 重大事件 5 次（5 持仓×1次）= 10 次/周
  - EDB 4 类指标，每月只第一次未命中（4 次/月），其余周命中缓存
  - ESG 9 持仓，每月 1 次 ≈ 2-3 次/周
  - 港美股 NL 5 次
  - 合计 ≈ **22-25 次/周** × 4 周 = ~100 次/月

数据落 reports/{sunday}-fundamental.md + 邮件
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
    send_mail,
    yyyy_mm_dd,
)
from ifind_helpers import (  # noqa: E402
    extract_text,
    get_news_for_holding,
    get_edb_indicator,
    get_esg_rating,
    get_stock_events,
    cache_stats,
)
from em_pingzhong_fund import summarize_for_report as em_fund_summary  # noqa: E402

MAIL_TO = "ben.wangzj@gmail.com"

HOLDINGS_DEEP = [
    # 持仓
    ("腾讯控股", "00700", "ai_thesis"),
    ("重庆机电", "02722", "ai_power_thesis"),
    ("兴业银锡", "000426", "silver_thesis"),
    ("002207 前海金银珠宝", "002207", "gold_silver_thesis"),
    ("016665 天弘全球高端制造", "016665", "ai_硬件"),
    ("021277 广发全球精选", "021277", "global_ai_tech"),
    ("022184 富国全球科技互联网", "022184", "global_internet_tech"),
    ("014156 国泰中证500", "014156", "a_stock_beta"),
    # 港股观察池
    ("美图", "01357", "ai_image_tools"),
    ("联想控股", "03396", "ai_pc_diversified"),
    ("华虹半导体", "01347", "semiconductor_foundry"),
    ("中芯国际", "00981", "semiconductor_foundry_advanced"),
    ("中国旭阳", "01907", "coking_coal_chemicals"),
    ("比亚迪电子", "00285", "ev_consumer_electronics"),
]

EDB_QUERIES = [
    # 黄金板块（黄金 ETF + 002207 + 兴业银锡）
    ("中国央行黄金储备", "中国央行黄金储备 2024-01 至 2026-05 月度"),
    ("全球黄金 ETF 持仓变化", "全球黄金 ETF 持仓月度变化 2024-01 至 2026-05"),
    # 白银 / 兴业银锡板块
    ("全球白银工业需求", "全球白银工业总需求 2023 至 2025 年度"),
    ("中国光伏银浆需求", "中国光伏组件用银量月度数据 2024-01 至 2026-04"),
    # AI 算力 / 016665 / 021277 / 022184
    ("中国半导体行业固定资产投资", "中国集成电路制造业固定资产投资完成额 2023-01 至 2026-04 月度"),
    ("全球半导体设备销售", "全球半导体设备销售季度数据 2023 至 2025"),
    ("AI 服务器出货量", "全球 AI 服务器出货量季度数据 2024 至 2025"),
    # A 股大盘风格 / 014156
    ("中证500 估值", "中证500指数市盈率TTM 近12个月月末值"),
    ("创业板 50 估值", "创业板50指数市盈率TTM 近12个月月末值"),
    # 宏观货币（影响金价 + A 股）
    ("中国 M2 同比", "中国 M2 同比增速月度数据 近24个月"),
    ("美国 10 年期国债收益率", "美国 10 年期国债收益率月度均值 近24个月"),
]

ESG_TARGETS = [
    # 持仓
    "腾讯控股", "重庆机电", "兴业银锡",
    # 观察池港股
    "美图", "联想控股", "华虹半导体", "中芯国际", "中国旭阳", "比亚迪电子",
]

# 持仓 + 观察池基金，跑 em_pingzhong 拿经理 / 仓位 / 同类排名 / 申赎信号
FUND_DEEP_CODES = [
    "002207",   # 前海开源金银珠宝 C
    "014156",   # 国泰海通中证500 增强 C
    "016665",   # 天弘全球高端制造 QDII C
    "021277",   # 广发全球精选 QDII C
    "022184",   # 富国全球科技互联网 QDII C
    "011609",   # 易方达科创50 联接 C
    "160424",   # 华安创业板50 ETF 联接 C
]


def fetch_phase_qdii_us() -> list[dict]:
    """QDII 重仓美股的评级 / 目标价 / 财报日（Finnhub）。"""
    try:
        from qdii_us_research import fetch_qdii_us_signals
        return fetch_qdii_us_signals()
    except Exception as exc:  # noqa: BLE001
        return [{"error": str(exc)}]


def fetch_phase_macro_calendar() -> dict:
    """下 14 天宏观日历。"""
    try:
        from macro_calendar import get_macro_calendar
        return get_macro_calendar(days=14)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def fetch_phase_hk_eps() -> list[dict]:
    """港股持仓一致预期 EPS。iFind 配额每只 1 次/周。"""
    try:
        from hk_eps_forecast import fetch_holdings_hk_eps
        return fetch_holdings_hk_eps()
    except Exception as exc:  # noqa: BLE001
        return [{"error": str(exc)}]


def fetch_phase_research() -> list[dict]:
    """A 股持仓个股近期研报。"""
    try:
        from aspd_research_tracker import fetch_holdings_research
        return fetch_holdings_research(days=14)
    except Exception as exc:  # noqa: BLE001
        return [{"error": str(exc)}]


def fetch_phase_cz_v5() -> dict:
    """V5 当前持仓 + 调入调出 + 与 014156 / 002207 等持仓基金重仓的交集。"""
    try:
        from cz_strategy_lookup import (
            get_v5_current_holdings,
            get_v5_recent_changes,
            intersect_with_codes,
        )
        # 014156 + 002207 重仓股代码（取自 em_pingzhong cached top10）
        from em_pingzhong_fund import summarize_for_report
        target_codes = []
        for fund_code in ("014156", "002207"):
            try:
                r = summarize_for_report(fund_code)
                # stockCodesNew 是 "1.600988" / "0.000975" 这种格式
                for raw in r.get("top10_stock_codes", []) or []:
                    parts = (raw or "").split(".")
                    if len(parts) >= 2 and parts[-1].isdigit() and len(parts[-1]) == 6:
                        target_codes.append(parts[-1])
                    elif raw.isdigit() and len(raw) == 6:
                        target_codes.append(raw)
            except Exception:  # noqa: BLE001
                pass
        target_codes = list(set(target_codes))
        return {
            "current": get_v5_current_holdings(),
            "recent_changes": get_v5_recent_changes(),
            "intersect_with_holdings_top10": intersect_with_codes(target_codes) if target_codes else {"skipped": True},
            "target_codes_n": len(target_codes),
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def fetch_phase_eps_forecast() -> list[dict]:
    """A 股持仓一致预期 EPS + 前向 PE。"""
    try:
        from eps_forecast_tracker import fetch_holdings_eps
        return fetch_holdings_eps({})
    except Exception as exc:  # noqa: BLE001
        return [{"error": str(exc)}]


def fetch_phase_fund_deep() -> list[dict]:
    """每只基金抓 em_pingzhong（仓位 / 经理 / 同类排名 / 申赎）。"""
    out = []
    for code in FUND_DEEP_CODES:
        try:
            out.append(em_fund_summary(code))
        except Exception as exc:  # noqa: BLE001
            out.append({"code": code, "error": str(exc)})
    return out


def project_root() -> Path:
    return SCRIPT_DIR.parent


def fetch_phase_news() -> list[dict]:
    out = []
    for label, code, thesis in HOLDINGS_DEEP:
        text = get_news_for_holding(label, days=7, size=4)
        out.append({"label": label, "code": code, "thesis": thesis, "text": text[:1500]})
    return out


def fetch_phase_events() -> list[dict]:
    out = []
    for label, code, _t in HOLDINGS_DEEP:
        text = get_stock_events(f"{label} 最近重大事件")
        out.append({"label": label, "code": code, "text": text[:1500]})
    return out


def fetch_phase_edb() -> list[dict]:
    out = []
    for name, query in EDB_QUERIES:
        text = get_edb_indicator(query)
        out.append({"indicator": name, "query": query, "text": text[:2500]})
    return out


def fetch_phase_esg() -> list[dict]:
    out = []
    for label in ESG_TARGETS:
        text = get_esg_rating(f"{label} 最新ESG评级（含中诚信、华证）")
        out.append({"label": label, "text": text[:1000]})
    return out


def build_prompt(news, events, edb, esg, fund_deep, eps_forecast, hk_eps, cz_v5, research, macro_cal, qdii_us, cache_info) -> str:
    return (
        f"你是中长期价值投资助理。今日 {yyyy_mm_dd()} (周日) 做周度**基本面复核**报告（≤2000 字）。\n\n"
        "目标：从持仓的**论点**视角，结合下方真实数据，判断每个持仓的核心 thesis 本周是否仍成立、\n"
        "是否有新催化或破坏信号。\n\n"
        "## 写作铁律\n"
        "- **纯涨跌点评不写**，本报告只关注论点验证\n"
        "- **绝对不要**出现接口名、字段路径、数据源代号（iFind、phase_news、Tushare、东财、search_news 等）\n"
        "- **数据缺失或为空直接跳过**，不要写「数据不可用」「暂无」「待补」之类的占位；有多少数据写多少\n"
        "- 数字禁止编造\n\n"
        "## 结构（紧凑无空行）\n"
        "## 1. 论点状态总览\n"
        "  5 只持仓逐只 1 句话：🟢/🟡/🔴 + 本周关键变化\n\n"
        "## 2. 持仓核心新闻摘要\n"
        "  逐只提取 1-2 条最重要的事件/动作，关联 thesis 是否强化或弱化\n\n"
        "## 3. 重大事件\n"
        "  股东大会决议 / 重大合同 / 股权变动 / 高管变动等结构性事件\n\n"
        "## 4. 行业宏观指标验证\n"
        "  - 央行黄金储备月度趋势 → 黄金持仓论点\n"
        "  - 全球白银工业需求 → 兴业银锡 + 002207\n"
        "  - 半导体投资额 → 016665 AI 算力\n"
        "  - 中证 500 PE-TTM → 014156\n"
        "  每条指标看趋势是否支持持仓，给三色判断\n\n"
        "## 5. ESG 复核\n"
        "  腾讯/重庆机电/兴业银锡 ESG 评级，标记重大下调风险\n\n"
        "## 5b. 一致预期 EPS / 前向 PE（A 股个股，3-5 句话）\n"
        "  从机构一致预期数据里提炼：\n"
        "  - 2026 / 2027 前向 PE 趋势（下降=低估扩大 / 上升=估值消化）\n"
        "  - 个股前向 PE vs 行业平均 PE 的差距\n"
        "  - 机构覆盖数变化（共识强度）\n"
        "  - 三色估值结论，关联中长期持仓决策\n\n"
        "## 5b2. 港股一致预期 EPS / 前向 PE（腾讯 / 重庆机电，3-5 句话）\n"
        "  从港股一致预期数据里提炼 2025-2027 EPS 均值、净利润增速、ROE 预测：\n"
        "  - 腾讯：用当前港币价 / EPS 均值算前向 PE，与历史 12-22 区间对比\n"
        "  - 重庆机电：同样算前向 PE，关注盈利能力\n"
        "  - 共识强度（机构数）\n"
        "  - 三色估值结论\n\n"
        "## 6. 基金深度（基于 fund_deep）\n"
        "  对每只持仓基金逐只评估，挑信号给 1-2 句话：\n"
        "  - **仓位变化**：最近 5 个交易日仓位测算图是否大幅波动（> 5pct 视为主动调仓）\n"
        "  - **基金经理任期 & 在管规模**：是否离职、是否规模膨胀压低 alpha\n"
        "  - **同类排名百分位变化**：前 5%/20%/50% 切换\n"
        "  - **申购赎回**：最新一期份额是否大额净赎回（论点信号）\n"
        "  - **持有人结构**：机构占比是否大幅变化\n"
        "  无明显信号则简单一句「保持」\n\n"
        "## 5c. 券商研报追踪（A 股持仓）\n"
        "  近 14 天卖方研报摘要：\n"
        "  - 评级变化（首次/上调/下调/维持）+ 评级机构数\n"
        "  - 当年 / 明年 / 后年 EPS 预测均值与变化\n"
        "  - 当年 / 明年前向 PE 与历史对照\n"
        "  - 重点标题摘要（1-3 句）\n"
        "  无研报则跳过该只\n\n"
        "## 6a. QDII 重仓美股信号（基于 qdii_us）\n"
        "  对 NVDA / AVGO / GOOGL / TSM / AAPL / MSFT / AMD / INTC / ASML 等 QDII 重仓股摘要：\n"
        "  - 分析师评级分布（强买/买/持有/卖/强卖）\n"
        "  - 12 月目标价 vs 当前价 % 差距\n"
        "  - 下次财报日（影响 QDII 净值波动）\n"
        "  - 重点圈出近期评级下调 / 目标价大幅下调的标的\n"
        "  如果数据被跳过（FINNHUB_API_KEY 未配置），整段省略\n\n"
        "## 6b. 量化策略对照（cz100 V5）\n"
        "  V5 是中证 980080 增强 100 策略实盘，对照我们 014156 中证 500 增强 + 002207 重仓股：\n"
        "  - V5 最新调仓日 + 持仓总数（n_holdings）\n"
        "  - 上一调仓周期相比新增 / 移除（n_added / n_removed），列 2-3 只代表\n"
        "  - V5 与我们持仓基金重仓股的交集（n_matched / n_target），列名字\n"
        "  - 一句话：V5 调仓方向是否支持/弱化我们的持仓\n\n"
        "## 7. 下周关注点\n"
        "  论点偏离风险 / 数据待验证项 / 触发位邻近警告\n"
        "  **务必结合下方宏观日历**：列出下周中国 CPI/PMI/工业生产、美国 CPI/FOMC/非农、欧美央行决议等关键数据公布日；\n"
        "  关联到持仓影响（如美国 CPI → QDII 美股 + 黄金；中国 PMI → A 股 + 014156；FOMC → 黄金 + QDII）\n\n"
        "## 8. 风险提示（1 段，纯数据风险）\n\n"
        "## 9. 附录·数据采集\n"
        "  允许在此段列技术性元信息（数据缓存命中数、调用统计、口径说明等）\n"
        "  没有就跳过\n\n"
        f"=== 持仓近 7 天新闻 ===\n{json.dumps(news, ensure_ascii=False, default=str)[:8000]}\n\n"
        f"=== 持仓重大事件 ===\n{json.dumps(events, ensure_ascii=False, default=str)[:6000]}\n\n"
        f"=== 宏观行业指标 ===\n{json.dumps(edb, ensure_ascii=False, default=str)[:8000]}\n\n"
        f"=== ESG 评级 ===\n{json.dumps(esg, ensure_ascii=False, default=str)[:3500]}\n\n"
        f"=== 持仓基金深度（仓位 / 经理 / 同类排名 / 申赎）===\n{json.dumps(fund_deep, ensure_ascii=False, default=str)[:6000]}\n\n"
        f"=== A 股一致预期 EPS / 前向 PE ===\n{json.dumps(eps_forecast, ensure_ascii=False, default=str)[:2500]}\n\n"
        f"=== 港股一致预期 EPS（腾讯 / 重庆机电）===\n{json.dumps(hk_eps, ensure_ascii=False, default=str)[:4000]}\n\n"
        f"=== cz100 V5 量化策略持仓对照 ===\n{json.dumps(cz_v5, ensure_ascii=False, default=str)[:3000]}\n\n"
        f"=== A 股持仓近 14 天券商研报 ===\n{json.dumps(research, ensure_ascii=False, default=str)[:4000]}\n\n"
        f"=== 下 14 天宏观经济日历（中国 + 国际）===\n{json.dumps(macro_cal, ensure_ascii=False, default=str)[:3500]}\n\n"
        f"=== QDII 重仓美股信号 ===\n{json.dumps(qdii_us, ensure_ascii=False, default=str)[:3500]}\n\n"
        f"=== 数据采集元信息（仅供附录段参考，不要在正文出现）===\n{cache_info}\n"
    )


def write_report(date_str: str, brief: str, meta: dict) -> Path:
    reports_dir = project_root() / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"{date_str}-fundamental.md"
    body = (
        f"# Portfolio Fundamental Review — {date_str}\n\n"
        f"**Generated**: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"**Backend**: {meta.get('backend')} ({meta.get('elapsed', 0):.1f}s)\n"
        f"**iFind cache**: {meta.get('cache_info')}\n\n"
        "---\n\n"
        f"{brief.strip()}\n\n"
        "---\n\n"
        "## 数据采集元信息\n\n"
        f"- 调用统计: `{json.dumps(meta.get('call_stats'), ensure_ascii=False)}`\n"
    )
    path.write_text(body, encoding="utf-8")
    return path


def main() -> int:
    today = yyyy_mm_dd()
    t0 = time.time()
    print(f"[1/6] fundamental review for {today}", flush=True)

    print("[2/6] phase: holdings news (7d, 5 calls)", flush=True)
    news = fetch_phase_news()
    print(f"      news targets={len(news)}", flush=True)

    print("[3/6] phase: holdings events (cached 1d, 5 calls)", flush=True)
    events = fetch_phase_events()
    print(f"      events targets={len(events)}", flush=True)

    print("[4/6] phase: EDB indicators (cached 25d, 4 calls)", flush=True)
    edb = fetch_phase_edb()
    print(f"      edb indicators={len(edb)}", flush=True)

    print("[5/7] phase: ESG (cached 30d, 3 calls)", flush=True)
    esg = fetch_phase_esg()
    print(f"      esg targets={len(esg)}", flush=True)

    print("[6/8] phase: fund deep (em_pingzhong, 12h cache, 7 calls)", flush=True)
    fund_deep = fetch_phase_fund_deep()
    print(f"      fund_deep targets={len(fund_deep)}", flush=True)

    print("[7/11] phase: A-share EPS forecast (forward PE)", flush=True)
    eps_forecast = fetch_phase_eps_forecast()
    print(f"      eps_forecast targets={len(eps_forecast)}", flush=True)

    print("[8/11] phase: HK EPS forecast (iFind, 7d cache)", flush=True)
    hk_eps = fetch_phase_hk_eps()
    print(f"      hk_eps targets={len(hk_eps)}", flush=True)

    print("[9/11] phase: cz100 V5 量化对照", flush=True)
    cz_v5 = fetch_phase_cz_v5()
    print(f"      cz_v5: n_holdings={cz_v5.get('current', {}).get('n_holdings')}", flush=True)

    print("[10/12] phase: A 股研报追踪", flush=True)
    research = fetch_phase_research()
    print(f"      research: {len(research)} targets", flush=True)

    print("[11/13] phase: 宏观经济日历（中国 + 国际）", flush=True)
    macro_cal = fetch_phase_macro_calendar()
    print(f"      macro: cn={macro_cal.get('n_cn')} intl={macro_cal.get('n_intl')}", flush=True)

    print("[12/13] phase: QDII 重仓美股信号（Finnhub）", flush=True)
    qdii_us = fetch_phase_qdii_us()
    print(f"      qdii_us: {len(qdii_us)} targets", flush=True)

    cache_info = cache_stats()
    print(f"      ifind cache: {cache_info}", flush=True)

    print("[13/13] LLM + write report + send mail", flush=True)
    prompt = build_prompt(news, events, edb, esg, fund_deep, eps_forecast, hk_eps, cz_v5, research, macro_cal, qdii_us, cache_info)
    print(f"      prompt length={len(prompt)} chars", flush=True)
    llm = call_llm(prompt)
    if not llm["ok"]:
        print(f"      ❌ LLM failed: stderr={llm['stderr'][:200]!r}", flush=True)
        return 2
    brief = llm["content"]
    backend = llm["backend"]
    elapsed = llm["elapsed"]
    print(f"      ✅ LLM {backend} in {elapsed:.1f}s ({len(brief)} chars)", flush=True)

    try:
        from scripts.report_lint import lint_report
        _li = lint_report(brief)
        if _li["total"]:
            print(f"      ⚠️ lint: {_li['total']} hits", flush=True)
    except Exception as _e:  # noqa: BLE001
        print(f"      lint error (graceful): {_e}", flush=True)

    meta = {
        "backend": backend,
        "elapsed": elapsed,
        "cache_info": json.dumps(cache_info, ensure_ascii=False),
        "call_stats": {
            "news_calls": len(news),
            "events_calls": len(events),
            "edb_calls": len(edb),
            "esg_calls": len(esg),
        },
    }

    report_path = write_report(today, brief, meta)
    print(f"      report saved: {report_path}", flush=True)

    subject = f"[周度基本面复核 {today}] portfolio thesis review"
    body = (
        f"周度基本面复核报告（基于 iFind 同花顺 + EDB + ESG）。\n"
        f"调用统计：news={len(news)}, events={len(events)}, edb={len(edb)}, esg={len(esg)}\n"
        f"iFind 缓存：alive {cache_info.get('alive')}/{cache_info.get('total')} 条\n\n"
        f"{brief}"
    )
    try:
        mail_result = send_mail(
            MAIL_TO,
            subject,
            body,
            attachments=[str(report_path)],
            md_attachment_name=f"{today}-fundamental.md",
        )
        print(f"      mail result: {mail_result}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"      mail failed: {exc}", flush=True)

    # DingTalk 推送（2026-06-10 新增）
    try:
        from common import push_dingtalk
        dt = push_dingtalk(
            title=f"投资简报｜周度基本面复核 {today}",
            body_md=f"# 📊 投资简报｜周度基本面复核 {today}\n\n{brief}\n\n---\n_iFind 同花顺数据，自动推送 by portfolio-tracker cron_",
        )
        print(f"      dingtalk: {dt}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"      dingtalk exception (graceful): {exc}", flush=True)

    print(f"[done] total elapsed={time.time()-t0:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
