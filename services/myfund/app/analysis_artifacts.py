"""按需分析回答的 Markdown + HTML 产物生成。"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone

from .artifact_charts import fenced_blocks, inject_chart_assets, render_chart_block
from .artifacts import write_artifact
from .automation_public_text import prepare_public_artifact_text

_SOURCE_TITLE_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?主要公开来源\s*[:：]?\s*(?:\*\*)?\s*$"
)
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*$")
# CommonMark thematic break：0-3 空格 + 同一符号（-/*/_）3+ 个（可空格分隔）
_HR_RE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
_CORE_INLINE_RE = re.compile(r"^\s*(?:\*\*)?核心结论(?:\*\*)?\s*[:：]\s*(.+?)\s*$")
_SLUG_ALLOWED_RE = re.compile(r"[^\w\u4e00-\u9fff-]+", re.UNICODE)


def detect_analysis_artifact(answer, events) -> bool:
    """仅当事件流实际调用过 load_analysis_guide 时识别为分析产物。"""
    del answer
    for event in events or []:
        if not isinstance(event, dict):
            continue
        probe = " ".join(
            str(event.get(key) or "")
            for key in ("label", "kind", "type", "name", "tool")
        ).lower()
        if "load_analysis_guide" in probe:
            return True
    return False


def _title_from(question: str, answer: str) -> str:
    for line in str(answer or "").splitlines():
        match = _HEADING_RE.match(line)
        if match:
            title = re.sub(r"[*_`]", "", match.group(2)).strip()
            if title:
                return title[:120]
    title = " ".join(str(question or "").split()).strip("？?。.")
    return title[:120] or "分析报告"


def _slugify(title: str) -> str:
    value = _SLUG_ALLOWED_RE.sub("-", str(title or "").strip())
    value = re.sub(r"-+", "-", value).strip("-_ ")
    return value[:60].rstrip("-_ ") or "analysis"


def _split_table_row(line: str) -> list[str]:
    raw = str(line).strip()
    raw = raw.removeprefix("|").removesuffix("|")
    return [cell.strip() for cell in raw.split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _split_table_row(line)
    return bool(cells) and all(
        re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) for cell in cells
    )


def _inline_html(value: str) -> str:
    escaped = html.escape(str(value or ""), quote=True)
    link_re = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", re.IGNORECASE)
    escaped = link_re.sub(
        lambda match: (
            f'<a href="{match.group(2)}" target="_blank" rel="noopener noreferrer">'
            f"{match.group(1)}</a>"
        ),
        escaped,
    )
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"__([^_]+)__", r"<strong>\1</strong>", escaped)
    return escaped


def markdown_to_html(markdown: str) -> str:
    """Convert fenced charts before the ordinary escaped Markdown renderer."""
    text = str(markdown or "").replace("\r\n", "\n")
    output: list[str] = []
    previous = 0
    for start, end, language, payload, closed in fenced_blocks(text):
        if start > previous:
            output.append(_markdown_text_to_html(text[previous:start]))
        output.append(
            render_chart_block(payload, closed=closed)
            if language == "chart"
            else f"<pre><code>{html.escape(payload)}</code></pre>"
        )
        previous = end
    if previous < len(text):
        output.append(_markdown_text_to_html(text[previous:]))
    return "\n".join(output)


def _markdown_text_to_html(markdown: str) -> str:
    """标准库实现的轻量 Markdown 转换器，输出已转义的 HTML 片段。"""
    lines = str(markdown or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i = 0
    in_code = False
    code_lines: list[str] = []
    list_tag: str | None = None

    def close_list() -> None:
        nonlocal list_tag
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = None

    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            if in_code:
                out.append(
                    f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>"
                )
                code_lines = []
                in_code = False
            else:
                close_list()
                in_code = True
            i += 1
            continue
        if in_code:
            code_lines.append(line)
            i += 1
            continue
        if not line.strip():
            close_list()
            i += 1
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            close_list()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline_html(heading.group(2))}</h{level}>")
            i += 1
            continue
        if _HR_RE.match(line):
            close_list()
            out.append("<hr>")
            i += 1
            continue
        if (
            "|" in line
            and i + 1 < len(lines)
            and "|" in lines[i + 1]
            and _is_table_separator(lines[i + 1])
        ):
            close_list()
            headers = _split_table_row(line)
            out.append('<div class="analysis-table-wrap"><table><thead><tr>')
            out.extend(f"<th>{_inline_html(cell)}</th>" for cell in headers)
            out.append("</tr></thead><tbody>")
            i += 2
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                cells = _split_table_row(lines[i])
                out.append("<tr>")
                for index in range(len(headers)):
                    cell = cells[index] if index < len(cells) else ""
                    out.append(f"<td>{_inline_html(cell)}</td>")
                out.append("</tr>")
                i += 1
            out.append("</tbody></table></div>")
            continue
        list_match = re.match(r"^\s*([-*+] |\d+[.)] )(.+)$", line)
        if list_match:
            marker, item = list_match.groups()
            tag = "ol" if marker[0].isdigit() else "ul"
            if list_tag != tag:
                close_list()
                out.append(f"<{tag}>")
                list_tag = tag
            out.append(f"<li>{_inline_html(item)}</li>")
            i += 1
            continue
        if line.startswith(">"):
            close_list()
            out.append(f"<blockquote>{_inline_html(line[1:].lstrip())}</blockquote>")
            i += 1
            continue
        close_list()
        paragraph = [line.strip()]
        i += 1
        while i < len(lines) and lines[i].strip():
            if _HEADING_RE.match(lines[i]) or re.match(
                r"^\s*([-*+] |\d+[.)] )", lines[i]
            ):
                break
            if _HR_RE.match(lines[i]):
                break
            if (
                "|" in lines[i]
                and i + 1 < len(lines)
                and _is_table_separator(lines[i + 1])
            ):
                break
            paragraph.append(lines[i].strip())
            i += 1
        out.append(f"<p>{'<br>'.join(_inline_html(item) for item in paragraph)}</p>")
    if in_code:
        out.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
    close_list()
    return chr(10).join(out)


def _split_sources(markdown: str) -> tuple[str, str]:
    lines = str(markdown or "").replace("\r\n", "\n").split("\n")
    start = None
    for index, line in enumerate(lines):
        if _SOURCE_TITLE_RE.match(line):
            start = index
            break
    if start is None:
        return str(markdown or ""), ""
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if _HEADING_RE.match(lines[index]):
            end = index
            break
    body = "\n".join(lines[:start] + lines[end:]).strip()
    source = "\n".join(lines[start + 1 : end]).strip()
    return body, source


def _core_conclusion(markdown: str) -> str:
    lines = str(markdown or "").replace("\r\n", "\n").split("\n")
    for index, line in enumerate(lines):
        inline = _CORE_INLINE_RE.match(line)
        if inline:
            return re.sub(r"\s+", " ", inline.group(1)).strip()[:600]
        heading = _HEADING_RE.match(line)
        if heading and "核心结论" in heading.group(2):
            paragraphs: list[str] = []
            for following in lines[index + 1 :]:
                if _HEADING_RE.match(following):
                    break
                if following.strip():
                    paragraphs.append(following.strip())
                elif paragraphs:
                    break
            return re.sub(r"\s+", " ", " ".join(paragraphs)).strip()[:600]
    return ""


def _render_sections(markdown: str) -> str:
    lines = str(markdown or "").splitlines()
    chunks: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if _HEADING_RE.match(line) and current:
            chunks.append(current)
            current = []
        current.append(line)
    if current:
        chunks.append(current)
    if not chunks:
        return ""
    rendered = []
    for chunk in chunks:
        rendered.append(
            f'<section class="analysis-section-card">{markdown_to_html(chr(10).join(chunk))}</section>'
        )
    return chr(10).join(rendered)


def _html_document(title: str, markdown: str) -> str:
    body, sources = _split_sources(markdown)
    conclusion = _core_conclusion(markdown)
    banner = ""
    if conclusion:
        banner = (
            '<div class="analysis-conclusion-banner">'
            '<div class="analysis-conclusion-label">核心结论</div>'
            f"<p>{_inline_html(conclusion)}</p></div>"
        )
    source_block = ""
    if sources:
        source_block = (
            '<details class="analysis-sources" open><summary>主要公开来源</summary>'
            f'<div class="analysis-source-body">{markdown_to_html(sources)}</div></details>'
        )
    css = """
      :root { color-scheme: light; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: #f5f7fb; color: #1f2937; }
      * { box-sizing: border-box; }
      body { margin: 0; padding: 28px; background: #f5f7fb; line-height: 1.7; }
      .analysis-shell { max-width: 980px; margin: 0 auto; }
      .analysis-conclusion-banner { padding: 22px 24px; border-radius: 16px; background: #172033; color: #fff; box-shadow: 0 12px 28px rgba(23,32,51,.16); }
      .analysis-conclusion-label { color: #b9c9ff; font-size: 12px; font-weight: 700; letter-spacing: .12em; }
      .analysis-conclusion-banner p { margin: 8px 0 0; font-size: 18px; line-height: 1.65; }
      h1 { margin: 26px 0 18px; font-size: 30px; line-height: 1.25; color: #111827; }
      .analysis-section-card { margin: 14px 0; padding: 22px 24px; border: 1px solid #e5e9f2; border-radius: 14px; background: #fff; box-shadow: 0 4px 14px rgba(31,41,55,.05); overflow-x: auto; }
      .analysis-section-card h1, .analysis-section-card h2, .analysis-section-card h3, .analysis-section-card h4 { margin-top: 0; color: #16213a; line-height: 1.35; }
      .analysis-section-card p { margin: 10px 0; }
      .analysis-section-card ul, .analysis-section-card ol { padding-left: 24px; }
      table { width: 100%; min-width: 420px; border-collapse: collapse; font-size: 14px; }
      th, td { padding: 10px 12px; border-bottom: 1px solid #e7ebf2; text-align: left; vertical-align: top; }
      th { background: #f4f6fa; color: #374151; font-weight: 700; }
      code { padding: 2px 5px; border-radius: 5px; background: #eef1f7; font-size: .9em; }
      pre { padding: 14px; overflow: auto; border-radius: 9px; background: #172033; color: #eef2ff; }
      pre code { padding: 0; background: transparent; }
      a { color: #315bdc; text-decoration: underline; }
      blockquote { margin: 12px 0; padding-left: 14px; border-left: 3px solid #9eb2ff; color: #536078; }
      .analysis-sources { margin-top: 16px; border: 1px solid #dfe5f0; border-radius: 12px; background: #fff; overflow: hidden; }
      .analysis-sources summary { padding: 14px 18px; color: #263451; cursor: pointer; font-weight: 700; }
      .analysis-source-body { padding: 0 18px 14px; }
      .analysis-source-body p { margin: 8px 0; }
      .analysis-footer { padding: 22px 4px 4px; color: #7a8497; font-size: 12px; text-align: center; }
      @media (max-width: 640px) { body { padding: 14px; } h1 { font-size: 24px; } .analysis-conclusion-banner, .analysis-section-card { padding: 17px; } .analysis-conclusion-banner p { font-size: 16px; } }
    """
    return inject_chart_assets(
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{css}</style></head><body>"
        '<main class="analysis-shell">'
        f"{banner}<h1>{html.escape(title)}</h1>{_render_sections(body)}{source_block}"
        '<footer class="analysis-footer">本页面仅供信息参考，不构成任何投资建议。投资有风险，请独立判断。</footer>'
        "</main></body></html>"
    )


def _unique_stem(user_id: int, slug: str) -> str:
    from .artifacts import user_artifacts_dir

    root = user_artifacts_dir(user_id) / "analyses"
    root.mkdir(parents=True, exist_ok=True)
    for index in range(1, 10_000):
        suffix = "" if index == 1 else f"_{index}"
        base = slug[: 60 - len(suffix)].rstrip("-_ ")
        candidate = f"{base}{suffix}"
        if (
            not (root / f"{candidate}.md").exists()
            and not (root / f"{candidate}.html").exists()
        ):
            return candidate
    raise RuntimeError("分析产物重名次数超过上限")


def generate_analysis_artifacts(
    user_id: int, session_id: int, question: str, answer: str
) -> dict:
    """将分析回答成对写入 analyses/，返回用户 artifacts 相对路径。"""
    del session_id
    body = prepare_public_artifact_text(answer or "")
    if not body:
        raise ValueError("analysis artifact has no publishable body")
    title = _title_from(question, body)
    date_prefix = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
    slug = _slugify(question or title)
    stem = _unique_stem(user_id, f"{date_prefix}-{slug}")
    md_result = write_artifact(user_id, stem, body, "md", relative_dir="analyses")
    html_result = write_artifact(
        user_id,
        stem,
        _html_document(title, body),
        "html",
        relative_dir="analyses",
    )
    return {
        "title": title,
        "md_rel": md_result["path"],
        "html_rel": html_result["path"],
    }
