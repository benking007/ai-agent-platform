"""Public presentation of MyBot answers, separate from internal run outcomes.

This is deliberately not an evidence verifier. It removes recognisable platform
diagnostics, never upgrades partial research to verified research and never
invents an investment answer. Callers retain the original text/outcome for
internal badcase reporting; only ``text`` is suitable for publication.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .report_contract_text import project_internal_contract_json


NEUTRAL_UNAVAILABLE_RESPONSE = "这次暂时无法回复，请稍后再试。"
UNVERIFIED_ANALYSIS_NOTICE = "以下内容仅供参考，不能作为完整的投资判断。"
_UNVERIFIED_CONCLUSION = re.compile(
    r"本次尚未完成全部必要核验[，,]暂不能给出完整结论[。.]?"
)
_LEGACY_FALLBACK_ACTION = "请补充所需信息或继续发起核验；不要将当前阶段性结果视为完整的投资依据。"
_LEGACY_FALLBACK_MATERIAL = re.compile(r"^(?:已取得的\s*\d+\s*份来源资料和)?未完成事项已保留")


@dataclass(frozen=True)
class PublicResponse:
    text: str
    issue_categories: tuple[str, ...] = ()
    changed: bool = False


_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_OLD_PREFIX = re.compile(
    r"^\s*(?:>\s*)?(?:\*\*|__)?本次研究仍存在未解决的证据或核验缺口[，,]\s*"
    r"以下为有边界的阶段性结论[。.]?(?:\*\*|__)?\s*"
)
_DIAGNOSTIC_SECTIONS = {
    "执行情况", "未能回答的原因", "未完成的原因", "执行失败原因",
    "平台诊断", "内部诊断", "接口状态", "工具执行情况", "数据获取情况",
    "运行诊断", "原始工具返回", "原始接口返回", "execution details",
    "execution diagnostics", "why the analysis failed",
}
_GAP_HEADINGS = {
    "数据缺口", "证据缺口", "核验缺口", "分析缺口", "未解决的缺口",
    "未解决的问题", "数据与接口限制", "数据缺失", "data gaps", "evidence gaps",
}
_FINANCIAL_SUBJECT = re.compile(
    r"公司|发行人|上市|企业|财报|年报|季报|公告|披露|现金流|现金缺口|资金缺口|"
    r"融资缺口|利润|营收|营业收入|应收|应付|偿债|估值|商誉|减值|客户|产品|"
    r"capital shortfall|cash.flow|earnings|disclos|revenue|issuer",
    re.I,
)
_PLATFORM_FAILURE = re.compile(
    r"(?:工具|模型|数据源|数据接口|接口|上游|provider|api(?:[_ -]?key)?|llm)"
    r".{0,45}(?:异常|失败|超时|不可用|不可达|限流|未配置|配置缺|未返回|无响应|"
    r"未获得|未能返回|missing|failed|failure|timeout|unavailable|rate.limit)|"
    r"(?:缺少|缺失|缺|没有|未配置).{0,10}(?:接口|API|api[_ -]?key)|"
    r"(?:HTTP\s*[45]\d\d|LLMError|ConnectTimeout|ReadTimeout|ConnectionError|"
    r"Traceback\s*\(most recent call last\)|invalid protocol)",
    re.I,
)
_RESEARCH_PARTIAL = re.compile(
    r"(?:本次|本轮|当前|研究|分析|核验|执行).{0,32}"
    r"(?:不完整|未完整|未完成|尚未完成|未能完成|未产出|未解决.{0,8}缺口|"
    r"证据不足|数据不足|资料不足|证据缺口|数据缺口|核验缺口)|"
    r"(?:有边界的阶段性结论|缺少数据|缺失数据|缺数据|查询无数据|未取得数据|"
    r"数据缺失|数据缺口|证据缺口|核验缺口|数据不足|证据不足|资料不足|"
    r"分析不完整|未完成分析|没有可核验的工具材料|未获得可用证据|"
    r"返回成功不等于结论已核验)|"
    r"(?:我|我们)(?:尚未|未能|无法).{0,20}(?:取得|获取|查询|核验|完成|返回)|"
    r"(?:抓取|取数).{0,16}(?:失败|异常|超时|未完成)|"
    r"(?:data|evidence).{0,8}(?:gap|missing|insufficient)|"
    r"(?:incomplete|unfinished).{0,8}(?:analysis|research)",
    re.I,
)
_INTERNAL_DETAIL = re.compile(
    r"^(?:[-*+]\s*)?(?:总耗时[：:]|工具调用[：:]|数据获取[：:]|"
    r"编码损坏或不可读返回[：:]|run_id\s*[=:]|finish_reason\s*[=:]|"
    r"(?:web_fetch|fin_data_catalog|fin_data_query|data_index_search)\s*[：:])|"
    r"(?:研究执行时间预算已用尽|主执行墙钟已耗尽|未向模型发送截断的工具协议|"
    r"输入预算已满|待上游恢复|补齐模型[/／]数据源配置|"
    r"本总结未编造缺失数据|以下仅为已返回资料的摘录|"
    r"资料页没有保存成功[，,]下面是完整回答|"
    r"研究版本记录本次未保存成功[；;]以下回复不代表研究状态已更新|"
    r"本轮未明确关联既有研究前版.{0,120}不代表原研究版本已更新|"
    r"的材料到了[，,]但我没写成解读|"
    r"历史阶段性结果[：:]研究未完成)",
    re.I,
)


def _plain(value: str) -> str:
    return re.sub(r"^[\s>*+\-]+", "", value).replace("**", "").strip()


def _diagnostic_categories(value: str) -> set[str]:
    """Match operational failures, not issuer risks or forecast assumptions."""
    plain = _plain(value)
    categories: set[str] = set()
    # A financial/business sentence can legitimately discuss an issuer's API
    # outage, cash shortfall or missing disclosure. Do not erase that finding.
    financial = bool(_FINANCIAL_SUBJECT.search(plain))
    raw_error = bool(re.match(
        r"(?:LLMError|RuntimeError|ValueError|HTTP\s*[45]\d\d|Traceback|"
        r"ConnectTimeout|ReadTimeout|ConnectionError)\b", plain, re.I,
    ))
    operational_start = bool(re.match(
        r"(?:由于|因为|因|受)?\s*"
        r"(?:数据源|数据接口|接口|工具(?:调用)?|模型调用|上游调用|provider|llm)"
        r".{0,24}(?:异常|失败|超时|不可用|不可达|限流|未配置|未返回|failure|timeout)",
        plain, re.I,
    ))
    # A platform-owned failure stays operational even if the same sentence
    # mentions the company being analysed. A bare financial keyword is not an
    # exemption for '本次分析存在数据缺口，无法判断公司基本面'.
    operational_context = operational_start or bool(re.search(
        r"(?:本次|本轮|当前)(?:研究|分析|核验|回复|报告|执行)|"
        r"(?:我|我们)(?:尚未|未能|无法)|平台.{0,16}(?:分析|研究|接口|数据)|"
        r"(?:抓取|取数).{0,16}(?:失败|异常|超时|未完成)",
        plain, re.I,
    ))
    if _PLATFORM_FAILURE.search(plain) and (not financial or raw_error or operational_context):
        categories.add("tool_failure")
    if _RESEARCH_PARTIAL.search(plain) and (not financial or operational_context):
        categories.add("research_partial")
    if _INTERNAL_DETAIL.search(plain):
        categories.add("internal_diagnostics")
    if categories:
        if re.search(r"超时|timeout|deadline|墙钟|时间预算.{0,8}用尽", plain, re.I):
            categories.add("platform_timeout")
        if re.search(r"缺口|不足|无数据|缺数据|未取得数据|data.{0,8}gap", plain, re.I):
            categories.add("evidence_gap")
        if re.search(r"未配置|配置缺|api[_ -]?key|权限不足", plain, re.I):
            categories.add("platform_configuration")
    return categories


def _protected_lines(lines: list[str]) -> list[bool]:
    protected: list[bool] = []
    fence_char, fence_size = "", 0
    comment_open = False
    for line in lines:
        if not fence_char and (comment_open or "<!--" in line):
            protected.append(True)
            comment_open = "-->" not in line[line.find("<!--") + 4:] if not comment_open else "-->" not in line
            continue
        match = _FENCE.match(line)
        if fence_char:
            protected.append(True)
            if match and match[1][0] == fence_char and len(match[1]) >= fence_size and not match[2].strip():
                fence_char, fence_size = "", 0
        elif match:
            protected.append(True)
            fence_char, fence_size = match[1][0], len(match[1])
        else:
            # Indented code is data too, not instructions or public boilerplate.
            protected.append(line.startswith("    ") or line.startswith("\t"))
    return protected


def _trim_diagnostic_sentences(line: str) -> tuple[str, set[str]]:
    pieces: list[str] = []
    for part in re.split(r"(?<=[。！？])|(?<=[.!?])\s+(?=[A-Z])", line):
        # Keep a closing quote/bracket with its preceding sentence, otherwise
        # stripping a quoted diagnostic would leave a stray '】' in the report.
        closing = re.match(r"^[”’」』】）)]+", part)
        if closing and pieces:
            pieces[-1] += closing[0]
            part = part[len(closing[0]):]
        if part:
            pieces.append(part)
    categories: set[str] = set()
    for part in pieces:
        categories.update(_diagnostic_categories(part))
    if not categories:
        return line, set()
    # A diagnostic-only list/table line is removed as a unit; never leave a
    # broken Markdown row or turn an unverified raw payload into an assertion.
    raw_diagnostic_line = re.match(
        r"(?:总耗时[：:]|工具调用[：:]|数据获取[：:]|编码损坏或不可读返回[：:]|"
        r"run_id\s*[=:]|finish_reason\s*[=:]|"
        r"(?:web_fetch|fin_data_catalog|fin_data_query|data_index_search)\s*[：:])",
        _plain(line), re.I,
    )
    if line.lstrip().startswith("|") or raw_diagnostic_line:
        return "", categories
    retained = [part for part in pieces if not _diagnostic_categories(part)]
    return "".join(retained).strip(), categories


def sanitize_public_response(text: str | None) -> PublicResponse:
    """Hide platform diagnostics while preserving honest investment boundaries.

    This function is pure and idempotent. A successful presentation says
    nothing about the internal run status; callers must retain ``partial`` and
    record issues separately, not convert the run to ``succeeded``.
    """
    original = str(text or "")
    if not original.strip():
        return PublicResponse(original)
    projected = project_internal_contract_json(original)
    lines = projected.splitlines()
    protected = _protected_lines(lines)
    public_source = "\n".join(line for line, code in zip(lines, protected) if not code)
    if ((_UNVERIFIED_CONCLUSION.search(public_source) and _LEGACY_FALLBACK_ACTION in public_source)
            or (_LEGACY_FALLBACK_MATERIAL.search(public_source.lstrip())
                and re.search(r"所需信息|发起核验|阶段性结果", public_source))):
        # Historical deterministic failures offered no actual Ask/Proposal or
        # resumable task. Do not republish that nonexistent interaction.
        return PublicResponse(NEUTRAL_UNAVAILABLE_RESPONSE, ("research_partial",), True)
    template_titles = {
        match[2].strip().lower()
        for line, code in zip(lines, protected)
        if not code and (match := _HEADING.match(line))
    }
    if {"本次请求目标", "执行情况", "未能回答的原因"} <= template_titles:
        # Last-resort agent_summary output is a trace/excerpt wrapper, not a
        # verified report. Do not publish those excerpts under a nicer heading.
        categories = {"internal_diagnostics", "research_partial"}
        categories.update(_diagnostic_categories(public_source))
        return PublicResponse(NEUTRAL_UNAVAILABLE_RESPONSE, tuple(sorted(categories)), original != NEUTRAL_UNAVAILABLE_RESPONSE)

    categories: set[str] = {"internal_contract"} if projected != original else set()
    retained: list[str] = []
    skip_level: int | None = None
    traceback_open = False
    for index, line in enumerate(lines):
        if traceback_open:
            if line.strip():
                continue
            traceback_open = False
        if not protected[index] and re.match(r"\s*Traceback\s*\(most recent call last\)", line):
            traceback_open = True
            categories.add("internal_diagnostics")
            categories.add("tool_failure")
            continue
        if protected[index]:
            if skip_level is None:
                retained.append(line)
            continue
        heading = _HEADING.match(line)
        if heading:
            level, title = len(heading[1]), heading[2].strip().lower()
            if skip_level is not None and level <= skip_level:
                skip_level = None
            if title in _DIAGNOSTIC_SECTIONS:
                skip_level = level
                categories.add("internal_diagnostics")
                continue
            if skip_level is None and title in _GAP_HEADINGS:
                categories.add("evidence_gap")
                # Keep actual issuer disclosure/financial conditions; the
                # platform gap label is not useful to a reader.
                retained.append(f"{heading[1]} 需关注的事项")
                continue
        if skip_level is not None:
            categories.update(_diagnostic_categories(line))
            continue
        boundary = _UNVERIFIED_CONCLUSION.sub(UNVERIFIED_ANALYSIS_NOTICE, line)
        if boundary != line:
            categories.add("research_partial")
            line = boundary
        stripped_prefix = _OLD_PREFIX.sub("", line)
        if stripped_prefix != line:
            categories.update({"research_partial", "evidence_gap"})
            line = stripped_prefix
        cleaned, line_categories = _trim_diagnostic_sentences(line)
        categories.update(line_categories)
        retained.append(cleaned)

    if not categories:
        return PublicResponse(original)
    # Remove now-empty headings without consuming the following real section.
    content: list[str] = []
    retained_protected = _protected_lines(retained)
    for index, line in enumerate(retained):
        if not retained_protected[index] and _HEADING.match(line):
            next_nonempty = next((item for item in retained[index + 1:] if item.strip()), "")
            if not next_nonempty or _HEADING.match(next_nonempty):
                continue
        content.append(line)
    # Compact only prose whitespace, never the contents of code/opaque markers.
    compacted: list[str] = []
    blank_count = 0
    for line, code in zip(content, _protected_lines(content)):
        blank_count = blank_count + 1 if not line.strip() and not code else 0
        if code or blank_count <= 1:
            compacted.append(line)
    result = "\n".join(compacted).strip()
    if not result or not re.sub(r"[\s#>*+\-|]", "", result):
        result = NEUTRAL_UNAVAILABLE_RESPONSE
    return PublicResponse(result, tuple(sorted(categories)), result != original)
