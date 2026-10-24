#!/usr/bin/env python3
"""trigger_alert_monitor — 盘中触发位实时监控

每 30 分钟 cron 跑（交易日 9:30-15:30），扫所有持仓触发档位：
  - 黄金 USD/oz：cost $4350 / 5% 临界 $4135 / 加仓 $4000 / 激进减仓 $3700
  - 002207 净值估算：止盈三档 2.55 / 2.69 / 2.85
  - 兴业银锡 PE-TTM 区间 15-28（用今日实时价 + 最新 EPS）
  - 腾讯 PE-TTM 区间 12-22（用今日实时价 + 最新 EPS）
  - 腾讯 425 反弹收复（加仓信号 1）：盘中触及 ≤425 后又收复 >425，一次性触发
  - 腾讯南向连续 3 天净买入（加仓信号 2）：近 3 个交易日 hk/ggt/top10 每天 total_net > 0
        且至少 1 天 > 5 亿 HKD，一次性触发
  - 天弘 016665 — 30 日峰值回撤 ≥ 8%（一次性 latched，建议止盈/减仓评估）
        fund/nav 是 T+1/T+2 滞后；本检测每日 1 次足够（不要 30 分钟）
  - 天弘 016665 — 累计 +85% 提醒（一次性，低优先级；当前 NAV 已 +270% 高于此阈值，
        首次跑会立即触发并标记为 historic）

状态机：data/trigger_state.json 记录每个档位**当前**位置，仅当跨越档位时推钉钉。
"tencent_425_reclaim" / "tencent_southbound_3d" / "tianhong_drawdown_8pct" /
"tianhong_016665_gain_85pct" 是一次性 latched 触发字段，已触发后只能人工
reset（直接编辑 trigger_state.json 删掉对应 key 即可重新武装）。
连续 15:30 已收盘后停止盘中监控（让 closing brief 接管）。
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
    query_fin_data,
    push_dingtalk,
    yyyymmdd,
)

STATE_FILE = SCRIPT_DIR.parent / "data" / "trigger_state.json"
STATE_FILE.parent.mkdir(parents=True, exist_ok=True)


# ───────────── 触发档位定义 ─────────────

GOLD_LEVELS = [
    ("cost_5pct_warning", 4135.0, "🟡", "黄金距成本 -5% 警戒"),
    ("add_zone_below", 4000.0, "🟢", "黄金到达分批加仓位 $4000"),
    ("reduce_aggressive", 3700.0, "🔴", "黄金触发激进减仓位 $3700"),
]

FUND_002207_LEVELS = [
    ("take_profit_1", 2.55, "🟢", "002207 净值到达止盈第一档 2.55"),
    ("take_profit_2", 2.69, "🟢", "002207 净值到达止盈第二档 2.69"),
    ("take_profit_3", 2.85, "🟢", "002207 净值到达止盈第三档 2.85"),
]

XYYX_PE_LOW = 15.0
XYYX_PE_HIGH = 28.0
TENCENT_PE_LOW = 12.0
TENCENT_PE_HIGH = 22.0

# 腾讯加仓信号 1：425 反弹收复（盘中触及 ≤425 又收复 >425，一次性触发）
TENCENT_RECLAIM_LEVEL = 425.0

# 腾讯加仓信号 2：南向连续 3 天净买入，至少 1 天净买入 > 5 亿 HKD
TENCENT_SB_DAYS = 3
TENCENT_SB_BIG_DAY_HKD = 5e8

# 天弘 016665 — 30 日峰值回撤 8% (一次性触发, latched 等人工 reset)
# 备注：本基金净值 fund/nav 走 Tushare T+1/T+2，本检测建议每日 1 次（不要 30min）。
TIANHONG_016665_TS_CODE = "016665.OF"
TIANHONG_016665_WINDOW_DAYS = 30           # 滚动窗口（交易日）
TIANHONG_016665_DRAWDOWN_PCT = 0.08        # 回撤阈值 8%
# 二级触发位（累计 +85% 提醒）— 优先级低，单次提示；当前 NAV 已 +270%，作为历史档案保留
TIANHONG_016665_GAIN_LEVEL_PCT = 0.85
TIANHONG_016665_INIT_NAV = 1.0             # 累计收益基准（基金面值）


# ───────────── 状态读写 ─────────────

def _load_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_state(s: dict) -> None:
    STATE_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


# ───────────── 数据获取 ─────────────

def _fetch_gold_usd() -> float | None:
    try:
        p = query_fin_data("/api/v1/realtime/precious-metals", {})
        for it in p.get("items", []) or []:
            if it.get("product_key") == "hf_XAU":
                price = it.get("current_price")
                if isinstance(price, (int, float)):
                    return float(price)
    except Exception:  # noqa: BLE001
        pass
    return None


def _fetch_002207_nav_estimate() -> float | None:
    """估算今日 002207 净值（重仓股加权）。简化版：从 em_pingzhong 取最新净值。"""
    try:
        from em_pingzhong_fund import fetch_pingzhong
        r = fetch_pingzhong("002207")
        if r.get("ok"):
            nwt = r["data"].get("Data_netWorthTrend") or []
            if nwt and isinstance(nwt[-1], dict):
                return float(nwt[-1].get("y"))
    except Exception:  # noqa: BLE001
        pass
    return None


def _fetch_stock_realtime(symbol: str) -> float | None:
    try:
        p = query_fin_data("/api/v1/realtime/quotes", {"symbols": symbol})
        items = p.get("items") or []
        if items:
            return float(items[0].get("last")) if isinstance(items[0].get("last"), (int, float)) else None
    except Exception:  # noqa: BLE001
        pass
    return None


def _fetch_eps_ttm_xyyx() -> float | None:
    """兴业银锡 EPS-TTM。从 fin-data 拿 fina-indicator。"""
    try:
        p = query_fin_data(
            "/api/v1/findata/fina/indicator",
            {"ts_code": "000426.SZ", "limit": 4},
        )
        items = p.get("items") or []
        if items:
            # 累计近 4 期单季 EPS
            total = sum(float(it.get("dt_eps") or 0) for it in items[:4])
            return total if total > 0 else None
    except Exception:  # noqa: BLE001
        pass
    return None


def _fetch_eps_ttm_tencent() -> float | None:
    try:
        p = query_fin_data(
            "/api/v1/findata/hk/fina/indicator",
            {"ts_code": "00700.HK", "limit": 4},
        )
        items = p.get("items") or []
        if items:
            return float(items[0].get("eps_ttm") or 0) or None
    except Exception:  # noqa: BLE001
        pass
    return None


def _fetch_tencent_quote() -> dict | None:
    """拿腾讯 00700 实时行情：last + low + high。"""
    try:
        p = query_fin_data("/api/v1/realtime/quotes", {"symbols": "hk00700"})
        items = p.get("items") or []
        if items:
            it = items[0]
            last = it.get("last")
            low = it.get("low")
            high = it.get("high")
            if isinstance(last, (int, float)) and isinstance(low, (int, float)):
                return {
                    "last": float(last),
                    "low": float(low),
                    "high": float(high) if isinstance(high, (int, float)) else None,
                }
    except Exception:  # noqa: BLE001
        pass
    return None


def _fetch_fund_nav_history(ts_code: str, limit: int = 40) -> list[dict] | None:
    """拉某只基金最近 N 个 NAV 行（按 nav_date 倒序）。

    用于天弘 016665 滚动 30 日窗口峰值 + 回撤检测。
    fund/nav 是 T+1/T+2 滞后，本检测每日 1 次足够。
    """
    try:
        p = query_fin_data(
            "/api/v1/findata/fund/nav",
            {"ts_code": ts_code, "limit": limit},
        )
        items = p.get("items") or []
        return items if items else None
    except Exception:  # noqa: BLE001
        return None


def _fetch_tencent_southbound_recent() -> list[dict] | None:
    """拿腾讯 00700 近 ~10 个交易日的南向资金净流入，按 trade_date 倒序聚合。

    Returns: [{"trade_date": "20260618", "total_net_hkd": -1.97e9}, ...]
    """
    # 拉过去 14 个日历日，足够覆盖 3 个交易日（含周末/节假日）
    try:
        from datetime import datetime, timedelta
        end = datetime.now()
        start = end - timedelta(days=14)
        p = query_fin_data(
            "/api/v1/findata/hk/ggt/top10",
            {
                "ts_code": "00700.HK",
                "start_date": start.strftime("%Y%m%d"),
                "end_date": end.strftime("%Y%m%d"),
            },
        )
        items = p.get("items") or []
        if not items:
            return []
        # 一天可能有多行（market_type=2 沪市渠道 / =4 深市渠道），按日聚合
        agg: dict[str, float] = {}
        for it in items:
            td = it.get("trade_date")
            if not td:
                continue
            sh = float(it.get("sh_net_amount") or 0)
            sz = float(it.get("sz_net_amount") or 0)
            agg[td] = agg.get(td, 0.0) + sh + sz
        rows = [{"trade_date": td, "total_net_hkd": agg[td]} for td in sorted(agg.keys(), reverse=True)]
        return rows
    except Exception:  # noqa: BLE001
        return None


# ───────────── 档位扫描 ─────────────

def _zone_for_gold(price: float) -> str:
    """返回当前价所在区间 key。"""
    if price <= 3700:
        return "below_aggressive_reduce"
    if price <= 4000:
        return "in_add_zone"
    if price <= 4135:
        return "in_5pct_warning"
    return "above_warning"


def _zone_for_002207(nav: float) -> str:
    if nav >= 2.85:
        return "above_tp3"
    if nav >= 2.69:
        return "above_tp2"
    if nav >= 2.55:
        return "above_tp1"
    return "below_tp1"


def _zone_for_pe(pe: float, low: float, high: float) -> str:
    if pe < low:
        return "undervalued"
    if pe > high:
        return "overvalued"
    return "in_range"


# ───────────── 主流程 ─────────────

def check_and_alert() -> dict:
    """执行一次扫描，返回 changes。"""
    state = _load_state()
    new_state = dict(state)
    alerts: list[str] = []
    snapshot = {}

    # 黄金
    gold_usd = _fetch_gold_usd()
    if isinstance(gold_usd, (int, float)):
        snapshot["gold_usd"] = gold_usd
        zone = _zone_for_gold(gold_usd)
        prev = state.get("gold_zone")
        new_state["gold_zone"] = zone
        if zone != prev:
            label_map = {
                "below_aggressive_reduce": ("🔴", f"金价 ${gold_usd:.2f} 跌破激进减仓位 $3700"),
                "in_add_zone": ("🟢", f"金价 ${gold_usd:.2f} 进入分批加仓区 (≤$4000)"),
                "in_5pct_warning": ("🟡", f"金价 ${gold_usd:.2f} 跌破成本 -5% 警戒位 $4135"),
                "above_warning": ("🟢", f"金价 ${gold_usd:.2f} 回到 $4135 上方"),
            }
            icon, msg = label_map.get(zone, ("ℹ️", f"金价 zone={zone}"))
            alerts.append(f"{icon} {msg}（前一档位 {prev or '初次'}）")

    # 002207
    nav_002207 = _fetch_002207_nav_estimate()
    if isinstance(nav_002207, (int, float)):
        snapshot["002207_nav"] = nav_002207
        zone = _zone_for_002207(nav_002207)
        prev = state.get("002207_zone")
        new_state["002207_zone"] = zone
        if zone != prev and zone != "below_tp1":  # 只在跨越止盈档位时提醒
            label_map = {
                "above_tp1": f"🟢 002207 净值 {nav_002207:.4f} 达到止盈第一档 ≥2.55，准备减仓 1/3",
                "above_tp2": f"🟢 002207 净值 {nav_002207:.4f} 达到止盈第二档 ≥2.69，再减 1/3",
                "above_tp3": f"🟢 002207 净值 {nav_002207:.4f} 达到止盈第三档 ≥2.85，清剩余",
            }
            alerts.append(label_map.get(zone, f"002207 zone={zone}"))

    # 兴业银锡 PE
    xyyx_price = _fetch_stock_realtime("sz000426")
    xyyx_eps = _fetch_eps_ttm_xyyx()
    if isinstance(xyyx_price, (int, float)) and isinstance(xyyx_eps, (int, float)) and xyyx_eps > 0:
        pe = xyyx_price / xyyx_eps
        snapshot["xyyx_pe"] = round(pe, 2)
        zone = _zone_for_pe(pe, XYYX_PE_LOW, XYYX_PE_HIGH)
        prev = state.get("xyyx_pe_zone")
        new_state["xyyx_pe_zone"] = zone
        if zone != prev:
            label_map = {
                "undervalued": f"🟢 兴业银锡 PE-TTM {pe:.2f} 跌破合理区间下界 {XYYX_PE_LOW}（低估）",
                "overvalued": f"🔴 兴业银锡 PE-TTM {pe:.2f} 突破合理区间上界 {XYYX_PE_HIGH}（高估）",
                "in_range": f"🟡 兴业银锡 PE-TTM {pe:.2f} 回到合理区间 [{XYYX_PE_LOW}-{XYYX_PE_HIGH}]",
            }
            alerts.append(label_map[zone])

    # 腾讯 PE + 425 反弹收复（共用一次实时行情查询）
    tencent_quote = _fetch_tencent_quote()
    tencent_price = tencent_quote["last"] if tencent_quote else None
    tencent_eps = _fetch_eps_ttm_tencent()
    if isinstance(tencent_price, (int, float)) and isinstance(tencent_eps, (int, float)) and tencent_eps > 0:
        pe = tencent_price / tencent_eps
        snapshot["tencent_pe"] = round(pe, 2)
        zone = _zone_for_pe(pe, TENCENT_PE_LOW, TENCENT_PE_HIGH)
        prev = state.get("tencent_pe_zone")
        new_state["tencent_pe_zone"] = zone
        if zone != prev:
            label_map = {
                "undervalued": f"🟢 腾讯 PE-TTM {pe:.2f} 跌破合理区间下界 {TENCENT_PE_LOW}（低估）",
                "overvalued": f"🔴 腾讯 PE-TTM {pe:.2f} 突破合理区间上界 {TENCENT_PE_HIGH}（高估）",
                "in_range": f"🟡 腾讯 PE-TTM {pe:.2f} 回到合理区间",
            }
            alerts.append(label_map[zone])

    # 触发 A：腾讯 425 反弹收复（加仓信号 1，一次性）
    if tencent_quote is not None:
        snapshot["tencent_last"] = tencent_quote["last"]
        snapshot["tencent_low"] = tencent_quote["low"]
        prev_reclaim = state.get("tencent_425_reclaim")
        if not prev_reclaim:  # 未触发过才检测
            if tencent_quote["low"] <= TENCENT_RECLAIM_LEVEL and tencent_quote["last"] > TENCENT_RECLAIM_LEVEL:
                new_state["tencent_425_reclaim"] = {
                    "triggered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "low": tencent_quote["low"],
                    "last": tencent_quote["last"],
                }
                alerts.append(
                    f"🟢 腾讯加仓信号 1 触发：盘中触及 {tencent_quote['low']:.2f} (≤ {TENCENT_RECLAIM_LEVEL}) "
                    f"已收复至 {tencent_quote['last']:.2f}（>{TENCENT_RECLAIM_LEVEL}）。建议按计划加仓。"
                )
        else:
            new_state["tencent_425_reclaim"] = prev_reclaim  # 保留已触发记录

    # 触发 B：腾讯南向连续 3 天净买入（加仓信号 2，一次性，每天收盘后跑一次足够）
    sb_rows = _fetch_tencent_southbound_recent()
    if sb_rows is not None and len(sb_rows) >= TENCENT_SB_DAYS:
        recent = sb_rows[:TENCENT_SB_DAYS]
        snapshot["tencent_southbound_recent3"] = [
            {"d": r["trade_date"], "net_hkd_yi": round(r["total_net_hkd"] / 1e8, 2)} for r in recent
        ]
        prev_sb = state.get("tencent_southbound_3d")
        all_positive = all(r["total_net_hkd"] > 0 for r in recent)
        has_big_day = any(r["total_net_hkd"] > TENCENT_SB_BIG_DAY_HKD for r in recent)
        if not prev_sb:
            if all_positive and has_big_day:
                new_state["tencent_southbound_3d"] = {
                    "triggered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "recent": [
                        {"trade_date": r["trade_date"], "total_net_hkd": r["total_net_hkd"]} for r in recent
                    ],
                }
                detail = " / ".join(
                    f"{r['trade_date']} +{r['total_net_hkd']/1e8:.2f}亿" for r in recent
                )
                alerts.append(
                    f"🟢 腾讯加仓信号 2 触发：南向连续 {TENCENT_SB_DAYS} 天净买入（{detail}），"
                    f"至少 1 天 > {TENCENT_SB_BIG_DAY_HKD/1e8:.0f}亿 HKD。建议按计划加仓。"
                )
        else:
            new_state["tencent_southbound_3d"] = prev_sb

    # 天弘 016665 — 30 日峰值回撤 ≥ 8%（一次性 latched 触发，等人工 reset）
    # 二级：累计 +85% 一次性提醒（当前 NAV 已远超此阈值，触发即标记为 historic）
    nav_items = _fetch_fund_nav_history(TIANHONG_016665_TS_CODE, limit=40)
    if nav_items and len(nav_items) >= 2:
        latest = nav_items[0]
        latest_nav = float(latest.get("unit_nav") or 0)
        latest_date = latest.get("nav_date")
        if latest_nav > 0:
            window = nav_items[: TIANHONG_016665_WINDOW_DAYS]
            window_max = max(float(it.get("unit_nav") or 0) for it in window)
            window_max_date = next(
                (it.get("nav_date") for it in window if float(it.get("unit_nav") or 0) == window_max),
                None,
            )
            drawdown = (window_max - latest_nav) / window_max if window_max > 0 else 0.0
            snapshot["tianhong_016665_nav_date"] = latest_date
            snapshot["tianhong_016665_unit_nav"] = round(latest_nav, 4)
            snapshot["tianhong_016665_30d_peak"] = round(window_max, 4)
            snapshot["tianhong_016665_drawdown_pct"] = round(drawdown * 100, 2)

            prev_dd = state.get("tianhong_drawdown_8pct")
            if not prev_dd:  # 未触发过才检测
                if drawdown >= TIANHONG_016665_DRAWDOWN_PCT:
                    new_state["tianhong_drawdown_8pct"] = {
                        "triggered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "nav_date": latest_date,
                        "latest_nav": latest_nav,
                        "window_max_nav": window_max,
                        "window_max_date": window_max_date,
                        "drawdown_pct": round(drawdown * 100, 2),
                    }
                    alerts.append(
                        f"🔴 天弘 016665 30 日峰值回撤 {drawdown * 100:.2f}% (≥ {TIANHONG_016665_DRAWDOWN_PCT * 100:.0f}%)：\n"
                        f"  - 30 日峰值 {window_max:.4f} ({window_max_date}) → 当前 {latest_nav:.4f} ({latest_date})\n"
                        f"  - **建议止盈 / 减仓评估**（latched，等人工 reset）"
                    )
            else:
                new_state["tianhong_drawdown_8pct"] = prev_dd  # 保留已触发记录

            # 二级触发：累计 +85%（基于面值 1.0），一次性，低优先级
            cum_gain = (latest_nav / TIANHONG_016665_INIT_NAV) - 1
            snapshot["tianhong_016665_cum_gain_pct"] = round(cum_gain * 100, 2)
            prev_gain = state.get("tianhong_016665_gain_85pct")
            if not prev_gain and cum_gain >= TIANHONG_016665_GAIN_LEVEL_PCT:
                new_state["tianhong_016665_gain_85pct"] = {
                    "triggered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "nav_date": latest_date,
                    "latest_nav": latest_nav,
                    "cum_gain_pct": round(cum_gain * 100, 2),
                }
                alerts.append(
                    f"🟢 天弘 016665 累计收益突破 +{TIANHONG_016665_GAIN_LEVEL_PCT * 100:.0f}%：\n"
                    f"  - 当前累计 +{cum_gain * 100:.1f}%（净值 {latest_nav:.4f}，面值 1.0 起算）\n"
                    f"  - 提示：继续持有 vs 部分止盈？（一次性提醒，latched）"
                )
            elif prev_gain:
                new_state["tianhong_016665_gain_85pct"] = prev_gain

    new_state["snapshot"] = snapshot
    new_state["last_check_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save_state(new_state)

    return {
        "alerts": alerts,
        "snapshot": snapshot,
        "changed": len(alerts) > 0,
    }


def main() -> int:
    print(f"[1/3] trigger monitor scan at {time.strftime('%H:%M:%S')}", flush=True)
    r = check_and_alert()
    print(f"      snapshot: {r['snapshot']}", flush=True)

    if not r["alerts"]:
        print("[2/3] no zone changes, skip push", flush=True)
        return 0

    print(f"[2/3] {len(r['alerts'])} zone changes detected:", flush=True)
    for a in r["alerts"]:
        print(f"      - {a}", flush=True)

    print("[3/3] push DingTalk", flush=True)
    body = (
        "# 🚨 投资简报｜盘中触发位告警\n\n"
        f"**时间**: {r['snapshot'] and time.strftime('%Y-%m-%d %H:%M')}\n\n"
        "## 档位跨越\n"
        + "\n".join(f"- {a}" for a in r["alerts"])
        + f"\n\n## 实时快照\n```\n{json.dumps(r['snapshot'], ensure_ascii=False, indent=2)}\n```\n\n"
        "---\n_盘中实时监控，自动推送 by portfolio-tracker cron_"
    )
    try:
        dt = push_dingtalk(title=f"投资简报｜触发位告警 {time.strftime('%H:%M')}", body_md=body)
        print(f"      dingtalk: {dt}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"      dingtalk failed: {exc}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
