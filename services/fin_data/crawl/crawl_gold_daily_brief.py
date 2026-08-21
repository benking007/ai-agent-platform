#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""贵金属每日晨报：聚合内部端点 → 落盘 markdown → 钉钉推送。

调度：APScheduler cron_tasks（Asia/Shanghai，0=周一）工作日 08:50
  cron_expr = 50 8 * * 0-4

用法:
    python3 crawl/crawl_gold_daily_brief.py
    python3 crawl/crawl_gold_daily_brief.py --date 20260821
    python3 crawl/crawl_gold_daily_brief.py --no-push
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import _repo_root  # noqa: F401

from strategies.redk.common import DISPATCH_PATH, dispatch_markdown, request_json

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_gold_daily_brief")

BJ_TZ = timezone(timedelta(hours=8))
FIN_DATA_DIR = Path(__file__).resolve().parents[1]
REPORT_DIR = FIN_DATA_DIR / "reports"

PM_ROWS = (
    ("hf_XAU", "伦敦金"),
    ("hf_XAG", "伦敦银"),
    ("hf_XPT", "铂金"),
    ("hf_XPD", "钯金"),
    ("hf_GC", "纽约金"),
    ("hf_SI", "纽约银"),
)


def _parse_date(raw: str | None) -> datetime:
    if not raw:
        return datetime.now(BJ_TZ)
    text = raw.strip().replace("/", "-")
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(text, fmt)
            return dt.replace(tzinfo=BJ_TZ)
        except ValueError:
            continue
    raise SystemExit(f"无法解析 --date={raw}，请用 YYYYMMDD 或 YYYY-MM-DD")


def _fmt_num(value: Any, digits: int = 2) -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "--"
    if n != n:
        return "--"
    return f"{n:,.{digits}f}"


def _fmt_pct(value: Any) -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "--"
    if n != n:
        return "--"
    sign = "+" if n >= 0 else ""
    return f"{sign}{n:.2f}%"


def _fmt_delta(value: Any, unit: str = "") -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "--"
    if n != n:
        return "--"
    sign = "+" if n >= 0 else ""
    suffix = f" {unit}" if unit else ""
    return f"{sign}{n:.2f}{suffix}"


def _safe_get(payload: dict[str, Any], *keys: str, default: Any = None) -> Any:
    cur: Any = payload
    for key in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(key)
    return default if cur is None else cur


def _fetch(path: str, params: dict[str, Any] | None = None, timeout: float = 25.0) -> dict[str, Any]:
    payload = request_json("GET", path, params=params, timeout=timeout)
    if not isinstance(payload, dict):
        return {"success": False, "error": "invalid_payload"}
    return payload


def _collect() -> dict[str, Any]:
    pm = _fetch(
        "/api/v1/realtime/precious-metals",
        {"products": "hf_XAU,hf_XAG,hf_XPT,hf_XPD,hf_GC,hf_SI"},
        timeout=12,
    )
    extra = _fetch("/api/v1/composite/gold-market-extra", timeout=25)
    ctx = _fetch("/api/v1/composite/gold-context", {"window_years": 3}, timeout=25)
    news = _fetch("/api/v1/composite/gold-news-sentiment", {"limit": 10}, timeout=15)
    return {"pm": pm, "extra": extra, "ctx": ctx, "news": news}


def _pm_table(pm: dict[str, Any]) -> list[str]:
    items = {str(it.get("product_key") or ""): it for it in (pm.get("items") or []) if isinstance(it, dict)}
    lines = [
        "| 品种 | 现价 | 涨跌幅 |",
        "| --- | ---: | ---: |",
    ]
    for key, label in PM_ROWS:
        it = items.get(key) or {}
        name = it.get("name") or label
        price = _fmt_num(it.get("current_price"))
        unit = str(it.get("unit") or "").strip()
        if price != "--" and unit:
            price = f"{price} {unit}"
        lines.append(f"| {name} | {price} | {_fmt_pct(it.get('change_percent'))} |")
    if not items:
        err = pm.get("error") or pm.get("detail") or "precious-metals 无数据"
        lines.append(f"| （无行情） | -- | {err} |")
    return lines


def _flow_section(extra: dict[str, Any]) -> list[str]:
    gld = _safe_get(extra, "etf", "gld", default={}) or {}
    slv = _safe_get(extra, "etf", "slv", default={}) or {}
    dxy = extra.get("dxy") or {}
    wh = extra.get("warehouse") or {}
    au = wh.get("au") or {}
    ag = wh.get("ag") or {}

    bits: list[str] = []
    if gld.get("available"):
        bits.append(
            f"- GLD：{_fmt_num(gld.get('tons'))} 吨，较上日 {_fmt_delta(gld.get('change_tons'), '吨')}"
            f"（{gld.get('date') or '--'}）"
        )
    else:
        bits.append(f"- GLD：不可用（{gld.get('error') or extra.get('error') or '无数据'}）")
    if slv.get("available"):
        bits.append(
            f"- SLV：{_fmt_num(slv.get('tons'))} 吨，较上日 {_fmt_delta(slv.get('change_tons'), '吨')}"
            f"（{slv.get('as_of') or '--'}）"
        )
    else:
        bits.append(f"- SLV：不可用（{slv.get('error') or '无数据'}）")
    if dxy.get("available"):
        bits.append(
            f"- DXY：{_fmt_num(dxy.get('value'))}（{_fmt_pct(dxy.get('change_pct'))}，{dxy.get('trade_date') or '--'}）"
        )
    else:
        bits.append(f"- DXY：不可用（{dxy.get('error') or '无数据'}）")
    if au.get("available"):
        bits.append(
            f"- 沪金仓单：{_fmt_num(au.get('vol_kg'), 0)} 千克，变化 {_fmt_delta(au.get('vol_chg_kg'), '千克')}"
        )
    else:
        bits.append(f"- 沪金仓单：不可用（{au.get('error') or '无数据'}）")
    if ag.get("available"):
        bits.append(
            f"- 沪银仓单：{_fmt_num(ag.get('vol_kg'), 0)} 千克，变化 {_fmt_delta(ag.get('vol_chg_kg'), '千克')}"
        )
    else:
        bits.append(f"- 沪银仓单：不可用（{ag.get('error') or '无数据'}）")

    read = _one_line_flow(gld, slv, dxy)
    bits.append("")
    bits.append(f"**一句话解读：** {read}")
    interp = extra.get("interpretation") or []
    if isinstance(interp, list) and interp:
        bits.append("")
        bits.append("补充：")
        for line in interp[:4]:
            bits.append(f"- {line}")
    return bits


def _one_line_flow(gld: dict[str, Any], slv: dict[str, Any], dxy: dict[str, Any]) -> str:
    gchg = gld.get("change_tons") if gld.get("available") else None
    schg = slv.get("change_tons") if slv.get("available") else None
    dpct = dxy.get("change_pct") if dxy.get("available") else None
    try:
        g = float(gchg) if gchg is not None else None
    except (TypeError, ValueError):
        g = None
    try:
        s = float(schg) if schg is not None else None
    except (TypeError, ValueError):
        s = None
    try:
        d = float(dpct) if dpct is not None else None
    except (TypeError, ValueError):
        d = None
    if g is None and s is None and d is None:
        return "资金持仓数据不足，暂不作方向判断。"
    etf_in = (g or 0) + (s or 0)
    dxy_up = d is not None and d > 0
    if etf_in > 0 and not dxy_up:
        return "ETF 持仓回升且美元偏弱，短线资金对贵金属偏友好。"
    if etf_in < 0 and dxy_up:
        return "ETF 减仓叠加美元走强，短线资金对贵金属偏谨慎。"
    if etf_in > 0:
        return "ETF 持仓净增，实物/配置盘仍在吸筹。"
    if etf_in < 0:
        return "ETF 持仓净减，需警惕短期获利了结。"
    return "ETF 持仓变化有限，资金面中性。"


def _macro_section(ctx: dict[str, Any]) -> list[str]:
    lines = ctx.get("interpretation") or []
    if not isinstance(lines, list) or not lines:
        err = ctx.get("error") or ctx.get("detail") or "gold-context 无论据"
        return [f"- {err}"]
    return [f"- {line}" for line in lines if str(line).strip()]


def _news_section(news: dict[str, Any]) -> list[str]:
    summary = news.get("summary") or {}
    items = [it for it in (news.get("items") or []) if isinstance(it, dict)]
    bull = [it for it in items if it.get("verdict") == "利多"]
    bear = [it for it in items if it.get("verdict") == "利空"]
    bull.sort(key=lambda it: int(it.get("score") or 0), reverse=True)
    bear.sort(key=lambda it: int(it.get("score") or 0))
    total = max(int(summary.get("bullish") or 0) + int(summary.get("bearish") or 0), 1)
    ratio = f"{int(summary.get('bullish') or 0)}:{int(summary.get('bearish') or 0)}"
    dominant = summary.get("dominant") or "中性"
    out = [
        f"- 多空比 {ratio}（利多 {summary.get('bullish', 0)} / 利空 {summary.get('bearish', 0)}"
        f" / 中性 {summary.get('neutral', 0)}，净分 {summary.get('net_score', 0)}，主导 {dominant}，样本约 {total}）",
        "",
        "利多 top3：",
    ]
    if bull:
        for it in bull[:3]:
            out.append(f"- [{it.get('score', 0)}] {it.get('title') or '--'}")
    else:
        out.append("- 暂无利多快讯")
    out.extend(["", "利空 top3："])
    if bear:
        for it in bear[:3]:
            out.append(f"- [{it.get('score', 0)}] {it.get('title') or '--'}")
    else:
        out.append("- 暂无利空快讯")
    return out


def _build_markdown(date_iso: str, bundle: dict[str, Any]) -> str:
    sections = [
        f"# 贵金属晨报 {date_iso}",
        "",
        "## 一、行情",
        *_pm_table(bundle.get("pm") or {}),
        "",
        "## 二、资金与持仓",
        *_flow_section(bundle.get("extra") or {}),
        "",
        "## 三、宏观论据",
        *_macro_section(bundle.get("ctx") or {}),
        "",
        "## 四、快讯情绪",
        *_news_section(bundle.get("news") or {}),
        "",
        "## 五、风险提示与免责声明",
        "- 本晨报由内部行情/宏观/快讯端点自动聚合，数据可能延迟、缺失或被上游限频降级。",
        "- 内容仅供研究参考，不构成投资建议；贵金属及矿业股波动较大，据此交易风险自负。",
        "- 钉钉推送失败不影响落盘；同日重复执行会覆盖同名 markdown，推送按事件 key 幂等。",
        "",
    ]
    return "\n".join(sections)


def _push(title: str, content: str, event_key: str, no_push: bool) -> dict[str, Any]:
    if no_push:
        logger.info("skip push (--no-push) event=%s", event_key)
        return {"ok": True, "skipped": True, "reason": "no_push", "event_key": event_key}
    if not DISPATCH_PATH.is_file():
        logger.warning("dispatch 不存在，跳过推送: %s", DISPATCH_PATH)
        return {"ok": False, "skipped": True, "error": f"dispatch_not_found: {DISPATCH_PATH}"}
    try:
        result = dispatch_markdown(
            title,
            content,
            event_key=event_key,
            report_name=f"{event_key}.md",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("钉钉推送异常（不致命）: %s", exc)
        return {"ok": False, "error": str(exc)}
    if not result.get("ok"):
        logger.warning("钉钉推送失败（不致命）: %s", result)
    elif result.get("skipped"):
        logger.info("钉钉推送已跳过: %s", result.get("reason") or "already_sent")
    else:
        logger.info("钉钉推送成功 event=%s", event_key)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="贵金属每日晨报")
    parser.add_argument("--date", type=str, default=None, help="报告日期 YYYYMMDD / YYYY-MM-DD，默认当日")
    parser.add_argument("--no-push", action="store_true", help="仅落盘，不推送钉钉")
    args = parser.parse_args()

    day = _parse_date(args.date)
    date_iso = day.strftime("%Y-%m-%d")
    date_compact = day.strftime("%Y%m%d")
    event_key = f"gold_daily_brief_{date_iso}"
    report_path = REPORT_DIR / f"gold_daily_brief_{date_compact}.md"

    logger.info("start gold_daily_brief date=%s push=%s", date_iso, not args.no_push)
    bundle = _collect()
    md = _build_markdown(date_iso, bundle)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report_path.write_text(md, encoding="utf-8")
    logger.info("wrote %s (%s bytes)", report_path, report_path.stat().st_size)

    push_result = _push(f"贵金属晨报 {date_iso}", md, event_key, args.no_push)
    summary = {
        "ok": True,
        "date": date_iso,
        "report": str(report_path),
        "event_key": event_key,
        "push": {
            "ok": bool(push_result.get("ok")),
            "skipped": bool(push_result.get("skipped")),
            "reason": push_result.get("reason"),
            "error": push_result.get("error"),
        },
        "sources": {
            "pm": bool((bundle.get("pm") or {}).get("items")),
            "extra": bool((bundle.get("extra") or {}).get("success", True)),
            "ctx": bool((bundle.get("ctx") or {}).get("interpretation")),
            "news": bool((bundle.get("news") or {}).get("items") is not None),
        },
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
