#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gold_microwave_monitor — 黄金（伦敦金 XAU/USD）短波告警 daemon

两层告警：
  1) 超短波：1 分钟滑动窗口里，当前价相对 60 秒前 ±1.0% → 推送，同向 5 分钟冷却
  2) 日内：相对当日开盘价首次 ±2.0% → 推送（每日各一次），振幅 ≥3% 也单独推一次

切日点：北京时间 06:00（伦敦 23:00 收盘、纽约 17:00 EST 切日，国际现货金惯例）。
数据源：fin-data /api/v1/realtime/precious-metals 的 hf_XAU。
推送通道：钉钉（push_dingtalk）。
状态持久化：data/gold_microwave_state.json，崩溃可恢复日内 high/low/open 与已触发标志。

每秒抓一次价；如果上游 fetch 失败，sleep 后重试，不崩。
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time
from collections import deque
from datetime import datetime, timezone, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import query_fin_data, push_dingtalk  # noqa: E402

BJ_TZ = timezone(timedelta(hours=8))
STATE_FILE = SCRIPT_DIR.parent / "data" / "gold_microwave_state.json"
STATE_FILE.parent.mkdir(parents=True, exist_ok=True)

# ───────── 参数（可通过环境变量覆盖）─────────
INTERVAL_SEC = float(os.environ.get("GOLD_INTERVAL_SEC", "1.0"))
ULTRA_WINDOW_SEC = int(os.environ.get("GOLD_ULTRA_WINDOW_SEC", "60"))
ULTRA_THRESHOLD_PCT = float(os.environ.get("GOLD_ULTRA_THRESHOLD_PCT", "1.0"))
ULTRA_COOLDOWN_SEC = int(os.environ.get("GOLD_ULTRA_COOLDOWN_SEC", "300"))
DAILY_THRESHOLD_PCT = float(os.environ.get("GOLD_DAILY_THRESHOLD_PCT", "2.0"))
AMPLITUDE_THRESHOLD_PCT = float(os.environ.get("GOLD_AMPLITUDE_THRESHOLD_PCT", "3.0"))
DAY_CUTOFF_HOUR_BJ = int(os.environ.get("GOLD_DAY_CUTOFF_HOUR", "6"))
STATE_SAVE_INTERVAL_SEC = 60
# Outlier filter：单次 tick 与上一有效价偏离 > SANITY_MAX_TICK_PCT 视为可疑，
# 累积 SANITY_CONFIRM_TICKS 次同方向才接受为真行情，否则丢弃。
# 防 2026-06-15 13:42 那类上游单点闪烁污染告警 / day_high / day_low。
SANITY_MAX_TICK_PCT = float(os.environ.get("GOLD_SANITY_MAX_TICK_PCT", "1.5"))
# v2（2026-06-15）：confirm 改为 N 个不同 update_time 分钟（v1 是 3 秒），防 jin.js 单分钟 bad snapshot。
# N=2 = 真急跌延迟 1-2 分钟告警，能挡掉 19:23 那种孤立分钟坏值。
SANITY_CONFIRM_TICKS = int(os.environ.get("GOLD_SANITY_CONFIRM_TICKS", "2"))
NEWS_LOOKBACK_MIN = 15
# 触发时附新闻的关键词
NEWS_KEYWORDS = ["黄金", "金价", "美联储", "Fed", "Powell", "沃什", "伊朗", "以色列",
                 "中东", "CPI", "PCE", "非农", "失业率", "美元", "原油"]


# ───────── 状态文件 ─────────
def _empty_state(now_bj: datetime, open_price: float) -> dict:
    return {
        "day_key": now_bj.strftime("%Y-%m-%d"),
        "day_open": open_price,
        "day_open_ts": now_bj.isoformat(),
        "day_high": open_price,
        "day_low": open_price,
        "triggered_up": False,
        "triggered_down": False,
        "triggered_amp": False,
        "last_ultra_up_ts": 0.0,
        "last_ultra_down_ts": 0.0,
        "last_save_ts": 0.0,
        "started_at": now_bj.isoformat(),
    }


def load_state() -> dict | None:
    if not STATE_FILE.exists():
        return None
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def save_state(state: dict) -> None:
    try:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_FILE)
    except Exception as exc:  # noqa: BLE001
        print(f"[state] save failed: {exc}", flush=True)


# ───────── 切日点 ─────────
def _current_day_key(now_bj: datetime) -> str:
    """当前所属"黄金交易日"标签（按 06:00 切日）。"""
    if now_bj.hour < DAY_CUTOFF_HOUR_BJ:
        prev = now_bj - timedelta(days=1)
        return prev.strftime("%Y-%m-%d")
    return now_bj.strftime("%Y-%m-%d")


def need_reset_day(state: dict, now_bj: datetime) -> bool:
    return state.get("day_key") != _current_day_key(now_bj)


# ───────── 数据 ─────────
def fetch_xau_usd() -> tuple[float, str] | None:
    """返回 (price, update_time HH:MM:SS)；上游冻结时 update_time 不变。"""
    try:
        r = query_fin_data("/api/v1/realtime/precious-metals", {"products": "hf_XAU"})
    except Exception:  # noqa: BLE001
        return None
    items = (r or {}).get("items") or []
    for it in items:
        if it.get("product_key") == "hf_XAU":
            v = it.get("current_price")
            t = str(it.get("update_time") or "")
            if isinstance(v, (int, float)) and v > 0:
                return float(v), t
    return None


def fetch_recent_news(lookback_min: int = NEWS_LOOKBACK_MIN) -> list[dict]:
    """拉最近 N 分钟内含 NEWS_KEYWORDS 的新闻（最多 2 条）。"""
    try:
        r = query_fin_data("/api/v1/aspd/news/global", {"limit": 30})
    except Exception:  # noqa: BLE001
        return []
    records = (r or {}).get("records") or []
    now_bj = datetime.now(BJ_TZ)
    cutoff = now_bj - timedelta(minutes=lookback_min)
    out: list[dict] = []
    for rec in records:
        ts_str = rec.get("time") or ""
        try:
            t = datetime.strptime(ts_str[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ_TZ)
        except Exception:  # noqa: BLE001
            continue
        if t < cutoff:
            continue
        text = (rec.get("title") or "") + (rec.get("summary") or "")
        if any(kw in text for kw in NEWS_KEYWORDS):
            out.append({"time": ts_str[11:16], "title": rec.get("title", "")[:80]})
        if len(out) >= 2:
            break
    return out


# ───────── 推送 ─────────
def _format_news_lines(news: list[dict]) -> str:
    if not news:
        return ""
    lines = "\n## 近 15min 相关新闻\n" + "\n".join(
        f"- {n['time']} {n['title']}" for n in news
    )
    return lines


def _push(title: str, body_md: str) -> None:
    try:
        r = push_dingtalk(title=title, body_md=body_md)
        print(f"[push] {title} -> {r}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[push] failed: {exc}", flush=True)


def push_ultra(direction: str, current: float, baseline: float, pct: float, state: dict) -> None:
    now = datetime.now(BJ_TZ).strftime("%H:%M:%S")
    icon = "📈" if direction == "up" else "⚠️"
    verb = "急涨" if direction == "up" else "急跌"
    news = fetch_recent_news()
    day_pct = (current - state["day_open"]) / state["day_open"] * 100 if state.get("day_open") else 0
    body = (
        f"# {icon} 黄金超短波｜{verb} {now}\n\n"
        f"**当前**: ${current:.2f}\n"
        f"**60秒前**: ${baseline:.2f}\n"
        f"**1分钟变动**: {pct:+.2f}% / {(current - baseline):+.2f}\n\n"
        f"**日内** 开 ${state.get('day_open', 0):.2f} / "
        f"高 ${state.get('day_high', 0):.2f} / "
        f"低 ${state.get('day_low', 0):.2f} / "
        f"当前 {day_pct:+.2f}%\n"
        f"{_format_news_lines(news)}\n\n"
        "---\n_盘中超短波监控 by gold-microwave-monitor_"
    )
    _push(title=f"黄金{verb} {pct:+.2f}% {now}", body_md=body)


def push_daily(direction: str, current: float, day_open: float, pct: float, state: dict) -> None:
    now = datetime.now(BJ_TZ).strftime("%H:%M:%S")
    icon = "📈" if direction == "up" else "⚠️"
    verb = "日内上涨" if direction == "up" else "日内下跌"
    news = fetch_recent_news()
    body = (
        f"# {icon} 黄金日内｜首次{verb}超 {abs(DAILY_THRESHOLD_PCT)}% {now}\n\n"
        f"**当前**: ${current:.2f}\n"
        f"**今日开盘**: ${day_open:.2f} (切日 06:00 北京时间)\n"
        f"**日内涨跌**: {pct:+.2f}% / {(current - day_open):+.2f}\n"
        f"**日内 高/低**: ${state.get('day_high', 0):.2f} / ${state.get('day_low', 0):.2f}\n"
        f"{_format_news_lines(news)}\n\n"
        "---\n_今日仅此方向首次触发会推送_"
    )
    _push(title=f"黄金日内{verb} {pct:+.2f}%", body_md=body)


def push_amplitude(current: float, day_open: float, day_high: float, day_low: float, amp_pct: float) -> None:
    now = datetime.now(BJ_TZ).strftime("%H:%M:%S")
    news = fetch_recent_news()
    body = (
        f"# 🌊 黄金日内波动加剧 {now}\n\n"
        f"**当前**: ${current:.2f}\n"
        f"**今日开盘**: ${day_open:.2f}\n"
        f"**日内 高/低**: ${day_high:.2f} / ${day_low:.2f}\n"
        f"**当日振幅**: {amp_pct:.2f}% （首次突破 {AMPLITUDE_THRESHOLD_PCT}% 阈值）\n"
        f"{_format_news_lines(news)}\n\n"
        "---\n_即使涨跌相抵，振幅大本身也是风险信号_"
    )
    _push(title=f"黄金振幅 {amp_pct:.2f}%", body_md=body)


# ───────── 主循环 ─────────
_stop = False


def _on_signal(signum, frame):  # noqa: ARG001
    global _stop
    _stop = True
    print(f"[signal] received {signum}, stopping...", flush=True)


def run() -> int:
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    print("=== gold_microwave_monitor start ===", flush=True)
    print(
        f"  interval={INTERVAL_SEC}s window={ULTRA_WINDOW_SEC}s "
        f"ultra={ULTRA_THRESHOLD_PCT}% cooldown={ULTRA_COOLDOWN_SEC}s "
        f"daily={DAILY_THRESHOLD_PCT}% amp={AMPLITUDE_THRESHOLD_PCT}% "
        f"cutoff_h={DAY_CUTOFF_HOUR_BJ}",
        flush=True,
    )

    window: deque[tuple[float, float]] = deque()
    state = load_state()
    last_log_ts = 0.0
    last_valid_price: float | None = None
    suspect_count = 0
    suspect_minutes: set[str] = set()  # sanity v2：按 jin.js update_time 分钟计 confirm
    last_minute_seen: str | None = None  # 用于 deque 单分钟去重

    while not _stop:
        loop_start = time.time()
        fetched = fetch_xau_usd()
        now_bj = datetime.now(BJ_TZ)

        if fetched is None:
            # 数据源暂时失败：sleep 后重试，不动 state
            time.sleep(INTERVAL_SEC)
            continue
        price, update_time = fetched

        # SANITY FILTER v2（2026-06-15 19:23 误报后修正）：
        # 根因：jin.js update_time 是分钟级，连续 60 秒可能返回同一坏值快照；
        #       v1 用"3 秒 confirm"就被打穿。
        # v2：confirm 改为"N 个不同的 update_time 分钟"。同一分钟内的重复抓只算 1 次。
        # 代价：真急跌延迟 N 分钟告警（N=2 时延迟 ~1-2 min，可接受）。
        if last_valid_price is not None:
            tick_pct = (price - last_valid_price) / last_valid_price * 100
            if abs(tick_pct) > SANITY_MAX_TICK_PCT:
                if update_time and update_time not in suspect_minutes:
                    suspect_minutes.add(update_time)
                    print(
                        f"[sanity] suspicious px=${price:.2f} vs last=${last_valid_price:.2f} "
                        f"chg={tick_pct:+.2f}% minute={update_time} "
                        f"count={len(suspect_minutes)}/{SANITY_CONFIRM_TICKS}",
                        flush=True,
                    )
                if len(suspect_minutes) < SANITY_CONFIRM_TICKS:
                    elapsed = time.time() - loop_start
                    time.sleep(max(0.05, INTERVAL_SEC - elapsed))
                    continue
                # 连续 N 个不同分钟都同向异常 → 真行情，接受并清空
                print(
                    f"[sanity] accept after {SANITY_CONFIRM_TICKS} distinct minutes: "
                    f"px=${price:.2f} (real move)",
                    flush=True,
                )
                suspect_minutes.clear()
            else:
                suspect_minutes.clear()
        last_valid_price = price

        # 切日 / 初始化
        if state is None or need_reset_day(state, now_bj):
            print(f"[day] reset/init day_key={_current_day_key(now_bj)} open=${price:.2f}", flush=True)
            state = _empty_state(now_bj, price)

        # 更新 deque
        ts = loop_start
        window.append((ts, price))
        while window and window[0][0] < ts - ULTRA_WINDOW_SEC:
            window.popleft()

        # 更新日内 high/low
        state["day_high"] = max(state["day_high"], price)
        state["day_low"] = min(state["day_low"], price)

        # 1) 超短波（至少 50 秒数据才判断）
        if window[0][0] <= ts - 50:
            baseline = window[0][1]
            chg_pct = (price - baseline) / baseline * 100
            if chg_pct >= ULTRA_THRESHOLD_PCT:
                if ts - state["last_ultra_up_ts"] >= ULTRA_COOLDOWN_SEC:
                    push_ultra("up", price, baseline, chg_pct, state)
                    state["last_ultra_up_ts"] = ts
            elif chg_pct <= -ULTRA_THRESHOLD_PCT:
                if ts - state["last_ultra_down_ts"] >= ULTRA_COOLDOWN_SEC:
                    push_ultra("down", price, baseline, chg_pct, state)
                    state["last_ultra_down_ts"] = ts

        # 2) 日内 ±2%
        day_open = state["day_open"]
        day_pct = (price - day_open) / day_open * 100
        if day_pct >= DAILY_THRESHOLD_PCT and not state["triggered_up"]:
            push_daily("up", price, day_open, day_pct, state)
            state["triggered_up"] = True
        elif day_pct <= -DAILY_THRESHOLD_PCT and not state["triggered_down"]:
            push_daily("down", price, day_open, day_pct, state)
            state["triggered_down"] = True

        # 3) 振幅 ≥3%
        amp_pct = (state["day_high"] - state["day_low"]) / day_open * 100
        if amp_pct >= AMPLITUDE_THRESHOLD_PCT and not state["triggered_amp"]:
            push_amplitude(price, day_open, state["day_high"], state["day_low"], amp_pct)
            state["triggered_amp"] = True

        # 心跳 log（每分钟一次）
        if ts - last_log_ts >= 60:
            print(
                f"[hb] {now_bj.strftime('%H:%M:%S')} px=${price:.2f} "
                f"win={len(window)} day={day_pct:+.2f}% amp={amp_pct:.2f}% "
                f"up={state['triggered_up']} down={state['triggered_down']} amp_t={state['triggered_amp']}",
                flush=True,
            )
            last_log_ts = ts

        # 持久化（每分钟）
        if ts - state["last_save_ts"] >= STATE_SAVE_INTERVAL_SEC:
            state["last_save_ts"] = ts
            save_state(state)

        # 节奏
        elapsed = time.time() - loop_start
        sleep_for = max(0.05, INTERVAL_SEC - elapsed)
        time.sleep(sleep_for)

    # 退出前落盘
    if state is not None:
        save_state(state)
    print("=== gold_microwave_monitor stopped ===", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(run())
