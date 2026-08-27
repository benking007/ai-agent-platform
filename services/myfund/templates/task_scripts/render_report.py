#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把快照渲染为研报草稿。定时报告默认 hit=true，供 harness 再润色。"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from _common import add_common_args, emit, load_params, load_snapshot


def _fmt_quote(item: dict) -> str:
    symbol = item.get("symbol") or ""
    name = item.get("name") or ""
    last = item.get("last")
    pct = item.get("pct")
    if pct is None:
        pct = item.get("change_percent")
    label = f"{name} {symbol}".strip()
    bits = [label or "标的"]
    if last is not None:
        bits.append(f"最新价 {last}")
    if pct is not None:
        bits.append(f"涨跌幅 {pct}")
    return " · ".join(bits)


def main() -> int:
    parser = argparse.ArgumentParser(description="render scheduled report from snapshot")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    snapshot = load_snapshot()
    print(f"render_report task={args.task_id} date={args.date}", file=sys.stderr)

    title = str(params.get("name") or snapshot.get("name") or "定时研报")
    quotes = snapshot.get("quotes")
    if not isinstance(quotes, list):
        quotes = []
        if snapshot.get("symbol") or snapshot.get("last") is not None:
            quotes = [snapshot]
    lines = [
        f"# {title}",
        "",
        f"数据截止：{args.date} {datetime.now().strftime('%H:%M')}",
        "",
        "## 行情快照",
        "",
    ]
    if quotes:
        for item in quotes:
            if isinstance(item, dict):
                lines.append(f"- {_fmt_quote(item)}")
    else:
        lines.append("- （未取到行情）")
    news = snapshot.get("news") if isinstance(snapshot.get("news"), dict) else {}
    records = news.get("records") if isinstance(news, dict) else None
    lines.extend(["", "## 资讯", ""])
    if isinstance(records, list) and records:
        for row in records[:8]:
            if not isinstance(row, dict):
                continue
            title_n = row.get("title") or row.get("digest") or row.get("content")
            if title_n:
                lines.append(f"- {title_n}")
    else:
        lines.append("- （未取到资讯）")
    lines.extend(
        [
            "",
            "## 快照",
            "",
            "```json",
            json.dumps(snapshot, ensure_ascii=False, indent=2)[:4000],
            "```",
            "",
        ]
    )
    report = "\n".join(lines)
    emit(True, data={"hit": True, "detail": "定时研报已生成", "report": report})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
