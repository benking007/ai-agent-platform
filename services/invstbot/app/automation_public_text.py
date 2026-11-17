"""Reader-facing fragments for deterministic automation fallbacks.

Diagnostics stay in the original JSON. Never interpolate them into prose.
The editable writing policy lives in AGENTS.automation.md.
"""

from __future__ import annotations

import re

from .orchestration_core import sanitize_report_body
from .report_contract_text import project_internal_contract_json

INTERNAL_MECHANISM_RE = re.compile(
    r"主代理|子代理|[主子]\s*agent|编排|轮次|第\s*\d+\s*轮|工具|证据核验|"
    r"预算|上下文压缩|受信磁盘|确定性校验|最终化原因|脚本|超时|"
    r"\b(?:tokens?|budget|checkpoint\w*|gaps?|evidence\w*|automation_parent|"
    r"child\w*|blocking|harness|timeout|error|exception|traceback)\b|"
    r"\bHTTP\s*\d{3}\b|\bERR[-_ ]?\d+\b|错误码|"
    r"\b(?:tool|evidence|parent|child|automation|checkpoint|input|output|cached|"
    r"target_gap|gap|scope|subtask|verification|recovery|run|finalization|"
    r"missing|covered|required|resolved|remaining|reason|error|"
    r"read|web|data_index|fin_data)_[a-zA-Z0-9_]+\b|"
    r"\b[A-Z][A-Z0-9]*_\d+\b|"
    r"\b[\w.-]+\.(?:json|jsonl)\b|"
    # 编排层的计划与开关名（data_plan / kline.enabled / quotes.symbols 等）
    r"\bdata_plan\b|"
    r"\b(?:data|kline|quotes|symbols|financials|research|news|moneyflow|"
    r"markets|plan)\.[a-z_][a-z0-9_]*\b|"
    r"\b(?:ts|hk|us)_code\b|"
    # 内部端点：任何 /api 路径都不得进入读者面向正文
    r"/api\b[\w{}/.\-]*|"
    # 分析维度代号（A / B1 / C 等单独字母代指维度）
    r"维度代号|维度\s*[A-Z]\d?\b|[A-Z]\d?\s*维度",
    re.IGNORECASE,
)

# 维度标签常常以代号开头（如「A 数据基准与分析边界」「L、数据覆盖与限制」）。
# 代号是编排层的排序记号，读者面向正文只保留业务名称；但要避开「A 股」
# 「H 股」「美股」这类市场写法。
_DIMENSION_CODE_PREFIX_RE = re.compile(
    r"^\s*[A-Za-z]\d{0,2}(?:\s*[.、:：)）]\s*|\s+)(?![股美港债基银黄])"
)


def strip_dimension_code(value: object) -> str:
    """Drop a leading analysis-dimension code from a reader-facing label."""

    text = str(value if value is not None else "").strip()
    if not text:
        return ""
    cleaned = _DIMENSION_CODE_PREFIX_RE.sub("", text, count=1).strip()
    return cleaned or text

# Conservative leading-process detection: short unheaded paragraphs only.
_PROCESS_PREAMBLE_MAX_CHARS = 400
_PROCESS_PREAMBLE_MAX_PARAS = 2
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+\S")
_THEMATIC_BREAK_RE = re.compile(r"^(?:-{3,}|\*{3,}|_{3,})$")
_EN_PROCESS_PREAMBLE_RE = re.compile(
    r"^(?:I now have|I have (?:now|everything|all (?:the )?(?:data|materials?)|"
    r"gathered|collected|assembled|enough|sufficient)|"
    r"I've (?:now|gathered|collected|assembled)|"
    r"I now|Now let me|Now I|Let me|I will|I'll|I can now|"
    r"I am now|I'm now|Next,|Then,|Writing the|Here's the report|Here is the report|"
    r"Here is the final|Here's the final|"
    r"The data is sufficient|With the data|Data gathering complete|"
    r"Data collected|All data)\b",
    re.IGNORECASE,
)
_ZH_PROCESS_PREAMBLE_RE = re.compile(
    r"^(?:(?:材料|数据)(?:已|齐|够)"
    r"|(?:现在|接下来)(?:我)?(?:来|将)?(?:写|撰写|输出)(?:报告|产物)"
    r"|(?:好的|明白)[，,])"
)

# 草稿框架行：模型在正式成稿前自拟的笔记抬头的短行。这些行本身不带数据，
# 但同一个段落块里可能跟着数据条目，所以按「行」剥，而不是整段丢弃。
_PROCESS_FRAMING_LINE_RE = re.compile(
    r"^(?:key facts assembled|draft notes?|notes?|now writing(?: the report)?|"
    r"writing the report|here(?:'s| is) the report|let me compile|"
    r"data (?:collected|gathered|assembled|ready)|"
    r"facts (?:assembled|collected))\s*[:：]?\s*$",
    re.IGNORECASE,
)

# 标题前的草稿前缀上限：超过这个长度说明前缀本身就是正文，不做剥离。
_DRAFT_PREFIX_MAX_CHARS = 1500


def _looks_like_draft_prefix(value: str) -> bool:
    """前缀是否为成稿前的草稿/过程叙述（而非正文开头）。"""

    text = str(value or "").strip()
    if not text:
        return False
    for line in text.splitlines():
        if _PROCESS_FRAMING_LINE_RE.match(line.strip()):
            return True
    for paragraph in re.split(r"\n\s*\n", text):
        if is_leading_process_preamble(paragraph):
            return True
    return False


def strip_leading_draft_before_heading(value: object) -> str:
    """Drop a short draft/process prefix that sits before the first heading.

    模型常先写「I now have ... / Key facts assembled / Now writing the report」
    再写正式报告。前缀短、且整体呈过程叙述特征时，整块剥掉，让产物以标题
    开场；否则原样返回（正文式产物不受影响）。
    """

    text = str(value or "")
    match = re.search(r"(?m)^\s{0,3}#{1,2}\s+\S", text)
    if not match or match.start() == 0:
        return text
    prefix = text[: match.start()].strip()
    if not prefix or len(prefix) > _DRAFT_PREFIX_MAX_CHARS:
        return text
    if not _looks_like_draft_prefix(prefix):
        return text
    return text[match.start():].lstrip()


def business_text(value: object, fallback: str = "") -> str:
    """Keep business clauses; discard diagnostic clauses rather than rename errors."""
    text = str(value if value is not None else "").replace("待核验", "待确认")
    parts = re.split(r"(?<=[。；;\n])", text)
    clean = "".join(part for part in parts if not INTERNAL_MECHANISM_RE.search(part))
    return sanitize_report_body(clean).strip() or fallback


def _first_nonempty_line(value: str) -> str:
    for line in str(value or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _is_thematic_break_paragraph(value: str) -> bool:
    lines = [line.strip() for line in str(value or "").splitlines() if line.strip()]
    return bool(lines) and all(_THEMATIC_BREAK_RE.match(line) for line in lines)


def _split_at_heading(paragraph: str) -> tuple[str, str]:
    lines = str(paragraph or "").splitlines()
    for index, line in enumerate(lines):
        if _MD_HEADING_RE.match(line):
            return (
                "\n".join(lines[:index]).strip(),
                "\n".join(lines[index:]).strip(),
            )
    return str(paragraph or "").strip(), ""


def _lstrip_framing(value: str) -> str:
    text = str(value or "").strip()
    while text:
        lines = text.splitlines()
        first = lines[0].strip() if lines else ""
        if not first or _THEMATIC_BREAK_RE.match(first):
            text = "\n".join(lines[1:]).strip()
            continue
        break
    return text


def is_leading_process_preamble(paragraph: object) -> bool:
    """True only for a short, unheaded opening that narrates model work."""
    text = str(paragraph or "").strip()
    if not text or len(text) > _PROCESS_PREAMBLE_MAX_CHARS:
        return False
    if _MD_HEADING_RE.match(_first_nonempty_line(text)):
        return False
    if _split_at_heading(text)[1]:
        return False
    return bool(
        _EN_PROCESS_PREAMBLE_RE.search(text) or _ZH_PROCESS_PREAMBLE_RE.search(text)
    )


def public_artifact_has_body(value: object) -> bool:
    """First non-empty line must be a heading or non-process body paragraph."""
    text = _lstrip_framing(str(value or "").strip())
    if not text:
        return False
    first_line = _first_nonempty_line(text)
    if not first_line or _THEMATIC_BREAK_RE.match(first_line):
        return False
    if _MD_HEADING_RE.match(first_line):
        return True
    first_para = re.split(r"\n\s*\n", text, maxsplit=1)[0]
    return not is_leading_process_preamble(first_para)


def strip_leading_process_preamble(value: object) -> str:
    """Drop at most two leading process paragraphs; leave the rest byte-stable.

    Blank lines and thematic breaks are framing and do not count toward the
    two-paragraph cap. A heading inside a paragraph stops the scan and keeps
    that heading onward. Callers must treat an empty return as unqualified.
    """
    original = str(value or "").replace("\r\n", "\n").strip()
    if not original:
        return ""

    paragraphs = re.split(r"\n\s*\n", original)
    index = 0
    removed = 0
    while index < len(paragraphs) and removed < _PROCESS_PREAMBLE_MAX_PARAS:
        paragraph = paragraphs[index].strip()
        if not paragraph or _is_thematic_break_paragraph(paragraph):
            index += 1
            continue
        leading, headed = _split_at_heading(paragraph)
        if headed:
            if leading and is_leading_process_preamble(leading):
                remaining = "\n\n".join([headed, *paragraphs[index + 1 :]]).strip()
                return _lstrip_framing(remaining)
            break
        if not is_leading_process_preamble(paragraph):
            break
        index += 1
        removed += 1

    remaining = "\n\n".join(paragraphs[index:]).strip()
    return _lstrip_framing(remaining)


def prepare_public_artifact_text(value: object) -> str:
    """Publish pipeline: strip leading process narration, then require a body.

    Empty means the remainder is unqualified. Callers must fall back instead of
    emitting an empty artifact. Fail-open here is "return empty, do not raise".
    """
    cleaned = strip_leading_draft_before_heading(project_internal_contract_json(str(value or "")))
    cleaned = strip_leading_process_preamble(cleaned)
    if not public_artifact_has_body(cleaned):
        return ""
    return cleaned
