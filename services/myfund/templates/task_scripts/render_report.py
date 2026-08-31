#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把快照渲染为研报草稿。定时报告默认 hit=true，供 harness 再润色。"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from _common import add_common_args, emit, load_params, load_snapshot


def _fund_report_lines(title: str, date: str, snapshot: dict, params: dict) -> list[str]:
    funds = snapshot.get("funds") if isinstance(snapshot.get("funds"), list) else []
    n = len(funds)
    port = snapshot.get("port_est_pct")
    if port is None and isinstance(snapshot.get("port_estimate"), dict):
        port = snapshot["port_estimate"].get("port_est_pct")
    lines = [
        f"# {title} · {date}",
        "",
        f"数据截止：{date} {datetime.now().strftime('%H:%M')}（昨日披露净值 + 今日预估）",
        "",
        "## 一句话结论",
        "",
        f"覆盖 {n} 只自选基金" + (f"，组合等权估算 {port}%" if port is not None else "。"),
        "",
        "## 组合概览",
        "",
        f"- 基金数：{n}",
        f"- 加权估算：{port if port is not None else '未估出'}（{snapshot.get('weight_mode') or params.get('weight_mode') or 'equal'}）",
        "",
    ]
    industries = snapshot.get("industry_exposure") or []
    if industries:
        lines.extend(["## 行业暴露", ""])
        for item in industries[:12]:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"- {item.get('industry')} 权重 {item.get('weight_pct')}% "
                f"昨涨跌 {item.get('change_pct')} 涉及 {', '.join(item.get('funds') or [])}"
            )
        lines.append("")
    stocks = snapshot.get("stock_exposure") or snapshot.get("shared_stocks") or []
    if stocks:
        lines.extend(["## 穿透个股", ""])
        for item in stocks[:15]:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"- {item.get('name')} {item.get('asset_code')} "
                f"穿透 {item.get('weight_pct')}% 共持 {item.get('fund_count')}"
            )
        lines.append("")
    conc = snapshot.get("concentration") or []
    if conc or snapshot.get("port_hhi") is not None:
        lines.extend(
            [
                "## 集中度",
                "",
                f"- 组合行业 HHI：{snapshot.get('port_hhi')}（>2500 高集中）",
                f"- 个股 CR5：{snapshot.get('cr5')}",
                "",
            ]
        )
        for item in conc[:12]:
            if isinstance(item, dict):
                lines.append(
                    f"- {item.get('name')} {item.get('code')} top10 {item.get('top10_pct')}%"
                )
        lines.append("")
    matrix = snapshot.get("overlap_matrix") or []
    if matrix:
        lines.extend(["## 个股重叠", ""])
        for item in matrix[:12]:
            if isinstance(item, dict):
                lines.append(
                    f"- {item.get('a')} vs {item.get('b')} 余弦 {item.get('cosine')} "
                    f"共持 {item.get('shared_count')}"
                )
        lines.append("")
    drift = snapshot.get("style_drift") or []
    if drift:
        lines.extend(["## 风格漂移", ""])
        for item in drift:
            if isinstance(item, dict):
                lines.append(
                    f"- {item.get('name')} {item.get('code')} {item.get('status')} "
                    f"宣称 {item.get('claimed')} / 实际 {item.get('actual_industry')}"
                )
        lines.append("")
    risks = snapshot.get("risks") or []
    if risks:
        lines.extend(["## 风险清单", ""])
        for item in risks:
            if isinstance(item, dict):
                lines.append(f"- [{item.get('level')}] {item.get('detail')}")
        lines.append("")
    lines.extend(["## 今日观察清单", "", "- 以上为草稿，executor 按快照润色，禁止买卖建议。", ""])
    return lines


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
    if snapshot.get("industry_exposure") or snapshot.get("concentration") or snapshot.get("overlap_matrix"):
        lines = _fund_report_lines(title, args.date, snapshot, params)
        emit(True, data={"hit": True, "detail": "基金报告草稿已生成", "report": "\n".join(lines)})
        return 0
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
