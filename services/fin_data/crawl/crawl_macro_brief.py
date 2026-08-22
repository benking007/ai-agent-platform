#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""宏观每日简报：总览摘要 + 评分/象限 + 异动 + 政策快讯 → 落盘 markdown。

调度：APScheduler cron_tasks Asia/Shanghai 每日 08:55
  cron_expr = 55 8 * * *

用法:
    python3 crawl/crawl_macro_brief.py
    python3 crawl/crawl_macro_brief.py --date 20260822
    python3 crawl/crawl_macro_brief.py --dry-run
    python3 crawl/crawl_macro_brief.py --no-push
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
logger = logging.getLogger("crawl_macro_brief")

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


def _fmt(value: Any, digits: int = 1) -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "--"
    if n != n:
        return "--"
    return f"{n:.{digits}f}"


def _fetch(path: str, params: dict[str, Any] | None = None, timeout: float = 45.0) -> dict[str, Any]:
    payload = request_json("GET", path, params=params, timeout=timeout)
    if not isinstance(payload, dict):
        return {"success": False, "error": "invalid_payload"}
    return payload


def _collect() -> dict[str, Any]:
    overview = _fetch("/api/v1/composite/macro-overview", timeout=60)
    attr = _fetch("/api/v1/composite/macro-attribution", {"days": 7}, timeout=45)
    return {"overview": overview, "attr": attr}


def _score_section(overview: dict[str, Any]) -> list[str]:
    us = overview.get("us") or {}
    cn = overview.get("cn") or {}
    mx = overview.get("matrix") or {}
    us_mx = (mx.get("us") or us.get("matrix") or {})
    cn_mx = (mx.get("cn") or cn.get("matrix") or {})
    lines = [
        f"- 综合评分：{_fmt(overview.get('score'))}（水平：{overview.get('level') or '—'}）",
        f"- 中国评分：{_fmt(cn.get('score'))}，象限：{(cn_mx.get('quadrant') or cn.get('level') or '—')}",
        f"- 美国评分：{_fmt(us.get('score'))}，象限：{(us_mx.get('quadrant') or us.get('level') or '—')}",
    ]
    if cn_mx.get("text"):
        lines.append(f"- 中国：{cn_mx.get('text')}")
    if us_mx.get("text"):
        lines.append(f"- 美国：{us_mx.get('text')}")
    if cn_mx.get("note"):
        lines.append(f"- {cn_mx.get('note')}")
    if us_mx.get("note"):
        lines.append(f"- {us_mx.get('note')}")
    tags = overview.get("tags") or []
    if tags:
        lines.append("- 问题标签：" + "、".join(str(t) for t in tags))
    else:
        lines.append("- 问题标签：未触发")
    return lines


def _attr_section(attr: dict[str, Any]) -> list[str]:
    items = [it for it in (attr.get("items") or []) if isinstance(it, dict)]
    if not items:
        return [f"- {attr.get('note') or '近7日无超阈值异动'}"]
    lines = [f"- 共 {len(items)} 项超阈值（{attr.get('note') or ''}）", ""]
    for it in items[:12]:
        country = "美" if it.get("country") == "us" else "中"
        chg = it.get("change")
        try:
            chg_s = f"{float(chg):+.2f}"
        except (TypeError, ValueError):
            chg_s = "--"
        lines.append(
            f"- [{country}] {it.get('label') or it.get('indicator')}："
            f"{_fmt(it.get('value'), 2)}（前值 {_fmt(it.get('prev'), 2)}，Δ{chg_s}）"
            f" — {it.get('note') or ''}"
        )
        news = it.get("news") or []
        for rec in news[:2]:
            if rec.get("title"):
                lines.append(f"  - 快讯：{rec.get('title')}")
    return lines


def _policy_section(attr: dict[str, Any]) -> list[str]:
    items = [it for it in (attr.get("policy") or []) if isinstance(it, dict)]
    if not items:
        return ["- 近端政策快讯不足，未解读"]
    lines = []
    for it in items[:5]:
        verdict = it.get("verdict") or "中性"
        score = it.get("score")
        title = it.get("title") or "--"
        lines.append(f"- [{verdict} {score}] {title}")
    return lines


def _build_markdown(date_iso: str, bundle: dict[str, Any]) -> str:
    overview = bundle.get("overview") or {}
    attr = bundle.get("attr") or {}
    summary = overview.get("summary") or overview.get("note") or "总览暂缺"
    sections = [
        f"# 宏观简报 {date_iso}",
        "",
        "## 一、总览摘要",
        summary,
        "",
        "## 二、宏观评分与周期定位",
        *_score_section(overview),
        "",
        "## 三、数据异动",
        *_attr_section(attr),
        "",
        "## 四、政策快讯 top5",
        *_policy_section(attr),
        "",
        "## 五、风险提示与免责声明",
        "- 本简报由规则引擎聚合库内宏观序列与东财 7×24 快讯，无外部 LLM。",
        "- 分位评分需窗口样本≥30，不足则该项为空，不补造。",
        "- 内容仅供研究参考，不构成投资建议。",
        "",
    ]
    return "\n".join(sections)


def _push(title: str, content: str, event_key: str, no_push: bool) -> dict[str, Any]:
    if no_push:
        logger.info("skip push (dry-run/no-push) event=%s", event_key)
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
    parser = argparse.ArgumentParser(description="宏观每日简报")
    parser.add_argument("--date", type=str, default=None, help="报告日期 YYYYMMDD / YYYY-MM-DD，默认当日")
    parser.add_argument("--dry-run", action="store_true", help="落盘并打印，不推送钉钉")
    parser.add_argument("--no-push", action="store_true", help="仅落盘，不推送钉钉")
    args = parser.parse_args()

    day = _parse_date(args.date)
    date_iso = day.strftime("%Y-%m-%d")
    date_compact = day.strftime("%Y%m%d")
    event_key = f"macro_brief_{date_iso}"
    report_path = REPORT_DIR / f"macro_brief_{date_compact}.md"
    no_push = bool(args.dry_run or args.no_push)

    logger.info("start macro_brief date=%s dry_run=%s push=%s", date_iso, args.dry_run, not no_push)
    bundle = _collect()
    md = _build_markdown(date_iso, bundle)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report_path.write_text(md, encoding="utf-8")
    logger.info("wrote %s (%s bytes)", report_path, report_path.stat().st_size)

    if args.dry_run:
        print(md)
        print("---", file=sys.stderr)

    push_result = _push(f"宏观简报 {date_iso}", md, event_key, no_push)
    summary = {
        "ok": True,
        "date": date_iso,
        "report": str(report_path),
        "event_key": event_key,
        "dry_run": bool(args.dry_run),
        "push": {
            "ok": bool(push_result.get("ok")),
            "skipped": bool(push_result.get("skipped")),
            "reason": push_result.get("reason"),
            "error": push_result.get("error"),
        },
        "sources": {
            "overview": bool((bundle.get("overview") or {}).get("success", True)),
            "attribution": (bundle.get("attr") or {}).get("count"),
            "policy": len((bundle.get("attr") or {}).get("policy") or []),
        },
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
