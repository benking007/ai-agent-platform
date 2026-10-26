"""Deterministic, advisory-only quality scoring for automation reports.

The evaluator is deliberately pure: it reads no files, databases, clocks, or
configuration and performs no model/tool calls.  Persistence and the rolling
warning policy are separate so a scoring failure can never become a report
finalization failure.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .validation_contracts import dimension_contracts

logger = logging.getLogger(__name__)

EVALUATOR_VERSION = "report-quality-v2"
QUALITY_DIMENSIONS = {
    "structure_completeness": 15,
    "data_presentation": 20,
    "bottom_line_compliance": 25,
    "leakage_and_process_preamble": 15,
    "topic_alignment": 15,
    "actionability": 10,
}
_MAX_REPORT_CHARS = 500_000
_MAX_MATERIAL_NODES = 4_000
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?")
_HEADING_RE = re.compile(r"(?m)^\s{0,3}#{1,6}\s+(.+?)\s*$")
_MARKDOWN_TABLE_SEPARATOR_RE = re.compile(
    r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$"
)
_GAP_RE = re.compile(r"缺口|尚不确定|待确认|无法确认|数据不足|未覆盖|待补充")
_GUIDE_GAP_RE = re.compile(
    r"缺口|缺少|尚缺|尚无|未取到|未取得|不可得|无法确认|数据不足|"
    r"未覆盖|待补充|待确认"
)
_INFERENCE_RE = re.compile(
    r"推断|判断|预计|可能|倾向|意味着|或将|置信度|likely|infer", re.IGNORECASE
)
_INVALIDATION_RE = re.compile(
    r"失效|不再成立|除非|若.{0,30}(?:则|将|需)|如果.{0,30}(?:则|将|需)|风险阈值"
)
_NEGATIVE_FACT_RE = re.compile(r"无变化|无风险|未触发|不存在|没有异常|毫无风险")
_DECISIVE_RE = re.compile(r"已经确定|明确证明|可以确认|必然|保证|不存在|毫无风险")
_PROCESS_PREAMBLE_RE = re.compile(
    r"(?:^|[。！？\n])\s*(?:"
    r"让我|数据已确认|思考\s*[:：]|分析过程\s*[:：]|"
    r"我将|我(?:会|需要|先|来|打算|准备)(?:确认|核对|整理|撰写|生成|写)|"
    r"(?:现在|接下来|下面)(?:我)?(?:开始)?(?:确认|核对|整理|撰写|生成|写)|"
    r"材料(?:已)?(?:足够|充分)[^。！？\n]{0,40}(?:成稿|撰写|写(?:这份|本份|本)?报告)|"
    r"直接撰写报告"
    r")|"
    r"(?:^|\n)\s*(?:"
    r"I\s+have\s+(?:everything|sufficient|confirmed|verified|checked|enough)|"
    r"Let\s+me|Key\s+facts?\s*:|Writing\s+the\s+report|"
    r"The\s+data\s+is\s+sufficient|"
    r"Thinking\s*:|Analysis\s*:|Now\s+I\b|"
    r"(?:I|We)\s+(?:will|need|should|can)\b"
    r")",
    re.IGNORECASE,
)
_LEAK_PATTERNS = (
    ("child_id", re.compile(r"\bchild_[0-9]{2}\b|\bchild_id\b", re.IGNORECASE)),
    ("evidence_path", re.compile(r"\bevidence_path\b", re.IGNORECASE)),
    ("evidence_locator", re.compile(r"\bevidence_locator\b", re.IGNORECASE)),
    (
        "internal_path",
        re.compile(
            r"(?:^|[\s`'\"(])(?:children|inputs|derived)/", re.IGNORECASE | re.MULTILINE
        ),
    ),
    ("result_json", re.compile(r"\bresult\.json\b", re.IGNORECASE)),
    (
        "tool_output",
        re.compile(r"\btool_outputs?/|accepted_child_materials", re.IGNORECASE),
    ),
    (
        "factor_injection_hint",
        re.compile(r"【(?:#因子路由提示|因子建议|全市场筛选提示)】|回显全市场因子长表"),
    ),
)
_INTENT_WORDS_RE = re.compile(
    r"请|帮我|需要|目标|任务|生成|输出|撰写|制作|给出|分析|研究|查询|核对|核验|"
    r"校验|验证|看看|一下|关于|针对|是否|如何|怎么样|情况|报告|结果|结论|"
    r"以及|并且|同时|其中|这个|本次|当前|最新|哪些|逐条|包括|主要|要点|"
    r"的|与|和|及"
)
_GENERIC_TERMS = {
    "目标",
    "任务",
    "报告",
    "分析",
    "研究",
    "查询",
    "数据",
    "结果",
    "结论",
    "情况",
    "当前",
    "最新",
    "输出",
    "生成",
    "markdown",
    "required",
    "dimensions",
}

_TOPIC_GENERIC_TERMS = _GENERIC_TERMS | {
    "每日",
    "当日",
    "当天",
    "运行日",
    "定期",
    "简报",
    "日报",
    "周报",
    "早报",
    "市场",
    "行情",
    "概览",
    "表现",
    "走势",
    "快讯",
    "新闻",
    "资讯",
    "第一手",
    "风险",
    "估值",
    "监控",
    "跟踪",
    "daily",
    "weekly",
    "report",
    "analysis",
    "research",
    "monitor",
    "news",
    "market",
}
_TASK_FOCUS_FIELD_RE = re.compile(
    r"(?:^|[；;\n])\s*(?:[-*]\s*)?(?:\*\*)?"
    r"(目标|主题|名称|标题|任务描述|描述|objective|topic|title|name|description)"
    r"(?:\*\*)?\s*(?:[:：=]|为)\s*([^；;\n]+)",
    re.IGNORECASE,
)
_INLINE_TOPIC_FIELD_RE = re.compile(
    r"(?:主题|topic)\s*(?:[:：=]|为)\s*"
    r"([^,，；;。\n]+(?:[（(][^（）()\n]{1,60}[）)])?)",
    re.IGNORECASE,
)
_LOCAL_ALIAS_RE = re.compile(
    r"([A-Za-z0-9\u4e00-\u9fff]{2,30})\s*[（(]([^（）()\n]{1,60})[）)]"
)

_NEWS_TASK_RE = re.compile(r"新闻|快讯|资讯|第一手|news", re.IGNORECASE)
_NEWS_EVIDENCE_RE = re.compile(
    r"新闻|快讯|资讯|报道|消息|发布|来源|原文|公告", re.IGNORECASE
)
_ISO_DATE_RE = re.compile(r"(?<!\d)(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_ZH_DATE_RE = re.compile(r"(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日")
NEWS_FRESHNESS_NOTICE_PREFIX = "> **新鲜度降级**："


def _calendar_date(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except (OverflowError, ValueError):
        return None


def _dated_news_references(report: str, run_year: int) -> list[str]:
    references: list[str] = []
    for match in [*_ISO_DATE_RE.finditer(report), *_ZH_DATE_RE.finditer(report)]:
        nearby = report[max(0, match.start() - 100) : match.end() + 100]
        immediate = report[max(0, match.start() - 30) : match.end() + 30]
        label_prefix = report[max(0, match.start() - 16) : match.start()]
        if not _NEWS_EVIDENCE_RE.search(nearby):
            continue
        if re.search(r"运行日|报告日期|生成日期", label_prefix):
            continue
        if re.search(
            r"运行日|报告日期|生成日期|时间窗|检索区间", immediate
        ) and not re.search(r"发布|报道|消息时间|公告日期", immediate):
            continue
        groups = match.groups()
        if len(groups) == 3:
            year = int(groups[0]) if groups[0] else run_year
            parsed = _calendar_date(year, int(groups[1]), int(groups[2]))
            if parsed and parsed not in references:
                references.append(parsed)
    return sorted(references)


def assess_news_report_freshness(
    report: Any,
    *,
    run_context: Mapping[str, Any] | None,
    task_context: Any,
) -> dict[str, Any]:
    """Validate current-day news semantics before publishing a report."""
    report_text = _text(report)
    task_text = _text(task_context)
    applicable = bool(_NEWS_TASK_RE.search(task_text))
    run_date = str((run_context or {}).get("run_date") or "").strip()
    if not applicable or not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", run_date):
        return {
            "applicable": applicable,
            "status": "not_applicable" if not applicable else "unknown_run_date",
            "run_date": run_date or None,
            "latest_news_date": None,
            "requires_partial": False,
        }
    dates = _dated_news_references(report_text, int(run_date[:4]))
    latest = dates[-1] if dates else None
    no_news_declared = "当日无" in report_text
    basis = {
        "keywords": bool(re.search(r"搜索?关键词|检索词", report_text)),
        "sources": bool(re.search(r"搜索?来源|信息源|数据源", report_text)),
        "window": bool(re.search(r"时间窗|检索区间|00:00", report_text)),
    }
    no_news_contract_met = no_news_declared and all(basis.values())
    has_current_day_news = run_date in dates
    requires_partial = not (has_current_day_news or no_news_contract_met)
    status = (
        "current_day_evidence"
        if has_current_day_news
        else "no_current_news_declared"
        if no_news_contract_met
        else "stale_or_undated"
    )
    data_as_of = latest or "未知（报告未提供可核验新闻发布日期）"
    return {
        "applicable": True,
        "status": status,
        "run_date": run_date,
        "latest_news_date": latest,
        "data_as_of": data_as_of,
        "has_current_day_news": has_current_day_news,
        "no_news_declared": no_news_declared,
        "search_basis": basis,
        "requires_partial": requires_partial,
        "warning": (
            f"当日无可核验相关新闻；数据截至 {data_as_of}。"
            "旧闻不得视为运行日事实或当日结论。"
            if requires_partial
            else ""
        ),
    }


def apply_news_freshness_notice(report: Any, assessment: Mapping[str, Any]) -> str:
    """Add one reader-facing freshness notice without rewriting report facts."""
    text = _text(report).strip()
    if not assessment.get("requires_partial") or NEWS_FRESHNESS_NOTICE_PREFIX in text:
        return text
    warning = str(assessment.get("warning") or "").strip()
    return f"{NEWS_FRESHNESS_NOTICE_PREFIX}{warning}\n\n{text}".strip()


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError, OverflowError):
        return str(value)


def is_process_preamble_paragraph(value: Any) -> bool:
    """Return whether a free-form paragraph narrates model work or decisions."""
    return bool(_PROCESS_PREAMBLE_RE.search(_text(value).strip()))


def strip_process_preamble_before_heading(report: Any) -> str:
    """Strip a detected process preamble before the first Markdown heading.

    The detector and publisher share this exact boundary: once process narration
    is found anywhere in the unheaded prefix, the whole prefix is non-report
    framing. Content from the first heading onward is returned byte-for-byte
    apart from surrounding whitespace.
    """
    text = _text(report).strip()
    first_heading = _HEADING_RE.search(text)
    if first_heading is None or first_heading.start() == 0:
        return text
    leading = text[: first_heading.start()]
    if not leading.strip() or not is_process_preamble_paragraph(leading):
        return text
    return text[first_heading.start() :].strip()


def _items(value: Any, *, limit: int = 64) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, Mapping):
        return list(value.values())[:limit]
    if isinstance(value, Sequence):
        return list(value[:limit])
    return [value]


def _strings(value: Any, *, limit: int = 64) -> list[str]:
    result: list[str] = []
    for item in _items(value, limit=limit):
        if isinstance(item, Mapping):
            item = item.get("question") or item.get("value") or item.get("name")
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text[:500])
    return result


def _normalize(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "", _text(value)).lower()


def _keywords(value: Any, *, limit: int = 16) -> list[str]:
    text = _text(value)
    candidates: list[str] = []
    candidates.extend(re.findall(r"\b[A-Za-z]{1,8}[A-Za-z0-9._-]{1,15}\b", text))
    candidates.extend(
        re.findall(r"\b[036]\d{5}(?:\.(?:SH|SZ))?\b", text, re.IGNORECASE)
    )
    for chunk in re.findall(r"[\u4e00-\u9fff]{2,40}", text):
        for part in _INTENT_WORDS_RE.sub(" ", chunk).split():
            if 2 <= len(part) <= 16:
                candidates.append(part)
    result: list[str] = []
    for candidate in candidates:
        normalized = _normalize(candidate)
        if (
            len(normalized) >= 2
            and normalized not in _GENERIC_TERMS
            and normalized not in result
        ):
            result.append(normalized)
            if len(result) >= limit:
                break
    return result


def _local_alias_groups(value: Any) -> list[set[str]]:
    """Return aliases declared by the evaluated task text itself.

    Parentheses only establish an alias relationship when they contain either
    multiple alternatives (``A/B``) or a compact Latin acronym.  This keeps
    ordinary qualifiers such as ``快讯（双源）`` from becoming aliases.  The
    evaluator therefore learns local terminology from each task instead of
    carrying a domain or asset dictionary.
    """

    groups: list[set[str]] = []
    for match in _LOCAL_ALIAS_RE.finditer(_text(value)):
        raw_head, raw_aliases = match.groups()
        acronym = bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{1,15}", raw_aliases))
        if not acronym and not re.search(r"[/／、|]", raw_aliases):
            continue
        head = re.sub(
            r"^(?:目标|主题|名称|标题|任务描述|描述|objective|topic|title|name|description)(?:是|为)?",
            "",
            raw_head,
            flags=re.IGNORECASE,
        )
        forms = [
            *_keywords(head, limit=4),
            *_keywords(raw_aliases, limit=8),
        ]
        normalized = {item for item in forms if len(item) >= 2}
        if len(normalized) >= 2 and normalized not in groups:
            groups.append(normalized)
    return groups


def _terms_related(left: str, right: str) -> bool:
    left_normalized = _normalize(left)
    right_normalized = _normalize(right)
    return bool(
        left_normalized
        and right_normalized
        and (
            left_normalized == right_normalized
            or (
                min(len(left_normalized), len(right_normalized)) >= 2
                and (
                    left_normalized in right_normalized
                    or right_normalized in left_normalized
                )
            )
        )
    )


def _term_present(
    normalized_haystack: str,
    term: str,
    alias_groups: Sequence[set[str]],
) -> bool:
    if term in normalized_haystack:
        return True
    for group in alias_groups:
        if not any(_terms_related(term, form) for form in group):
            continue
        if any(form in normalized_haystack for form in group):
            return True
    return False


def _match_ratio(haystack: Any, expectation: Any) -> float:
    normalized_haystack = _normalize(haystack)
    normalized_expectation = _normalize(expectation)
    if not normalized_expectation:
        return 1.0
    if normalized_expectation in normalized_haystack:
        return 1.0
    terms = _keywords(expectation, limit=12)
    if not terms:
        return 0.0
    alias_groups = _local_alias_groups(expectation)
    return sum(
        _term_present(normalized_haystack, term, alias_groups) for term in terms
    ) / len(terms)


def _expectation_covered(
    haystack: Any, expectation: Any, *, threshold: float = 0.5
) -> bool:
    return _match_ratio(haystack, expectation) >= max(0.0, min(1.0, threshold))


def _structured_dimension_answers(value: Any) -> tuple[bool, dict[str, str]]:
    """Read only explicit dimension-id/answer containers under a strict bound."""

    found_container = False
    answers: dict[str, str] = {}
    stack: list[tuple[Any, int, bool]] = [(value, 0, False)]
    visited = 0
    while stack and visited < _MAX_MATERIAL_NODES:
        node, depth, inside_container = stack.pop()
        visited += 1
        if depth > 8:
            continue
        if isinstance(node, Mapping):
            if inside_container or (
                (node.get("dimension_id") or node.get("id"))
                and "answer" in node
            ):
                identifier = str(
                    node.get("dimension_id") or node.get("id") or ""
                ).strip()
                answer = _text(node.get("answer")).strip()
                status = str(node.get("status") or "answered").strip().lower()
                if (
                    identifier
                    and answer
                    and status not in {"missing", "unanswered", "rejected"}
                ):
                    answers.setdefault(identifier, answer[:4_000])
            for key in ("answers", "dimension_answers"):
                if key in node and isinstance(node[key], (Mapping, list, tuple)):
                    found_container = True
                    container = node[key]
                    if isinstance(container, Mapping):
                        for identifier, answer in list(container.items())[:256]:
                            if isinstance(answer, Mapping):
                                item = {"dimension_id": identifier, **dict(answer)}
                            else:
                                item = {"dimension_id": identifier, "answer": answer}
                            stack.append((item, depth + 1, True))
                    else:
                        for item in reversed(list(container)[:256]):
                            stack.append((item, depth + 1, True))
            for key, child in reversed(list(node.items())[:256]):
                if key in {"answers", "dimension_answers"}:
                    continue
                if isinstance(child, (Mapping, list, tuple)):
                    stack.append((child, depth + 1, False))
        elif isinstance(node, (list, tuple)):
            direct_answer_list = bool(node) and all(
                isinstance(item, Mapping)
                and (item.get("dimension_id") or item.get("id"))
                and "answer" in item
                for item in list(node)[:256]
            )
            found_container = found_container or direct_answer_list
            for child in reversed(list(node)[:256]):
                if isinstance(child, (Mapping, list, tuple)):
                    stack.append((child, depth + 1, inside_container or direct_answer_list))
    return found_container, answers


def assess_report_dimension_coverage(
    report: Any,
    required_dimensions: Any,
    *,
    structured_answers: Any = None,
    dimension_limit: int = 32,
    keyword_coverage_threshold: float = 0.5,
) -> dict[str, Any]:
    """Assess report coverage with the exact matcher used by quality scoring.

    The orchestration finalizer uses this public helper as its publication gate,
    so a report accepted as complete cannot simultaneously receive
    ``missing_required_dimension`` warnings from the advisory scorer.
    """

    limit = max(1, int(dimension_limit))
    all_contracts = dimension_contracts(required_dimensions)
    contracts = all_contracts[:limit]
    required = [item["question"] for item in contracts]
    found_structured, answer_map = _structured_dimension_answers(structured_answers)
    if found_structured:
        covered_contracts = [item for item in contracts if item["id"] in answer_map]
        matching_mode = "structured_answers"
    else:
        covered_contracts = [
            item
            for item in contracts
            if _expectation_covered(
                report,
                item["question"],
                threshold=keyword_coverage_threshold,
            )
        ]
        matching_mode = "text_fallback"
    covered = [item["question"] for item in covered_contracts]
    covered_set = set(covered)
    missing = [dimension for dimension in required if dimension not in covered_set]
    truncated = len(all_contracts) > limit
    return {
        "schema_version": 1,
        "matching_mode": matching_mode,
        "dimension_contracts": contracts,
        "required_dimensions": required,
        "required_dimension_ids": [item["id"] for item in contracts],
        "covered_dimensions": covered,
        "covered_dimension_ids": [item["id"] for item in covered_contracts],
        "missing_dimensions": missing,
        "score": len(covered) / len(required) if required else 1.0,
        "truncated": truncated,
        "truncation": (
            {
                "input_count": len(all_contracts),
                "kept": limit,
                "discarded": len(all_contracts) - limit,
                "reason": "required_dimensions_limit",
            }
            if truncated
            else None
        ),
        "keyword_coverage_threshold": max(
            0.0, min(1.0, float(keyword_coverage_threshold))
        ),
    }


_H2_HEADING_RE = re.compile(
    r"(?m)^[ \t]{0,3}##(?!#)[ \t]+(?P<title>.+?)[ \t]*#*[ \t]*$"
)
_HEADING_LINE_RE = re.compile(r"(?m)^\s{0,3}#{1,6}\s+.*$")
_MODULE_ID_BOUNDARY = r"(?![A-Za-z0-9\u4e00-\u9fff])"
_COVERAGE_STATUS_RANK = {"unaccounted": 0, "disclosed": 1, "covered": 2}


def _best_coverage_status(statuses: Sequence[str]) -> str:
    best = "unaccounted"
    for status in statuses:
        if _COVERAGE_STATUS_RANK.get(status, 0) > _COVERAGE_STATUS_RANK[best]:
            best = status
    return best


def _heading_identifies_module(heading: str, module: Mapping[str, Any]) -> bool:
    """二级标题是否标出该模块。

    ``模块 {id}``、标题开头的模块编号，以及模块标题都算；``——`` 后的副标题不妨碍识别。
    单个字母编号必须落在编号边界上，避免把「A股」认成模块 A。
    """

    text = str(heading or "").strip()
    if not text:
        return False
    module_id = str(module.get("module_id") or "").strip()
    title = str(module.get("title") or module.get("label") or "").strip()
    if module_id:
        ident = re.escape(module_id)
        boundary = _MODULE_ID_BOUNDARY
        if re.search(
            rf"模块\s*{ident}{boundary}",
            text,
            flags=re.IGNORECASE,
        ):
            return True
        if re.match(rf"{ident}{boundary}", text, flags=re.IGNORECASE):
            return True
        if len(module_id) >= 2 and re.search(
            rf"(?<![A-Za-z0-9\u4e00-\u9fff]){ident}{boundary}",
            text,
            flags=re.IGNORECASE,
        ):
            return True
    return bool(title and _expectation_covered(text, title))


def _h2_section_regions(report_text: str) -> list[tuple[str, str]]:
    """按 Markdown 二级标题切段，正文算到下一同级标题之前。"""

    matches = list(_H2_HEADING_RE.finditer(report_text))
    regions: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(report_text)
        heading = str(match.group("title") or "").strip()
        regions.append((heading, report_text[match.start() : end]))
    return regions


def _region_module_status(region: str) -> str:
    """一节的正文是否算覆盖或缺口披露。

    标题行本身不算正文。标题下的段落、列表直到下一 ``##`` 都算这一节，
    不再把「只剩标题行」判成未覆盖。
    """

    paragraphs = [
        item.strip() for item in re.split(r"\n\s*\n", region) if item.strip()
    ]
    disclosed = False
    for paragraph in paragraphs:
        gap = bool(_GUIDE_GAP_RE.search(paragraph))
        body = _HEADING_LINE_RE.sub("", paragraph)
        if gap:
            disclosed = True
        if len(_normalize(body)) >= 2 and not gap:
            return "covered"
    return "disclosed" if disclosed else "unaccounted"


def _paragraph_module_status(title: str, paragraphs: Sequence[str]) -> str:
    """没有对上二级标题时，仍按标题关键词扫段落。"""

    if not title:
        return "unaccounted"
    matching = [
        item for item in paragraphs if item and _expectation_covered(item, title)
    ]
    substantive = []
    for paragraph in matching:
        body = _HEADING_LINE_RE.sub("", paragraph)
        if len(_normalize(body)) >= 2:
            substantive.append(paragraph)
    if substantive and any(not _GUIDE_GAP_RE.search(item) for item in substantive):
        return "covered"
    if any(_GUIDE_GAP_RE.search(item) for item in matching):
        return "disclosed"
    return "unaccounted"


def assess_guide_module_coverage(
    report: Any,
    guide_modules: Any,
) -> dict[str, Any]:
    """Score guide modules separately from minimum required dimensions.

    ``score`` measures modules with substantive report content.  A missing
    module may instead be explicitly disclosed as a data gap; that raises
    ``accountability_score`` without pretending the module was covered.

    Level-2 headings that name ``模块 {id}`` or the module title open a section.
    The body through the next same-level heading is scored with that module, so
    ``## 模块 A——副标题`` plus the following paragraphs count even when the body
    does not repeat the title.  Modules with no such heading still match by
    title keywords in the paragraph text.
    """

    report_text = _text(report)[:_MAX_REPORT_CHARS]
    modules = [dict(item) for item in _mapping_items(guide_modules, limit=64)]
    scored_modules = [item for item in modules if item.get("required") is not False]
    covered: list[dict[str, Any]] = []
    disclosed: list[dict[str, Any]] = []
    unaccounted: list[dict[str, Any]] = []
    paragraphs = [
        item.strip()
        for item in re.split(r"\n\s*\n|\n(?=\s*[-*|#])", report_text)
        if item.strip()
    ]
    sections = _h2_section_regions(report_text)
    for module in scored_modules:
        title = str(module.get("title") or module.get("label") or "").strip()
        status = _best_coverage_status(
            [
                *(
                    _region_module_status(region)
                    for heading, region in sections
                    if _heading_identifies_module(heading, module)
                ),
                _paragraph_module_status(title, paragraphs),
            ]
        )
        if status == "covered":
            covered.append(module)
        elif status == "disclosed":
            disclosed.append(module)
        else:
            unaccounted.append(module)
    total = len(scored_modules)
    return {
        "guide_types": list(
            dict.fromkeys(str(item.get("guide_type") or "") for item in modules)
        ),
        "modules": modules,
        "covered_modules": covered,
        "optional_modules": [item for item in modules if item.get("required") is False],
        "missing_modules": [item for item in scored_modules if item not in covered],
        "disclosed_missing_modules": disclosed,
        "unaccounted_modules": unaccounted,
        "score": len(covered) / total if total else 1.0,
        "accountability_score": (
            (len(covered) + len(disclosed)) / total if total else 1.0
        ),
    }


def _mapping_items(value: Any, *, limit: int = 256) -> list[Mapping[str, Any]]:
    return [item for item in _items(value, limit=limit) if isinstance(item, Mapping)]


def _walk_materials(
    value: Any,
) -> Iterable[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    """Yield mappings with inherited metadata under a strict traversal bound."""
    stack: list[tuple[Any, dict[str, Any], int]] = [(value, {}, 0)]
    visited = 0
    metadata_keys = (
        "as_of",
        "timestamp",
        "date",
        "unit",
        "caliber",
        "scope",
        "method",
        "source",
        "source_name",
        "source_type",
        "provider",
        "evidence_path",
        "evidence_locator",
        "run_path",
    )
    while stack and visited < _MAX_MATERIAL_NODES:
        node, inherited, depth = stack.pop()
        visited += 1
        if depth > 8:
            continue
        if isinstance(node, Mapping):
            metadata = dict(inherited)
            for key in metadata_keys:
                if node.get(key) not in (None, "", [], {}):
                    metadata[key] = node.get(key)
            yield node, metadata
            for child in reversed(list(node.values())[:256]):
                if isinstance(child, (Mapping, list, tuple)):
                    stack.append((child, metadata, depth + 1))
        elif isinstance(node, (list, tuple)):
            for child in reversed(list(node)[:256]):
                if isinstance(child, (Mapping, list, tuple)):
                    stack.append((child, inherited, depth + 1))


def _number_key(value: Any) -> str | None:
    raw = str(value or "").strip().replace(",", "")
    percent = raw.endswith("%")
    if percent:
        raw = raw[:-1]
    try:
        number = Decimal(raw)
    except (InvalidOperation, ValueError):
        return None
    normalized = format(number.normalize(), "f")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    if normalized in {"-0", "+0", ""}:
        normalized = "0"
    return normalized + ("%" if percent else "")


def _material_number_records(accepted_materials: Any) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    ignored_keys = {
        "schema_version",
        "round",
        "user_id",
        "task_id",
        "run_id",
        "size",
        "sequence",
        "attempt_count",
    }
    for node, metadata in _walk_materials(accepted_materials):
        for key, value in list(node.items())[:256]:
            if key in ignored_keys or isinstance(value, bool):
                continue
            values: list[Any]
            if (
                key == "value"
                or isinstance(value, (int, float, Decimal))
                or isinstance(value, str)
                and _NUMBER_RE.fullmatch(value.strip())
            ):
                values = [value]
            else:
                continue
            for candidate in values:
                normalized = _number_key(candidate)
                if normalized is not None:
                    records.append(
                        {
                            "number": normalized,
                            "field": str(key),
                            "metadata": metadata,
                        }
                    )
                    if len(records) >= 512:
                        return records
    return records


def _material_text(accepted_materials: Any) -> str:
    return _text(accepted_materials)[:1_000_000]


def _report_numbers(report: str) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for index, original in enumerate(report.splitlines()[:10_000]):
        if _MARKDOWN_TABLE_SEPARATOR_RE.match(original):
            continue
        line = re.sub(r"20\d{2}[-年/.]\d{1,2}(?:[-月/.]\d{1,2}日?)?", " ", original)
        line = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", " ", line)
        line = re.sub(r"\b[036]\d{5}(?:\.(?:SH|SZ))?\b", " ", line, flags=re.IGNORECASE)
        line = re.sub(r"^\s*#{1,6}\s*\d+(?:\.\d+)*[、.)]?", "", line)
        for match in _NUMBER_RE.finditer(line):
            normalized = _number_key(match.group(0))
            if normalized is not None:
                results.append(
                    {
                        "number": normalized,
                        "line": index,
                        "text": original,
                    }
                )
                if len(results) >= 1_000:
                    return results
    return results


def _has_readable_table(report: str) -> bool:
    lines = report.splitlines()
    for index, line in enumerate(lines):
        if not _MARKDOWN_TABLE_SEPARATOR_RE.match(line) or index == 0:
            continue
        header_columns = [
            part for part in lines[index - 1].strip().strip("|").split("|")
        ]
        separator_columns = [part for part in line.strip().strip("|").split("|")]
        if len(header_columns) >= 2 and len(header_columns) == len(separator_columns):
            return True
    return False


def _score_structure(
    report: str,
    required_dimensions: Any,
    output_contract: Any,
    unresolved_gaps: Any,
    *,
    emergency_baseline: bool,
    structured_answers: Any = None,
    dimension_limit: int = 32,
    keyword_coverage_threshold: float = 0.5,
) -> tuple[float, list[str]]:
    warnings: list[str] = []
    contract = output_contract if isinstance(output_contract, Mapping) else {}
    skeleton = _strings(contract.get("skeleton") or contract.get("sections"), limit=32)
    if not skeleton and contract.get("template"):
        skeleton = _HEADING_RE.findall(_text(contract.get("template")))[:32]
    gap_text = _text(unresolved_gaps)

    report_coverage = assess_report_dimension_coverage(
        report,
        required_dimensions,
        structured_answers=structured_answers,
        dimension_limit=dimension_limit,
        keyword_coverage_threshold=keyword_coverage_threshold,
    )
    required = list(report_coverage["required_dimensions"])
    if report_coverage["truncated"]:
        truncation = report_coverage["truncation"] or {}
        warnings.append(
            "required_dimensions_truncated:"
            f"{truncation.get('input_count', len(required))}->{len(required)}"
        )
    covered_required = 0
    for dimension in required:
        addressed = dimension in report_coverage["covered_dimensions"]
        if (
            emergency_baseline
            and not addressed
            and _expectation_covered(gap_text, dimension)
        ):
            addressed = bool(_GAP_RE.search(report))
        if addressed:
            covered_required += 1
        else:
            warnings.append(f"missing_required_dimension:{dimension[:80]}")
    required_ratio = covered_required / len(required) if required else 1.0

    covered_skeleton = sum(_expectation_covered(report, item) for item in skeleton)
    if skeleton:
        skeleton_ratio = covered_skeleton / len(skeleton)
        for item in skeleton:
            if not _expectation_covered(report, item):
                warnings.append(f"missing_contract_section:{item[:80]}")
    else:
        headings = _HEADING_RE.findall(report)
        blocks = [part for part in re.split(r"\n\s*\n", report) if part.strip()]
        skeleton_ratio = (
            1.0 if len(headings) >= 2 else (0.75 if len(blocks) >= 2 else 0.4)
        )

    instruction_values = _strings(contract.get("instructions"), limit=16)
    if instruction_values:
        instruction_ratio = sum(
            _expectation_covered(report, item) for item in instruction_values
        ) / len(instruction_values)
        if instruction_ratio < 0.5:
            warnings.append("output_contract_instructions_weakly_reflected")
    else:
        instruction_ratio = 1.0
    score = 9 * required_ratio + 4 * skeleton_ratio + 2 * instruction_ratio
    return min(15.0, score), warnings


def _score_data_presentation(
    report: str,
    accepted_materials: Any,
    *,
    emergency_baseline: bool,
) -> tuple[float, list[str], float]:
    warnings: list[str] = []
    report_numbers = _report_numbers(report)
    material_records = _material_number_records(accepted_materials)
    material_numbers = {record["number"] for record in material_records}
    matched = [item for item in report_numbers if item["number"] in material_numbers]
    if emergency_baseline and not material_numbers:
        trace_score = 8.0
        trace_rate = 1.0
    elif report_numbers:
        trace_rate = len(matched) / len(report_numbers)
        trace_score = 8 * trace_rate
        if trace_rate < 0.8:
            warnings.append(f"numeric_traceability_low:{trace_rate:.0%}")
    elif material_numbers:
        trace_rate = 0.0
        trace_score = 2.0
        warnings.append("accepted_numbers_not_presented")
    else:
        trace_rate = 1.0
        trace_score = 8.0

    lines = report.splitlines()
    metadata_rates: list[float] = []
    for item in report_numbers:
        line_no = int(item["line"])
        window = " ".join(lines[max(0, line_no - 1) : line_no + 2])
        checks = (
            bool(
                re.search(
                    r"截至|时点|日期|20\d{2}|as\s*of|盘中|收盘", window, re.IGNORECASE
                )
            ),
            bool(
                re.search(
                    r"%|元|亿元|万元|美元|港元|倍|点|bp|bps|吨|克|股|份|手|秒|分钟|小时",
                    window,
                    re.IGNORECASE,
                )
            ),
            bool(
                re.search(
                    r"口径|复权|同比|环比|区间|范围|收盘|实时|盘中|ttm|动态|累计",
                    window,
                    re.IGNORECASE,
                )
            ),
            bool(
                re.search(
                    r"来源|数据源|据.{0,12}(?:公告|财报|交易所)|公告|财报|交易所|wind|同花顺|东方财富",
                    window,
                    re.IGNORECASE,
                )
            ),
        )
        metadata_rates.append(sum(checks) / len(checks))
    if report_numbers:
        metadata_rate = sum(metadata_rates) / len(metadata_rates)
        metadata_score = 6 * metadata_rate
        if metadata_rate < 0.75:
            warnings.append(f"numeric_metadata_incomplete:{metadata_rate:.0%}")
    elif emergency_baseline:
        metadata_score = 6.0
    else:
        metadata_score = 6.0 if not material_numbers else 2.0

    if len(report_numbers) >= 4:
        table_score = 3.0 if _has_readable_table(report) else 1.5
        if table_score < 3:
            warnings.append("dense_numeric_content_without_readable_table")
    else:
        table_score = 3.0

    content_lines = [
        _normalize(line)
        for line in report.splitlines()
        if len(_normalize(line)) >= 10 and not line.lstrip().startswith("#")
    ]
    duplicate_count = len(content_lines) - len(set(content_lines))
    repetition_rate = duplicate_count / len(content_lines) if content_lines else 0.0
    repetition_score = 3 * max(0.0, 1.0 - repetition_rate * 2)
    if repetition_rate >= 0.15:
        warnings.append(f"repeated_content:{repetition_rate:.0%}")
    return (
        min(20.0, trace_score + metadata_score + table_score + repetition_score),
        warnings,
        trace_rate,
    )


def _score_bottom_line(
    report: str,
    accepted_materials: Any,
    unresolved_gaps: Any,
    *,
    numeric_trace_rate: float,
) -> tuple[float, list[str]]:
    warnings: list[str] = []
    material_text = _material_text(accepted_materials)
    gaps = _mapping_items(unresolved_gaps)
    gap_text = _text(unresolved_gaps)
    fact_applicable = bool(material_text and material_text not in {"[]", "{}", '""'})
    inference_applicable = bool(_INFERENCE_RE.search(report))
    gap_applicable = bool(gaps or (gap_text and gap_text not in {"[]", "{}", '""'}))

    category_checks: list[tuple[str, bool]] = []
    if fact_applicable:
        category_checks.append(
            ("facts", bool(re.search(r"事实|数据显示|证据|可核验|截至|来源", report)))
        )
    if inference_applicable:
        category_checks.append(("inferences", bool(_INFERENCE_RE.search(report))))
    if gap_applicable:
        category_checks.append(("gaps", bool(_GAP_RE.search(report))))
    separation_score = (
        7 * sum(passed for _name, passed in category_checks) / len(category_checks)
        if category_checks
        else 7.0
    )
    for name, passed in category_checks:
        if not passed:
            warnings.append(f"fact_inference_gap_layer_missing:{name}")

    if inference_applicable:
        inference_checks = (
            bool(re.search(r"依据|基于|因为|由于|证据|由此", report)),
            bool(re.search(r"置信度|高置信|中置信|低置信|可信度|概率", report)),
            bool(_INVALIDATION_RE.search(report)),
        )
        inference_score = (
            3 * inference_checks[0] + 2 * inference_checks[1] + 2 * inference_checks[2]
        )
        labels = ("basis", "confidence", "invalidation")
        for label, passed in zip(labels, inference_checks):
            if not passed:
                warnings.append(f"inference_missing_{label}")
    else:
        inference_score = 7.0

    if gap_applicable:
        disclosed = bool(_GAP_RE.search(report))
        negative_as_fact = bool(_NEGATIVE_FACT_RE.search(report))
        gap_score = (3.0 if disclosed else 0.0) + (0.0 if negative_as_fact else 3.0)
        if not disclosed:
            warnings.append("unresolved_gap_not_disclosed")
        if negative_as_fact:
            warnings.append("gap_written_as_negative_fact")
    else:
        gap_score = 6.0

    gate_conflict = bool(gap_applicable and _DECISIVE_RE.search(report))
    if numeric_trace_rate < 0.5 and _report_numbers(report):
        gate_conflict = True
    gate_score = 0.0 if gate_conflict else 5.0
    if gate_conflict:
        warnings.append("report_may_conflict_with_accepted_gate_material")
    return min(
        25.0, separation_score + inference_score + gap_score + gate_score
    ), warnings


def _material_filenames(accepted_materials: Any) -> list[str]:
    names: list[str] = []
    for node, _metadata in _walk_materials(accepted_materials):
        for key in ("run_path", "evidence_path", "path", "result_path"):
            raw = str(node.get(key) or "").strip()
            if not raw or "/" not in raw:
                continue
            name = Path(raw).name
            if name and name not in names:
                names.append(name)
                if len(names) >= 128:
                    return names
    return names


def _score_leakage(report: str, accepted_materials: Any) -> tuple[float, list[str]]:
    warnings: list[str] = []
    for label, pattern in _LEAK_PATTERNS:
        if pattern.search(report):
            warnings.append(f"internal_audit_leak:{label}")
    if strip_process_preamble_before_heading(report) != report.strip():
        warnings.append("process_preamble")
    lowered = report.lower()
    for filename in _material_filenames(accepted_materials):
        if filename.lower() in lowered:
            warnings.append(f"tool_output_filename:{filename[:100]}")
    return (0.0 if warnings else 15.0), warnings


def _task_class(task_goal: Any) -> str:
    goal = _text(task_goal)
    if re.search(r"核对|核验|校验|验证|对账|比对", goal):
        return "verification"
    if re.search(r"监控|盯|阈值|触发|预警|盘中", goal):
        return "monitoring"
    if re.search(r"分析|研究|估值|复盘|策略|报告", goal):
        return "research"
    return "general"


def _task_focus_sources(task_goal: Any) -> tuple[list[str], str]:
    """Extract topic-bearing task-definition values, excluding report guidance."""

    mapping_primary: list[str] = []
    mapping_secondary: list[str] = []
    context_parts: list[str] = []
    if isinstance(task_goal, Mapping):
        primary_keys = {"topic", "title", "name", "subject"}
        secondary_keys = {
            "objective",
            "goal",
            "description",
            "task_goal",
        }
        context_keys = (
            primary_keys
            | secondary_keys
            | {
                "prompt",
                "task_prompt",
                "definition",
            }
        )
        for raw_key, raw_value in task_goal.items():
            key = str(raw_key).strip().lower()
            values = _strings(raw_value, limit=12)
            if key in primary_keys:
                mapping_primary.extend(
                    item for item in values if item not in mapping_primary
                )
            elif key in secondary_keys:
                mapping_secondary.extend(
                    item for item in values if item not in mapping_secondary
                )
            if key in context_keys:
                context_parts.extend(
                    item for item in values if item not in context_parts
                )
    goal = "\n".join(context_parts) if context_parts else _text(task_goal)
    definition = re.split(
        r"(?im)^\s*##\s*(?:汇报|写作|成稿|输出).{0,12}(?:指引|要求|规范)\s*$",
        goal,
        maxsplit=1,
    )[0]
    primary = list(mapping_primary)
    secondary = list(mapping_secondary)
    primary_labels = {"主题", "名称", "标题", "topic", "title", "name"}
    for match in _TASK_FOCUS_FIELD_RE.finditer(definition):
        label = match.group(1).lower()
        value = match.group(2).strip(" -*：:")
        target = primary if label in primary_labels else secondary
        if value and value not in target:
            target.append(value)
    for match in _INLINE_TOPIC_FIELD_RE.finditer(definition):
        value = match.group(1).strip(" -*：:")
        if value and value not in primary:
            primary.append(value)

    sources = primary or secondary
    if not sources:
        sources = [definition[:2_000]]
    return sources[:12], definition


def _task_terms(task_goal: Any) -> list[str]:
    sources, _definition = _task_focus_sources(task_goal)
    result: list[str] = []
    for source in sources:
        for term in _keywords(source, limit=24):
            if term in _TOPIC_GENERIC_TERMS or term in result:
                continue
            result.append(term)
            if len(result) >= 12:
                return result
    return result


def _topic_forms(task_goal: Any) -> list[str]:
    terms = _task_terms(task_goal)
    _sources, definition = _task_focus_sources(task_goal)
    result = list(terms)
    for group in _local_alias_groups(definition):
        if not any(_terms_related(term, form) for term in terms for form in group):
            continue
        for form in group:
            if form not in result:
                result.append(form)
    return result[:24]


def _topic_region_rate(text: Any, forms: Sequence[str]) -> float:
    if not forms:
        return 1.0
    normalized = _normalize(text)
    return 1.0 if any(form in normalized for form in forms) else 0.0


def _report_topic_blocks(report: str) -> list[str]:
    first_heading = _HEADING_RE.search(report)
    body = report[first_heading.end() :] if first_heading else report
    return [
        block.strip()
        for block in re.split(r"\n\s*\n", body)
        if len(_normalize(block)) >= 2
    ][:80]


def _document_topic_rate(blocks: Sequence[str], forms: Sequence[str]) -> float:
    if not forms:
        return 1.0
    if not blocks:
        return 0.0
    matched = sum(_topic_region_rate(block, forms) >= 1.0 for block in blocks)
    target_hits = 1 if len(blocks) <= 2 else 2 if len(blocks) <= 8 else 3
    breadth = min(1.0, matched / target_hits)
    density = min(1.0, (matched / len(blocks)) / 0.3)
    return 0.65 * breadth + 0.35 * density


def _score_topic(
    report: str,
    task_goal: Any,
    required_dimensions: Any,
    *,
    structured_answers: Any = None,
    dimension_limit: int = 32,
    keyword_coverage_threshold: float = 0.5,
) -> tuple[float, list[str], str]:
    warnings: list[str] = []
    task_class = _task_class(task_goal)
    forms = _topic_forms(task_goal)
    headings = _HEADING_RE.findall(report)
    title = (
        headings[0]
        if headings
        else report.splitlines()[0]
        if report.splitlines()
        else ""
    )
    blocks = _report_topic_blocks(report)
    opening = "\n\n".join(blocks[:2])[:1_600]
    ending = "\n\n".join(blocks[-2:])[-1_600:]
    document_rate = _document_topic_rate(blocks, forms)
    title_rate = _topic_region_rate(title, forms)
    opening_rate = max(
        _topic_region_rate(opening, forms), min(title_rate, document_rate)
    )
    ending_rate = max(_topic_region_rate(ending, forms), document_rate)
    if forms and title_rate < 0.5:
        warnings.append("core_topic_missing_from_title")
    if forms and opening_rate < 0.5:
        warnings.append("core_topic_weak_at_opening")
    if forms and ending_rate < 0.5:
        warnings.append("core_topic_weak_at_ending")
    if forms and document_rate < 0.5:
        warnings.append("core_topic_weak_overall")

    dimension_coverage = assess_report_dimension_coverage(
        report,
        required_dimensions,
        structured_answers=structured_answers,
        dimension_limit=dimension_limit,
        keyword_coverage_threshold=keyword_coverage_threshold,
    )
    dimension_rate = float(dimension_coverage["score"])
    if dimension_rate < 1.0:
        warnings.append(f"topic_required_dimension_coverage:{dimension_rate:.0%}")
    polluted = bool(re.search(r"另一个任务|上一个任务|其他任务|题外|无关任务", report))
    if polluted:
        warnings.append("unrelated_task_pollution")
    score = (
        3 * title_rate
        + 2 * opening_rate
        + 2 * ending_rate
        + 4 * document_rate
        + 3 * dimension_rate
        + (0 if polluted else 1)
    )
    return min(15.0, score), warnings, task_class


def _score_actionability(
    report: str,
    task_class: str,
    *,
    emergency_baseline: bool,
) -> tuple[float, list[str]]:
    warnings: list[str] = []
    verification_conclusion = bool(
        re.search(
            r"核对结论|核验结论|核验结果|校验结果|一致|不一致|匹配|可确认|无法确认|已核对|通过",
            report,
        )
    )
    if task_class == "verification" and verification_conclusion:
        return 10.0, warnings

    has_action = bool(
        re.search(
            r"建议|应当|可以|行动|执行|关注|配置|买入|卖出|减仓|增持|等待|跟踪|处理",
            report,
        )
    )
    has_threshold = bool(
        re.search(r"若|当|高于|低于|突破|跌破|阈值|超过|触发", report)
        and _NUMBER_RE.search(report)
    )
    has_invalidation = bool(_INVALIDATION_RE.search(report))
    has_supplement = bool(
        re.search(r"补充|补数|重新查询|核验|跟踪|获取|待.{0,12}数据|下一步", report)
    )
    if emergency_baseline:
        score = (
            (4.0 if _GAP_RE.search(report) else 0.0)
            + (4.0 if has_supplement else 0.0)
            + (
                2.0
                if has_invalidation or re.search(r"边界|仅限|不能据此", report)
                else 0.0
            )
        )
        if score < 10:
            warnings.append("emergency_next_step_or_boundary_incomplete")
        return score, warnings

    checks = (
        ("explicit_action", has_action, 4.0),
        ("threshold", has_threshold, 2.0),
        ("invalidation", has_invalidation, 2.0),
        ("data_supplement_action", has_supplement, 2.0),
    )
    score = sum(weight for _label, passed, weight in checks if passed)
    for label, passed, _weight in checks:
        if not passed:
            warnings.append(f"actionability_missing:{label}")
    if task_class == "verification" and not verification_conclusion:
        warnings.append("verification_conclusion_missing")
    return score, warnings


def _baseline(finalization_method: Any, unresolved_gaps: Any) -> str:
    method = _text(finalization_method).lower()
    has_gaps = bool(_items(unresolved_gaps))
    return (
        "emergency_partial"
        if has_gaps or "emergency" in method or "partial" in method
        else "full"
    )


def _breakdown_item(score: float | None, maximum: int, warnings: list[str]) -> dict:
    return {
        "score": None if score is None else round(max(0.0, min(maximum, score)), 1),
        "max": maximum,
        "warnings": list(dict.fromkeys(warnings)),
    }


def evaluate_report_quality(
    report: Any,
    task_goal: Any,
    required_dimensions: Any,
    output_contract: Any,
    accepted_materials: Any,
    unresolved_gaps: Any,
    finalization_method: Any,
    guide_modules: Any = None,
    *,
    warn_below: int = 55,
    observe_below: int = 65,
    dimension_limit: int = 32,
    keyword_coverage_threshold: float = 0.5,
) -> dict[str, Any]:
    """Return a deterministic 100-point advisory assessment.

    This function has no side effects.  It does not decide whether a report may
    be published and must never be used as a finalization gate.
    """
    report_text = _text(report)[:_MAX_REPORT_CHARS]
    baseline = _baseline(finalization_method, unresolved_gaps)
    emergency_baseline = baseline == "emergency_partial"
    report_dimension_coverage = assess_report_dimension_coverage(
        report_text,
        required_dimensions,
        structured_answers=accepted_materials,
        dimension_limit=dimension_limit,
        keyword_coverage_threshold=keyword_coverage_threshold,
    )
    guide_module_coverage = assess_guide_module_coverage(report_text, guide_modules)
    warn_threshold = max(0, min(100, int(warn_below)))
    observe_threshold = max(warn_threshold, min(100, int(observe_below)))
    if not report_text.strip():
        breakdown = {
            name: _breakdown_item(None, maximum, ["empty_report"])
            for name, maximum in QUALITY_DIMENSIONS.items()
        }
        return {
            "quality_score": None,
            "band": "observe",
            "breakdown": breakdown,
            "advisory_only": True,
            "evaluator_version": EVALUATOR_VERSION,
            "baseline": baseline,
            "task_class": _task_class(task_goal),
            "report_dimension_coverage": report_dimension_coverage,
            "required_dimension_coverage": report_dimension_coverage,
            "guide_module_coverage": guide_module_coverage,
            "warning_reasons": ["empty_report"],
            "thresholds": {
                "quality_warn_below": warn_threshold,
                "quality_observe_below": observe_threshold,
                "dimension_limit": max(1, int(dimension_limit)),
                "keyword_coverage_threshold": max(
                    0.0, min(1.0, float(keyword_coverage_threshold))
                ),
            },
        }

    structure_score, structure_warnings = _score_structure(
        report_text,
        required_dimensions,
        output_contract,
        unresolved_gaps,
        emergency_baseline=emergency_baseline,
        structured_answers=accepted_materials,
        dimension_limit=dimension_limit,
        keyword_coverage_threshold=keyword_coverage_threshold,
    )
    data_score, data_warnings, trace_rate = _score_data_presentation(
        report_text,
        accepted_materials,
        emergency_baseline=emergency_baseline,
    )
    bottom_score, bottom_warnings = _score_bottom_line(
        report_text,
        accepted_materials,
        unresolved_gaps,
        numeric_trace_rate=trace_rate,
    )
    leakage_score, leakage_warnings = _score_leakage(report_text, accepted_materials)
    topic_score, topic_warnings, task_class = _score_topic(
        report_text,
        task_goal,
        required_dimensions,
        structured_answers=accepted_materials,
        dimension_limit=dimension_limit,
        keyword_coverage_threshold=keyword_coverage_threshold,
    )
    action_score, action_warnings = _score_actionability(
        report_text,
        task_class,
        emergency_baseline=emergency_baseline,
    )
    breakdown = {
        "structure_completeness": _breakdown_item(
            structure_score, 15, structure_warnings
        ),
        "data_presentation": _breakdown_item(data_score, 20, data_warnings),
        "bottom_line_compliance": _breakdown_item(bottom_score, 25, bottom_warnings),
        "leakage_and_process_preamble": _breakdown_item(
            leakage_score, 15, leakage_warnings
        ),
        "topic_alignment": _breakdown_item(topic_score, 15, topic_warnings),
        "actionability": _breakdown_item(action_score, 10, action_warnings),
    }
    score = round(sum(float(item["score"] or 0) for item in breakdown.values()))
    band = (
        "warn"
        if score < warn_threshold
        else "observe" if score < observe_threshold else "pass"
    )
    warning_reasons = (
        [f"single_score_below_{warn_threshold}"] if score < warn_threshold else []
    )
    return {
        "quality_score": score,
        "band": band,
        "breakdown": breakdown,
        "advisory_only": True,
        "evaluator_version": EVALUATOR_VERSION,
        "baseline": baseline,
        "task_class": task_class,
        "report_dimension_coverage": report_dimension_coverage,
        "required_dimension_coverage": report_dimension_coverage,
        "guide_module_coverage": guide_module_coverage,
        "warning_reasons": warning_reasons,
        "thresholds": {
            "quality_warn_below": warn_threshold,
            "quality_observe_below": observe_threshold,
            "dimension_limit": max(1, int(dimension_limit)),
            "keyword_coverage_threshold": max(
                0.0, min(1.0, float(keyword_coverage_threshold))
            ),
        },
    }


def failed_quality_result(
    *,
    task_goal: Any = "",
    unresolved_gaps: Any = None,
    finalization_method: Any = "",
    reason: str = "evaluation_failed",
) -> dict[str, Any]:
    """Build the nullable audit record used when advisory scoring fails."""
    breakdown = {
        name: _breakdown_item(None, maximum, [reason])
        for name, maximum in QUALITY_DIMENSIONS.items()
    }
    return {
        "quality_score": None,
        "band": "observe",
        "breakdown": breakdown,
        "advisory_only": True,
        "evaluator_version": EVALUATOR_VERSION,
        "baseline": _baseline(finalization_method, unresolved_gaps),
        "task_class": _task_class(task_goal),
        "warning_reasons": [reason],
    }


def evaluate_report_quality_safely(
    report: Any,
    task_goal: Any,
    required_dimensions: Any,
    output_contract: Any,
    accepted_materials: Any,
    unresolved_gaps: Any,
    finalization_method: Any,
    *,
    guide_modules: Any = None,
    timeout_seconds: float = 1.0,
    warn_below: int = 55,
    observe_below: int = 65,
    dimension_limit: int = 32,
    keyword_coverage_threshold: float = 0.5,
) -> dict[str, Any]:
    """Contain evaluator errors/over-budget execution as a nullable audit score."""
    started = time.monotonic()
    try:
        result = evaluate_report_quality(
            report,
            task_goal,
            required_dimensions,
            output_contract,
            accepted_materials,
            unresolved_gaps,
            finalization_method,
            guide_modules,
            warn_below=warn_below,
            observe_below=observe_below,
            dimension_limit=dimension_limit,
            keyword_coverage_threshold=keyword_coverage_threshold,
        )
    except Exception:
        logger.exception("advisory report quality evaluation failed")
        return failed_quality_result(
            task_goal=task_goal,
            unresolved_gaps=unresolved_gaps,
            finalization_method=finalization_method,
        )
    elapsed = time.monotonic() - started
    if elapsed > max(0.0, float(timeout_seconds)):
        logger.warning(
            "advisory report quality evaluation timed out after %.3fs", elapsed
        )
        return failed_quality_result(
            task_goal=task_goal,
            unresolved_gaps=unresolved_gaps,
            finalization_method=finalization_method,
            reason="evaluation_timeout",
        )
    return result


def apply_warning_policy(
    quality: Mapping[str, Any],
    prior_results: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Apply the single/rolling advisory warning policy to one score."""
    result = deepcopy(dict(quality))
    score = result.get("quality_score")
    reasons = _strings(result.get("warning_reasons"), limit=16)
    thresholds = result.get("thresholds")
    thresholds = thresholds if isinstance(thresholds, Mapping) else {}
    warn_threshold = max(
        0, min(100, int(thresholds.get("quality_warn_below", 55)))
    )
    observe_threshold = max(
        warn_threshold,
        min(100, int(thresholds.get("quality_observe_below", 65))),
    )
    if not isinstance(score, (int, float)) or isinstance(score, bool):
        result["band"] = "observe"
        result["warning_reasons"] = reasons
        return result
    if score < warn_threshold:
        result["band"] = "warn"
        reason = f"single_score_below_{warn_threshold}"
        if reason not in reasons:
            reasons.append(reason)
    elif score < observe_threshold:
        previous = next(
            (item for item in prior_results if isinstance(item, Mapping)), None
        )
        compatible = bool(
            previous
            and previous.get("baseline") == result.get("baseline")
            and previous.get("task_class") == result.get("task_class")
        )
        previous_score = previous.get("quality_score") if compatible else None
        if (
            isinstance(previous_score, (int, float))
            and not isinstance(previous_score, bool)
            and previous_score < observe_threshold
        ):
            result["band"] = "warn"
            reasons.append(f"same_class_consecutive_below_{observe_threshold}")
        else:
            result["band"] = "observe"
    else:
        result["band"] = "pass"
    result["warning_reasons"] = list(dict.fromkeys(reasons))
    return result


def load_previous_quality_results(
    run_root: str | Path,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Read recent sibling-run scores; failure is equivalent to no history."""
    current = Path(run_root).expanduser().resolve()
    parent = current.parent
    candidates: list[tuple[float, Path]] = []
    try:
        for run_dir in parent.iterdir():
            if not run_dir.is_dir() or run_dir.resolve() == current:
                continue
            path = run_dir / "derived" / "orchestration" / "report_quality.json"
            if path.is_file():
                candidates.append((path.stat().st_mtime, path))
    except OSError:
        return []
    results: list[dict[str, Any]] = []
    for _mtime, path in sorted(candidates, reverse=True):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(payload, dict):
            results.append(payload)
            if len(results) >= max(0, int(limit)):
                break
    return results


def load_report_quality(run_root: str | Path) -> dict[str, Any] | None:
    path = (
        Path(run_root).expanduser().resolve()
        / "derived"
        / "orchestration"
        / "report_quality.json"
    )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def is_full_context_quality(value: Any) -> bool:
    return bool(
        isinstance(value, Mapping)
        and value.get("evaluator_version") == EVALUATOR_VERSION
        and value.get("evaluation_context") == "full"
    )
