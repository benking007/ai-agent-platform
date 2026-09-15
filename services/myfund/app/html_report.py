"""Unified HTML report wrapper for workflow / automation persist.

Model (or fallback) text is treated as a body fragment. This module always
emits a complete document: doctype, charset, viewport, and inline CSS.
Chat analysis artifacts keep their own template in ``analysis_artifacts``.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from typing import Any

from .artifact_charts import (
    inject_chart_assets,
    markdown_charts_to_html,
    without_fenced_code,
)
from .validation_contracts import report_output_format

REPORT_ROOT_CLASS = "mf-report"
REPORT_BODY_CLASS = "mf-report-body"
REPORT_FOOTER_CLASS = "mf-report-footer"
DEFAULT_TITLE = "分析报告"
DISCLAIMER = "本报告仅供信息参考，不构成投资建议。投资有风险，请独立判断。"

_FENCE_RE = re.compile(
    r"^```(?:html|htm|markdown|md)?\s*\n(.*)\n```$",
    re.IGNORECASE | re.DOTALL,
)
_HTML_HINT_RE = re.compile(
    r"<(?:!doctype\s+html|html|head|body|article|section|main|div|p|h[1-6]|table|ul|ol|blockquote)\b",
    re.IGNORECASE,
)
_COMPLETE_HTML_RE = re.compile(r"(?:<!doctype\s+html|<html\b)", re.IGNORECASE)
_BODY_RE = re.compile(r"<body\b[^>]*>(.*)</body>", re.IGNORECASE | re.DOTALL)
_OWNED_BODY_RE = re.compile(
    rf'<div class="{REPORT_BODY_CLASS}">(.*?)</div>\s*'
    rf'<footer class="{REPORT_FOOTER_CLASS}">',
    re.DOTALL,
)
_TITLE_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_H1_RE = re.compile(r"<h1\b[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*$", re.MULTILINE)
_TAG_RE = re.compile(r"<[^>]+>")
_HEAD_RE = re.compile(r"<head\b[^>]*>.*?</head>", re.IGNORECASE | re.DOTALL)
_DOCTYPE_RE = re.compile(r"<!doctype[^>]*>", re.IGNORECASE)
_HTML_WRAP_RE = re.compile(r"</?html\b[^>]*>", re.IGNORECASE)

REPORT_CSS = """
:root{
  color-scheme:light dark;
  --mf-bg:#f4f1ea;--mf-paper:#fffdf8;--mf-ink:#1c1917;--mf-muted:#57534e;
  --mf-line:#e7e5e4;--mf-accent:#1d4ed8;--mf-th:#f5f5f4;--mf-code:#f5f5f4;
  --mf-pre-bg:#1c1917;--mf-pre-ink:#f5f5f4;--mf-quote:#57534e;--mf-bar:#a8a29e;
  --mf-font:"PingFang SC","Hiragino Sans GB","Noto Sans SC","Microsoft YaHei",
    "Source Han Sans SC",ui-sans-serif,system-ui,sans-serif;
  --mf-mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;
}
@media (prefers-color-scheme:dark){
  :root{
    --mf-bg:#161412;--mf-paper:#1c1917;--mf-ink:#f5f5f4;--mf-muted:#a8a29e;
    --mf-line:#44403c;--mf-accent:#93c5fd;--mf-th:#292524;--mf-code:#292524;
    --mf-pre-bg:#0c0a09;--mf-pre-ink:#e7e5e4;--mf-quote:#a8a29e;--mf-bar:#78716c;
  }
}
*{box-sizing:border-box}
html{background:var(--mf-bg)}
body{
  margin:0;padding:32px 20px 48px;background:var(--mf-bg);color:var(--mf-ink);
  font-family:var(--mf-font);font-size:16px;line-height:1.75;
}
.mf-report{
  max-width:760px;margin:0 auto;background:var(--mf-paper);
  padding:36px 40px 28px;border:1px solid var(--mf-line);
}
.mf-report-meta{margin:0 0 1.25em;color:var(--mf-muted);font-size:.82em}
.mf-report-body>:first-child{margin-top:0}
h1{font-size:1.75rem;line-height:1.3;margin:0 0 1em;font-weight:650}
h2{font-size:1.35rem;line-height:1.35;margin:1.55em 0 .7em;padding-bottom:.28em;
  border-bottom:1px solid var(--mf-line);font-weight:650}
h3{font-size:1.12rem;margin:1.25em 0 .5em;font-weight:650}
h4,h5,h6{font-size:1rem;margin:1.1em 0 .4em}
p{margin:.75em 0}
ul,ol{margin:.7em 0;padding-left:1.4em}
li{margin:.22em 0}
a{color:var(--mf-accent)}
blockquote{margin:1em 0;padding:.15em 0 .15em 1em;border-left:3px solid var(--mf-bar);
  color:var(--mf-quote)}
code{font-family:var(--mf-mono);font-size:.9em;background:var(--mf-code);
  padding:.1em .35em;border-radius:3px}
pre{margin:1em 0;padding:14px 16px;overflow-x:auto;background:var(--mf-pre-bg);
  color:var(--mf-pre-ink);border-radius:6px}
pre code{background:transparent;padding:0;color:inherit}
.mf-table-wrap,.analysis-table-wrap{overflow-x:auto;margin:1em 0}
table{width:100%;border-collapse:collapse;font-size:.94em;
  font-variant-numeric:tabular-nums}
th,td{padding:8px 10px;border-bottom:1px solid var(--mf-line);
  text-align:left;vertical-align:top;word-break:break-word}
th{background:var(--mf-th);font-weight:650}
hr{border:0;border-top:1px solid var(--mf-line);margin:1.6em 0}
sup,.footnote-ref{font-size:.75em}
.footnotes{margin-top:2em;font-size:.88em;color:var(--mf-muted)}
.mf-report-footer{margin-top:2.2em;padding-top:.9em;border-top:1px solid var(--mf-line);
  color:var(--mf-muted);font-size:.8em}
@media (max-width:640px){
  body{padding:12px}
  .mf-report{padding:20px 16px}
}
@media print{
  @page{margin:16mm}
  :root{color-scheme:light;--mf-bg:#fff;--mf-paper:#fff;--mf-ink:#111;
    --mf-muted:#444;--mf-line:#ccc;--mf-th:#f3f3f3;--mf-code:#f3f3f3;
    --mf-pre-bg:#f6f6f6;--mf-pre-ink:#111}
  body{padding:0;background:#fff;color:#111}
  .mf-report{max-width:none;border:0;padding:0}
  h2,h3{break-after:avoid}
  pre,blockquote,.mf-report-footer{break-inside:avoid}
  thead{display:table-header-group}
  tfoot{display:table-footer-group}
  tr{break-inside:avoid}
}
""".strip()


def _plain_text(value: str) -> str:
    return html.unescape(_TAG_RE.sub("", str(value or ""))).strip()


def _unwrap_fence(text: str) -> str:
    match = _FENCE_RE.fullmatch(str(text or "").strip())
    return match.group(1).strip() if match else str(text or "").strip()


def looks_like_html(text: str) -> bool:
    return bool(_HTML_HINT_RE.search(without_fenced_code(str(text or ""))))


def is_complete_html_report(text: str) -> bool:
    """True when the document has the persist skeleton and required head tags."""
    value = str(text or "")
    lower = value.lower()
    return bool(
        _COMPLETE_HTML_RE.search(value)
        and 'charset="utf-8"' in lower
        and 'name="viewport"' in lower
        and "<style>" in lower
        and f'class="{REPORT_ROOT_CLASS}"' in value
        and f'class="{REPORT_BODY_CLASS}"' in value
        and "@media print" in value
        and "prefers-color-scheme" in value
    )


def _extract_title(text: str, fallback: str | None = None) -> str:
    for pattern in (_H1_RE, _TITLE_RE):
        match = pattern.search(text)
        if match:
            title = _plain_text(match.group(1))
            if title:
                return title[:120]
    match = _MD_HEADING_RE.search(text)
    if match:
        title = re.sub(r"[*_`]", "", match.group(1)).strip()
        if title:
            return title[:120]
    title = _plain_text(fallback or "")
    return title[:120] or DEFAULT_TITLE


def _extract_body(text: str) -> str:
    owned = _OWNED_BODY_RE.search(text)
    if owned:
        return owned.group(1).strip()
    body = _BODY_RE.search(text)
    if body:
        return body.group(1).strip()
    stripped = _DOCTYPE_RE.sub("", text)
    stripped = _HEAD_RE.sub("", stripped)
    stripped = _HTML_WRAP_RE.sub("", stripped)
    return stripped.strip()


def _markdown_to_html(markdown: str) -> str:
    # Local import keeps analysis_artifacts (chat path) from importing this module.
    from .analysis_artifacts import markdown_to_html

    return markdown_to_html(markdown)


def wrap_html_document(
    body_html: str,
    *,
    title: str = DEFAULT_TITLE,
    generated_at: str | None = None,
    extra_meta: Mapping[str, Any] | None = None,
) -> str:
    """Wrap an HTML fragment as a complete, self-contained document."""
    safe_title = _plain_text(title) or DEFAULT_TITLE
    meta_bits: list[str] = []
    if generated_at:
        meta_bits.append(html.escape(str(generated_at)))
    if extra_meta:
        for key, value in extra_meta.items():
            if value in (None, ""):
                continue
            meta_bits.append(f"{html.escape(str(key))}：{html.escape(str(value))}")
    meta_html = (
        f'<header class="mf-report-meta">{html.escape(" · ".join(meta_bits))}</header>'
        if meta_bits
        else ""
    )
    return inject_chart_assets(
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(safe_title)}</title>\n"
        f"<style>{REPORT_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        f'<article class="{REPORT_ROOT_CLASS}">\n'
        f"{meta_html}"
        f'<div class="{REPORT_BODY_CLASS}">\n'
        f"{body_html}\n"
        "</div>\n"
        f'<footer class="{REPORT_FOOTER_CLASS}">{html.escape(DISCLAIMER)}</footer>\n'
        "</article>\n"
        "</body>\n"
        "</html>\n"
    )


def render_html_report(
    content: str,
    *,
    title: str | None = None,
    generated_at: str | None = None,
    extra_meta: Mapping[str, Any] | None = None,
) -> str:
    """Normalize a Markdown body or HTML fragment into a complete document."""
    text = _unwrap_fence(content)
    if looks_like_html(text):
        body = markdown_charts_to_html(_extract_body(text))
        resolved_title = _extract_title(text, title)
    else:
        body = _markdown_to_html(text)
        resolved_title = _extract_title(text, title)
    if not body:
        body = f"<p>{html.escape(text)}</p>" if text else "<p></p>"
    return wrap_html_document(
        body,
        title=resolved_title,
        generated_at=generated_at,
        extra_meta=extra_meta,
    )


def prepare_persisted_report(
    content: str,
    output_contract: Mapping[str, Any] | None = None,
    *,
    title: str | None = None,
    generated_at: str | None = None,
    extra_meta: Mapping[str, Any] | None = None,
) -> str:
    """Persist-time entry: wrap HTML reports; leave Markdown / JSON unchanged."""
    contract = output_contract if isinstance(output_contract, Mapping) else {}
    artifact_type = str(contract.get("artifact_type") or "report").strip().lower()
    if artifact_type == "structured":
        return str(content or "")
    if report_output_format(contract) != "html":
        return str(content or "")
    return render_html_report(
        content,
        title=title,
        generated_at=generated_at,
        extra_meta=extra_meta,
    )
