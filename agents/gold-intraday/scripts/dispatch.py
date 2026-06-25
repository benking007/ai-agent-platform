#!/usr/bin/env python3
"""Unified report dispatcher for stock-tracker.

Takes a markdown file + title, pushes to DingTalk + Email simultaneously.

CLI:
  python3 scripts/dispatch.py --title "ST 日报 2026-06-17" --md reports/2026-06-17-daily.md
  python3 scripts/dispatch.py --title "..." --md reports/...md --channels email,dingtalk
  python3 scripts/dispatch.py --title "..." --md reports/...md --channels dingtalk --test
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import push_dingtalk, send_mail  # noqa: E402

DEFAULT_MAIL_TO = "ben.wangzj@gmail.com"
DINGTALK_MAX_CHARS = 4000  # 留缓冲 (限额 ~20k 字节，4096 显示后会折叠)


def _truncate_for_dingtalk(md: str, footer_path: str | None = None) -> str:
    """Trim long markdown to fit DingTalk display; append tail link."""
    footer_lines: list[str] = []
    if footer_path:
        footer_lines.append(f"\n\n---\n📎 完整报告: `{footer_path}`")
    footer = "".join(footer_lines)
    budget = DINGTALK_MAX_CHARS - len(footer)
    if len(md) <= budget:
        return md + footer
    return md[:budget].rstrip() + "\n\n... [已截断]" + footer


def dispatch(
    title: str,
    md_path: Path | str | None = None,
    md_content: str | None = None,
    channels: list[str] | None = None,
    mail_to: str = DEFAULT_MAIL_TO,
    extra_attachments: list[str] | None = None,
) -> dict:
    """Push the report to selected channels. Returns a dict of per-channel results.

    Exactly one of (md_path, md_content) must be provided.
    """
    if md_path is None and md_content is None:
        raise ValueError("Must provide md_path or md_content")
    if md_content is None:
        md_path = Path(md_path)
        md_content = md_path.read_text(encoding="utf-8")
    elif md_path is not None:
        md_path = Path(md_path)

    channels = channels or ["email", "dingtalk"]
    results: dict = {"title": title, "channels": {}}

    # ---- DingTalk ----
    if "dingtalk" in channels:
        body = _truncate_for_dingtalk(
            md_content,
            footer_path=str(md_path) if md_path else None,
        )
        # Prepend an H1 title so DingTalk renders nicely if title not already first line
        if not body.lstrip().startswith("#"):
            body = f"# {title}\n\n{body}"
        try:
            r = push_dingtalk(title, body)
        except Exception as exc:  # noqa: BLE001
            r = {"ok": False, "error": f"exception: {exc}"}
        results["channels"]["dingtalk"] = r

    # ---- Email ----
    if "email" in channels:
        try:
            r = send_mail(
                mail_to, title, md_content,
                attachments=extra_attachments,
                md_attachment_name=(md_path.stem + ".md") if md_path else "report.md",
            )
        except Exception as exc:  # noqa: BLE001
            r = {"ok": False, "error": f"exception: {exc}"}
        results["channels"]["email"] = r

    # Overall status
    ok_flags = [r.get("ok") for r in results["channels"].values()]
    results["ok"] = all(bool(x) for x in ok_flags) if ok_flags else False
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="dispatch ST report to dingtalk + email")
    ap.add_argument("--title", required=True)
    ap.add_argument("--md", help="path to markdown report")
    ap.add_argument("--content", help="raw markdown content (overrides --md)")
    ap.add_argument("--channels", default="email,dingtalk",
                    help="comma-sep: email,dingtalk")
    ap.add_argument("--mail-to", default=DEFAULT_MAIL_TO)
    ap.add_argument("--attach", action="append", default=[],
                    help="extra file path to attach (repeatable)")
    ap.add_argument("--test", action="store_true",
                    help="send a one-line test message instead of real content")
    args = ap.parse_args()

    if args.test:
        title = args.title
        content = (
            f"# {title}\n\n"
            "**test from stock-tracker dispatch**\n\n"
            "如果你看到这条消息，说明 dispatch.py 通道注册正常。\n"
        )
        result = dispatch(
            title=title, md_content=content,
            channels=[c.strip() for c in args.channels.split(",") if c.strip()],
            mail_to=args.mail_to,
        )
    else:
        if not args.md and not args.content:
            print("[dispatch] need --md or --content (or --test)", file=sys.stderr)
            return 2
        result = dispatch(
            title=args.title,
            md_path=args.md,
            md_content=args.content,
            channels=[c.strip() for c in args.channels.split(",") if c.strip()],
            mail_to=args.mail_to,
            extra_attachments=args.attach or None,
        )

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
