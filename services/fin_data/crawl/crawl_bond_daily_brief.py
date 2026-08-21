#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""债市每日晨报：聚合内部端点 → 落盘 markdown → 钉钉推送。

调度：APScheduler cron_tasks（Asia/Shanghai，0=周一）工作日 08:55
  cron_expr = 55 8 * * 0-4

用法:
    python3 crawl/crawl_bond_daily_brief.py
    python3 crawl/crawl_bond_daily_brief.py --date 20260821
    python3 crawl/crawl_bond_daily_brief.py --no-push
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
logger = logging.getLogger("crawl_bond_daily_brief")

BJ_TZ = timezone(timedelta(hours=8))
FIN_DATA_DIR = Path(__file__).resolve().parents[1]
REPORT_DIR = FIN_DATA_DIR / "reports"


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


def _as_float(value: Any) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n != n:
        return None
    return n


def _fmt_num(value: Any, digits: int = 2) -> str:
    n = _as_float(value)
    if n is None:
        return "--"
    return f"{n:.{digits}f}"


def _fmt_pct_pts(value: Any, digits: int = 2) -> str:
    n = _as_float(value)
    if n is None:
        return "--"
    return f"{n:.{digits}f}%"


def _fmt_bp(value: Any, digits: int = 1) -> str:
    n = _as_float(value)
    if n is None:
        return "--"
    sign = "+" if n >= 0 else ""
    return f"{sign}{n:.{digits}f}bp"


def _fmt_chg_pct(value: Any) -> str:
    n = _as_float(value)
    if n is None:
        return "--"
    sign = "+" if n >= 0 else ""
    return f"{sign}{n:.2f}%"


def _safe_get(payload: Any, *keys: str, default: Any = None) -> Any:
    cur: Any = payload
    for key in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(key)
    return default if cur is None else cur


def _fetch(path: str, params: dict[str, Any] | None = None, timeout: float = 45.0) -> dict[str, Any]:
    payload = request_json("GET", path, params=params, timeout=timeout)
    if not isinstance(payload, dict):
        return {"success": False, "error": "invalid_payload"}
    return payload


def _find_term(curve: Any, term: str) -> dict[str, Any] | None:
    if not isinstance(curve, list):
        return None
    for row in curve:
        if isinstance(row, dict) and row.get("term") == term:
            return row
    return None


def _find_fut(items: Any, code: str) -> dict[str, Any] | None:
    if not isinstance(items, list):
        return None
    for row in items:
        if isinstance(row, dict) and row.get("code") == code:
            return row
    return None


def _find_etf(items: Any, symbol: str) -> dict[str, Any] | None:
    if not isinstance(items, list):
        return None
    for row in items:
        if isinstance(row, dict) and str(row.get("symbol") or "").startswith(symbol):
            return row
    return None


def _hist_daily_bp(hist: Any) -> float | None:
    if not isinstance(hist, list) or len(hist) < 2:
        return None
    rows = [r for r in hist if isinstance(r, dict) and r.get("date") and r.get("value") is not None]
    rows.sort(key=lambda r: str(r.get("date")))
    if len(rows) < 2:
        return None
    last = _as_float(rows[-1].get("value"))
    prev = _as_float(rows[-2].get("value"))
    if last is None or prev is None:
        return None
    return round((last - prev) * 100.0, 1)


def _load_today_snapshot(date_iso: str) -> dict[str, Any] | None:
    """当日 bond_daily_snapshot 有行则返回，无则 None。失败不抛。"""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT trade_date, cn_1y, cn_2y, cn_5y, cn_10y, cn_30y, "
                "us_y2, us_y5, us_y10, us_y30, us_tips_10y, "
                "dr007, policy_rate, drift_bp, shibor_on, shibor_3m, "
                "lpr_1y, lpr_5y, fut_t, fut_tf, fut_ts, dxy, cn_us_spread "
                "FROM bond_daily_snapshot WHERE trade_date = %s",
                (date_iso,),
            ).fetchone()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("brief snapshot read fail: %s", exc)
        return None
    if not row:
        return None
    return dict(row) if not isinstance(row, dict) else row


def _overlay_overview_from_snapshot(ov: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
    """用当日快照覆盖问财相关块，避免额度受限时晨报 --。"""
    out = dict(ov)
    items = dict(out.get("items") or {})
    trade = snap.get("trade_date")
    date_s = str(trade).replace("-", "")[:8] if trade else ""
    note = f"库，{trade}"
    cn_curve = []
    for term, col in (
        ("1Y", "cn_1y"),
        ("2Y", "cn_2y"),
        ("5Y", "cn_5y"),
        ("10Y", "cn_10y"),
        ("30Y", "cn_30y"),
    ):
        val = _as_float(snap.get(col))
        if val is None:
            continue
        cn_curve.append({"term": term, "value": val, "date": date_s, "note": note})
    if cn_curve:
        items["cn_curve"] = cn_curve
    funding = dict(items.get("funding") or {})
    dr = _as_float(snap.get("dr007"))
    pol = _as_float(snap.get("policy_rate"))
    if dr is not None:
        funding["dr007_latest"] = {"date": date_s, "value": dr}
    if pol is not None:
        funding["policy_rate"] = {"date": date_s, "value": pol, "name": "七日逆回购利率"}
    drift = _as_float(snap.get("drift_bp"))
    if drift is not None:
        funding["drift_bp"] = drift
    if dr is not None or pol is not None:
        funding["note"] = note
        items["funding"] = funding
    us = dict(items.get("us_tycr") or {})
    for field, col in (("y2", "us_y2"), ("y5", "us_y5"), ("y10", "us_y10"), ("y30", "us_y30")):
        val = _as_float(snap.get(col))
        if val is not None:
            us[field] = val
    if us.get("y10") is not None and not us.get("date"):
        us["date"] = date_s
    if us:
        items["us_tycr"] = us
    shibor = dict(items.get("shibor") or {})
    for field, col in (("on", "shibor_on"), ("3m", "shibor_3m")):
        val = _as_float(snap.get(col))
        if val is not None:
            shibor[field] = val
    if shibor:
        if not shibor.get("date"):
            shibor["date"] = date_s
        items["shibor"] = shibor
    lpr = dict(items.get("lpr") or {})
    for field, col in (("1y", "lpr_1y"), ("5y", "lpr_5y")):
        val = _as_float(snap.get(col))
        if val is not None:
            lpr[field] = val
    if lpr:
        if not lpr.get("date"):
            lpr["date"] = date_s
        items["lpr"] = lpr
    t_close = _as_float(snap.get("fut_t"))
    if t_close is not None:
        futures = list(items.get("futures") or [])
        found = False
        for row in futures:
            if isinstance(row, dict) and row.get("code") == "T":
                row["close"] = t_close
                found = True
                break
        if not found:
            futures.append({"code": "T", "label": "T", "close": t_close, "trade_date": date_s})
        items["futures"] = futures
    out["items"] = items
    notes = list(out.get("notes") or [])
    notes.append(note)
    out["notes"] = notes
    out["_from_snapshot"] = True
    if out.get("success") is False:
        out["success"] = True
    return out


def _collect(date_iso: str) -> dict[str, Any]:
    overview = _fetch("/api/v1/composite/bond-overview", timeout=50)
    news = _fetch("/api/v1/composite/bond-news-sentiment", {"limit": 20}, timeout=20)
    snap = _load_today_snapshot(date_iso)
    if snap and isinstance(overview, dict):
        overview = _overlay_overview_from_snapshot(overview, snap)
        logger.info("brief overlay snapshot trade_date=%s cn_10y=%s", date_iso, snap.get("cn_10y"))
    elif snap:
        overview = _overlay_overview_from_snapshot({"success": True, "items": {}, "notes": []}, snap)
        logger.info("brief snapshot-only trade_date=%s", date_iso)
    return {"overview": overview, "news": news, "snapshot": bool(snap)}


def _rates_section(ov: dict[str, Any]) -> list[str]:
    items = ov.get("items") or {}
    cn = items.get("cn_curve") or []
    us = items.get("us_tycr") or {}
    hist = items.get("cn_10y_hist") or []
    cn10 = _find_term(cn, "10Y") or {}
    cn30 = _find_term(cn, "30Y") or {}
    us10 = _as_float(us.get("y10") if isinstance(us, dict) else None)
    cn10v = _as_float(cn10.get("value"))
    spread = None if cn10v is None or us10 is None else cn10v - us10
    cn10_bp = _hist_daily_bp(hist)
    return [
        f"- 中债 10Y：{_fmt_pct_pts(cn10v, 4)}，日变动 {_fmt_bp(cn10_bp)}"
        f"（{cn10.get('date') or ov.get('date_label') or '--'}，"
        f"{'库' if (cn10.get('note') or '').startswith('库') or ov.get('_from_snapshot') else '问财'}）",
        f"- 中债 30Y：{_fmt_pct_pts(cn30.get('value'), 4)}，日变动 --（无 30Y 历史序列，未伪造）"
        f"（{cn30.get('date') or '--'}）",
        f"- 美债 10Y：{_fmt_pct_pts(us10, 2)}（{us.get('date') if isinstance(us, dict) else '--'}）",
        f"- 中美 10Y 利差：{_fmt_num(spread, 2)} pct",
    ]


def _funding_section(ov: dict[str, Any]) -> list[str]:
    items = ov.get("items") or {}
    funding = items.get("funding") or {}
    shibor = items.get("shibor") or {}
    dr = funding.get("dr007_latest") or {}
    pol = funding.get("policy_rate") or {}
    return [
        f"- DR007：{_fmt_pct_pts(dr.get('value'), 4)}（{dr.get('date') or '--'}）",
        f"- 政策 7D OMO：{_fmt_pct_pts(pol.get('value'), 2)}，偏离 {_fmt_bp(funding.get('drift_bp'))}",
        f"- Shibor 3M：{_fmt_pct_pts(shibor.get('3m'), 4)}（{shibor.get('date') or '--'}）",
    ]


def _futures_etf_section(ov: dict[str, Any]) -> list[str]:
    items = ov.get("items") or {}
    t_main = _find_fut(items.get("futures"), "T") or {}
    tlt = _find_etf(items.get("etf"), "TLT") or {}
    tlt_price = tlt.get("price")
    tlt_line = f"- TLT：{_fmt_num(tlt_price, 2)}"
    if tlt.get("available") is False:
        tlt_line = "- TLT：—（限频未取到，未伪造）"
    else:
        tlt_line += f"，涨跌 {_fmt_chg_pct(tlt.get('change_pct'))}"
    return [
        f"- T 主力：{_fmt_num(t_main.get('close'), 3)}（{t_main.get('ts_code') or 'T'}），"
        f"涨跌 {_fmt_chg_pct(t_main.get('pct'))}（{t_main.get('trade_date') or '--'}）",
        tlt_line,
    ]


def _news_label(item: dict[str, Any]) -> str:
    verdict = item.get("verdict")
    if verdict:
        return str(verdict)
    sent = item.get("sentiment")
    if sent == "bullish":
        return "利多"
    if sent == "bearish":
        return "利空"
    return "中性"


def _news_section(news: dict[str, Any]) -> list[str]:
    if news.get("success") is False:
        return [f"- 快讯情绪不可用（{news.get('error') or news.get('detail') or '上游失败'}）"]
    items = [it for it in (news.get("items") or []) if isinstance(it, dict)]
    summary = news.get("summary") or {}
    filt = news.get("filter") or {}
    out = [
        f"- 筛选 {filt.get('returned', len(items))}/{filt.get('raw_count', '--')}，"
        f"利多 {summary.get('bullish', 0)} / 利空 {summary.get('bearish', 0)}"
        f" / 中性 {summary.get('neutral', 0)}，主导 {summary.get('dominant') or '中性'}",
        "",
        "Top 3：",
    ]
    if not items:
        out.append("- 暂无匹配债券快讯")
        return out
    for it in items[:3]:
        out.append(
            f"- [{_news_label(it)} {it.get('score', 0)}] {it.get('title') or '--'}"
        )
    return out


def _build_markdown(date_iso: str, bundle: dict[str, Any]) -> str:
    ov = bundle.get("overview") or {}
    news = bundle.get("news") or {}
    sections = [
        f"# 债市晨报 {date_iso}",
        "",
        "## 一、利率",
        *_rates_section(ov if isinstance(ov, dict) else {}),
        "",
        "## 二、资金面",
        *_funding_section(ov if isinstance(ov, dict) else {}),
        "",
        "## 三、期货与 ETF",
        *_futures_etf_section(ov if isinstance(ov, dict) else {}),
        "",
        "## 四、快讯 Top 3",
        *_news_section(news if isinstance(news, dict) else {}),
        "",
        "## 五、风险提示与免责声明",
        "- 本晨报由内部 bond-overview / bond-news-sentiment 自动聚合，数据可能延迟、缺失或被上游限频降级。",
        "- 中债约当日 17:00 后更新；美债 Treasury 多为 T+1。内容仅供研究参考，不构成投资建议。",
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
        logger.warning("钉钉推送异常: %s", exc)
        return {"ok": False, "error": str(exc)}
    if not result.get("ok"):
        logger.warning("钉钉推送失败: %s", result)
    elif result.get("skipped"):
        logger.info("钉钉推送已跳过: %s", result.get("reason") or "already_sent")
    else:
        logger.info("钉钉推送成功 event=%s", event_key)
    return result


def _collect_ok(bundle: dict[str, Any]) -> bool:
    ov = bundle.get("overview") or {}
    news = bundle.get("news") or {}
    ov_ok = isinstance(ov, dict) and ov.get("success") is not False and isinstance(ov.get("items"), dict)
    news_ok = isinstance(news, dict) and news.get("success") is not False
    return bool(ov_ok or news_ok)


def main() -> int:
    parser = argparse.ArgumentParser(description="债市每日晨报")
    parser.add_argument("--date", type=str, default=None, help="报告日期 YYYYMMDD / YYYY-MM-DD，默认当日")
    parser.add_argument("--no-push", action="store_true", help="仅落盘，不推送钉钉")
    args = parser.parse_args()

    day = _parse_date(args.date)
    date_iso = day.strftime("%Y-%m-%d")
    date_compact = day.strftime("%Y%m%d")
    event_key = f"bond_daily_brief_{date_iso}"
    report_path = REPORT_DIR / f"bond_daily_brief_{date_compact}.md"

    logger.info("start bond_daily_brief date=%s push=%s", date_iso, not args.no_push)
    try:
        bundle = _collect(date_iso)
    except Exception as exc:  # noqa: BLE001
        logger.error("collect failed: %s", exc)
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1

    md = _build_markdown(date_iso, bundle)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report_path.write_text(md, encoding="utf-8")
    logger.info("wrote %s (%s bytes)", report_path, report_path.stat().st_size)

    push_result = _push(f"债市晨报 {date_iso}", md, event_key, args.no_push)
    collect_ok = _collect_ok(bundle)
    push_ok = bool(push_result.get("ok"))
    ok = collect_ok and push_ok
    summary = {
        "ok": ok,
        "date": date_iso,
        "report": str(report_path),
        "event_key": event_key,
        "push": {
            "ok": push_ok,
            "skipped": bool(push_result.get("skipped")),
            "reason": push_result.get("reason"),
            "error": push_result.get("error"),
        },
        "sources": {
            "overview": bool((bundle.get("overview") or {}).get("success", True)),
            "snapshot": bool(bundle.get("snapshot")),
            "news": bool((bundle.get("news") or {}).get("items") is not None)
            and (bundle.get("news") or {}).get("success") is not False,
        },
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
