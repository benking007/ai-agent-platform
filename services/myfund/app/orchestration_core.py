"""Shared, transport-neutral contracts for parent/child orchestration.

The chat and automation adapters intentionally keep their own routing and
runtime policy.  This module only owns JSON-shaped contracts and deterministic
helpers that can be reused without starting an agent, touching a workspace, or
performing I/O.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal, NotRequired, Protocol, TypedDict


class ResearchMode(str, Enum):
    """Public research-mode vocabulary for the future chat adapter."""

    AUTO = "auto"
    SINGLE = "single"
    ORCHESTRATED = "orchestrated"


class ChildTerminalStatus(str, Enum):
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


class VerdictAction(str, Enum):
    ACCEPT = "accept"
    RETRY = "retry"
    FINALIZE_PARTIAL = "finalize_partial"
    FAIL = "fail"


TERMINAL_CHILD_STATUSES = frozenset(item.value for item in ChildTerminalStatus)
VERDICT_ACTIONS = frozenset(item.value for item in VerdictAction)


class UsageItem(TypedDict):
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int
    prompt_cache_miss_tokens: int
    calls: int


class BudgetEnvelope(TypedDict, total=False):
    input_tokens: int
    output_tokens: int
    soft_timeout_sec: float
    hard_timeout_sec: float


class PlannerRequest(TypedDict, total=False):
    schema_version: int
    request_text: str
    symbols: list[str]
    required_dimensions: list[str]
    child_count: int
    parallel_limit: int
    budget: BudgetEnvelope
    context: dict[str, Any]


class ToolScopeRequest(TypedDict, total=False):
    objective: str
    suggested_tools: list[str]
    available_tools: list[str]
    denied_tools: list[str]


class ToolScopeResult(TypedDict):
    allowed_tools: list[str]
    denied_tools: list[str]
    reasons: list[str]


class AssignmentContract(TypedDict, total=False):
    subtask_id: str
    public_label: str
    objective: str
    required_dimensions: list[str]
    target_gap_ids: list[str]
    suggested_tools: list[str]
    tool_scope: ToolScopeResult
    scope_hash: str
    budget: BudgetEnvelope


class PlannerPlan(TypedDict, total=False):
    schema_version: int
    tasks: list[AssignmentContract]
    planning_notes: str
    budget: BudgetEnvelope


class CoverageContract(TypedDict):
    required_dimensions: list[str]
    covered_dimensions: list[str]
    missing_dimensions: list[str]
    score: float


class ChildResultContract(TypedDict, total=False):
    schema_version: int
    run_id: str
    round: int
    child_id: str
    subtask_id: str
    scope_hash: str
    objective: str
    target_gap_ids: list[str]
    status: Literal["success", "partial", "failed", "timeout", "cancelled"]
    coverage: CoverageContract
    facts: list[dict[str, Any]]
    calculations: list[dict[str, Any]]
    gaps: list[dict[str, Any]]
    errors: list[dict[str, Any]]
    summary: str
    runtime: dict[str, Any]
    budget: BudgetEnvelope
    usage: UsageItem


GateVerdictContract = TypedDict(
    "GateVerdictContract",
    {
        "schema_version": int,
        "round": int,
        "pass": bool,
        "usable": bool,
        "recommended_action": Literal["accept", "retry", "finalize_partial", "fail"],
        "accepted_facts": list[dict[str, Any]],
        "accepted_claims": list[dict[str, Any]],
        "coverage": CoverageContract,
        "unresolved_gaps": list[dict[str, Any]],
        "conflicts": list[dict[str, Any]],
        "violations": list[dict[str, Any]],
        "terminal_counts": dict[str, int],
        "usable_results": list[ChildResultContract],
    },
    total=False,
)


class HarnessMaterial(TypedDict, total=False):
    result_path: str
    accepted_result: ChildResultContract
    evidence_references: list[dict[str, Any]]


class HarnessWriterContract(TypedDict, total=False):
    schema_version: int
    original_request: str
    accepted_materials: list[HarnessMaterial]
    readonly_tools: list[str]
    required_dimensions: list[str]
    report_instructions: list[str]
    output_format: str
    forbid_internal_references: bool
    body_only: bool


class PlannerProtocol(Protocol):
    def __call__(self, request: PlannerRequest) -> Awaitable[PlannerPlan]: ...


class ToolScopeProtocol(Protocol):
    def __call__(self, request: ToolScopeRequest) -> ToolScopeResult: ...


class GateProtocol(Protocol):
    def __call__(
        self, results: Sequence[ChildResultContract]
    ) -> GateVerdictContract: ...


class HarnessWriterProtocol(Protocol):
    def __call__(self, contract: HarnessWriterContract) -> Awaitable[str]: ...


@dataclass(frozen=True)
class CoverageAssessment:
    required_dimensions: tuple[str, ...]
    covered_dimensions: tuple[str, ...]
    missing_dimensions: tuple[str, ...]
    score: float

    @property
    def complete(self) -> bool:
        return bool(self.required_dimensions) and not self.missing_dimensions

    def as_contract(self) -> CoverageContract:
        return {
            "required_dimensions": list(self.required_dimensions),
            "covered_dimensions": list(self.covered_dimensions),
            "missing_dimensions": list(self.missing_dimensions),
            "score": self.score,
        }


@dataclass(frozen=True)
class BudgetAllocation:
    child_count: int
    parallel_limit: int
    child: BudgetEnvelope
    finalization: BudgetEnvelope


def _safe_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)


def normalize_string_list(
    value: Any,
    *,
    limit: int,
    allowed: set[str] | frozenset[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Normalize an untrusted JSON array without iterating scalar values."""

    safe_limit = max(0, _safe_int(limit, 0))
    if not isinstance(value, list) or safe_limit == 0:
        return []
    allow = set(allowed) if allowed is not None else None
    normalized: list[str] = []
    for item in value:
        if item is None or isinstance(item, (bool, Mapping, list, tuple, set)):
            continue
        text = str(item).strip()
        if not text or (allow is not None and text not in allow):
            continue
        if text not in normalized:
            normalized.append(text)
        if len(normalized) >= safe_limit:
            break
    return normalized


def narrow_tool_scope(request: ToolScopeRequest) -> ToolScopeResult:
    """Intersect a child suggestion with the parent's available/denied tools."""

    available = normalize_string_list(request.get("available_tools"), limit=512)
    denied = normalize_string_list(request.get("denied_tools"), limit=512)
    denied_set = set(denied)
    candidates = [item for item in available if item not in denied_set]
    suggested = normalize_string_list(
        request.get("suggested_tools"), limit=512, allowed=set(candidates)
    )
    allowed = suggested or candidates
    reasons: list[str] = []
    if suggested:
        reasons.append("suggested_tools_intersected_with_parent_allowlist")
    else:
        reasons.append("parent_allowlist_used")
    if denied_set:
        reasons.append("parent_denied_tools_removed")
    return {
        "allowed_tools": allowed,
        "denied_tools": [item for item in denied if item in set(available)],
        "reasons": reasons,
    }


def _token_count(value: Any) -> int:
    try:
        if isinstance(value, bool):
            return 0
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def normalize_usage(usage: Any) -> dict[str, int] | None:
    """Normalize provider/harness usage without importing runtime config."""

    if not isinstance(usage, dict):
        return None

    def first_number(*keys: str) -> int | None:
        for key in keys:
            if key not in usage or isinstance(usage[key], bool):
                continue
            try:
                value = int(usage[key])
            except (TypeError, ValueError, OverflowError):
                continue
            if value >= 0:
                return value
        return None

    input_tokens = first_number(
        "input_tokens",
        "inputTokens",
        "tokensInput",
        "prompt_tokens",
        "promptTokens",
        "input",
    )
    output_tokens = first_number(
        "output_tokens",
        "outputTokens",
        "tokensOutput",
        "completion_tokens",
        "completionTokens",
        "output",
    )
    cached_input_tokens = first_number(
        "cached_input_tokens",
        "cachedInputTokens",
        "cached_tokens",
        "prompt_cache_hit_tokens",
    )
    details = usage.get("prompt_tokens_details")
    if cached_input_tokens is None and isinstance(details, dict):
        value = details.get("cached_tokens")
        if not isinstance(value, bool):
            try:
                parsed = int(value)
            except (TypeError, ValueError, OverflowError):
                parsed = -1
            if parsed >= 0:
                cached_input_tokens = parsed
    if input_tokens is None and output_tokens is None:
        return None
    return {
        "input_tokens": input_tokens if input_tokens is not None else 0,
        "output_tokens": output_tokens if output_tokens is not None else 0,
        "cached_input_tokens": (
            cached_input_tokens if cached_input_tokens is not None else 0
        ),
    }


def billable_input_tokens(
    input_tokens: int,
    cached_input_tokens: int,
    cache_discount_percent: int,
) -> float:
    """Apply a cache discount without changing reported real token totals."""

    total = _token_count(input_tokens)
    cached = min(total, _token_count(cached_input_tokens))
    discount = max(0, min(100, _token_count(cache_discount_percent)))
    return float(total - cached) + cached * discount / 100.0


def empty_usage_item() -> UsageItem:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "prompt_cache_miss_tokens": 0,
        "calls": 0,
    }


def _merge_usage(target: UsageItem, usage: Any, *, calls: int = 1) -> None:
    normalized = normalize_usage(usage) or {}
    input_tokens = max(0, int(normalized.get("input_tokens") or 0))
    cached = min(input_tokens, max(0, int(normalized.get("cached_input_tokens") or 0)))
    target["input_tokens"] += input_tokens
    target["output_tokens"] += max(0, int(normalized.get("output_tokens") or 0))
    target["cached_input_tokens"] += cached
    if isinstance(usage, Mapping):
        target["prompt_cache_miss_tokens"] += max(
            0, int(usage.get("prompt_cache_miss_tokens") or 0)
        )
    target["calls"] += max(0, int(calls))


class UsageAccumulator:
    """Thread-safe usage ledger grouped by stage, round, child, and model."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._total = empty_usage_item()
        self._by_stage: dict[str, UsageItem] = {}
        self._by_round: dict[str, UsageItem] = {}
        self._by_child: dict[str, UsageItem] = {}
        self._by_model: dict[str, UsageItem] = {}

    def add(
        self,
        usage: Any,
        *,
        stage: str,
        round_no: int | None = None,
        child_id: str | None = None,
        model: str | None = None,
    ) -> None:
        if normalize_usage(usage) is None:
            return
        with self._lock:
            _merge_usage(self._total, usage)
            stage_item = self._by_stage.setdefault(str(stage), empty_usage_item())
            _merge_usage(stage_item, usage)
            if round_no is not None:
                round_item = self._by_round.setdefault(
                    str(int(round_no)), empty_usage_item()
                )
                _merge_usage(round_item, usage)
            if child_id:
                child_item = self._by_child.setdefault(
                    str(child_id), empty_usage_item()
                )
                _merge_usage(child_item, usage)
            model_key = (
                str(model or "configured-default").strip() or "configured-default"
            )
            model_item = self._by_model.setdefault(model_key, empty_usage_item())
            _merge_usage(model_item, usage)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "total": dict(self._total),
                "by_stage": {key: dict(value) for key, value in self._by_stage.items()},
                "by_round": {key: dict(value) for key, value in self._by_round.items()},
                "by_child": {key: dict(value) for key, value in self._by_child.items()},
                "by_model": {key: dict(value) for key, value in self._by_model.items()},
            }


class TokenBudget:
    """Concurrent token budget using the same cache discount as point billing."""

    def __init__(
        self,
        input_limit: int,
        output_limit: int,
        *,
        final_input_reserve: int = 20_000,
        final_output_reserve: int = 4_096,
        cache_discount_percent: int = 50,
    ) -> None:
        self.input_limit = max(0, int(input_limit))
        self.output_limit = max(0, int(output_limit))
        self.final_input_reserve = min(
            self.input_limit, max(0, int(final_input_reserve))
        )
        self.final_output_reserve = min(
            self.output_limit, max(0, int(final_output_reserve))
        )
        self.cache_discount_percent = max(0, min(100, int(cache_discount_percent)))
        self._lock = threading.Lock()
        self._next_id = 1
        self._reserved: dict[int, tuple[int, int, bool]] = {}
        self._actual_input = 0
        self._reported_input = 0
        self._reported_cached_input = 0
        self._actual_output = 0
        self._overrun = False
        self._reservation_misses = 0

    def reserve(
        self, input_tokens: int, output_tokens: int, *, final: bool = False
    ) -> int | None:
        input_need = max(0, int(input_tokens))
        output_need = max(0, int(output_tokens))
        with self._lock:
            reserved_input = sum(item[0] for item in self._reserved.values())
            reserved_output = sum(item[1] for item in self._reserved.values())
            input_cap = (
                self.input_limit
                if final
                else self.input_limit - self.final_input_reserve
            )
            output_cap = (
                self.output_limit
                if final
                else self.output_limit - self.final_output_reserve
            )
            if self._actual_input + reserved_input + input_need > input_cap:
                return None
            if self._actual_output + reserved_output + output_need > output_cap:
                return None
            reservation = self._next_id
            self._next_id += 1
            self._reserved[reservation] = (input_need, output_need, bool(final))
            return reservation

    def commit(self, reservation: int | None, usage: Any) -> None:
        normalized = normalize_usage(usage) or {}
        with self._lock:
            expected = (
                self._reserved.pop(int(reservation), (0, 0, False))
                if reservation
                else (0, 0, False)
            )
            reported_input = max(0, int(normalized.get("input_tokens") or 0))
            cached_input = min(
                reported_input,
                max(0, int(normalized.get("cached_input_tokens") or 0)),
            )
            actual_input = math.ceil(
                billable_input_tokens(
                    reported_input,
                    cached_input,
                    self.cache_discount_percent,
                )
            )
            actual_output = max(0, int(normalized.get("output_tokens") or 0))
            self._reported_input += reported_input
            self._reported_cached_input += cached_input
            self._actual_input += actual_input
            self._actual_output += actual_output
            if actual_input > expected[0] or actual_output > expected[1]:
                self._reservation_misses += 1
            input_cap = (
                self.input_limit
                if expected[2]
                else self.input_limit - self.final_input_reserve
            )
            output_cap = (
                self.output_limit
                if expected[2]
                else self.output_limit - self.final_output_reserve
            )
            if self._actual_input > input_cap or self._actual_output > output_cap:
                self._overrun = True

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "limit": {
                    "input_tokens": self.input_limit,
                    "output_tokens": self.output_limit,
                },
                "actual": {
                    "input_tokens": self._actual_input,
                    "output_tokens": self._actual_output,
                },
                "reported_actual": {
                    "input_tokens": self._reported_input,
                    "cached_input_tokens": self._reported_cached_input,
                    "output_tokens": self._actual_output,
                },
                "cache_discount_percent": self.cache_discount_percent,
                "reserved": {
                    "input_tokens": sum(item[0] for item in self._reserved.values()),
                    "output_tokens": sum(item[1] for item in self._reserved.values()),
                },
                "final_reserve": {
                    "input_tokens": self.final_input_reserve,
                    "output_tokens": self.final_output_reserve,
                },
                "overrun": self._overrun,
                "reservation_misses": self._reservation_misses,
            }


def allocate_child_budget(
    input_tokens: int,
    output_tokens: int,
    *,
    requested_children: int = 2,
    max_children: int = 3,
    parallel_limit: int = 2,
    final_input_reserve: int = 20_000,
    final_output_reserve: int = 4_096,
    child_soft_timeout_sec: float = 120.0,
    child_hard_timeout_sec: float = 150.0,
) -> BudgetAllocation:
    """Deterministically split a future chat-orchestration budget."""

    safe_max = max(1, min(3, int(max_children)))
    child_count = max(1, min(safe_max, int(requested_children)))
    concurrency = max(1, min(child_count, 2, int(parallel_limit)))
    total_input = max(0, int(input_tokens))
    total_output = max(0, int(output_tokens))
    reserve_input = min(total_input, max(0, int(final_input_reserve)))
    reserve_output = min(total_output, max(0, int(final_output_reserve)))
    soft = max(0.0, float(child_soft_timeout_sec))
    hard = max(soft, float(child_hard_timeout_sec))
    return BudgetAllocation(
        child_count=child_count,
        parallel_limit=concurrency,
        child={
            "input_tokens": (total_input - reserve_input) // child_count,
            "output_tokens": (total_output - reserve_output) // child_count,
            "soft_timeout_sec": soft,
            "hard_timeout_sec": hard,
        },
        finalization={
            "input_tokens": reserve_input,
            "output_tokens": reserve_output,
        },
    )


def assignment_scope_hash(assignment: Mapping[str, Any]) -> str:
    normalized = {
        "objective": re.sub(
            r"\s+", " ", str(assignment.get("objective") or "")
        ).strip(),
        "required_dimensions": sorted(
            normalize_string_list(assignment.get("required_dimensions"), limit=32)
        ),
        "target_gap_ids": sorted(
            normalize_string_list(assignment.get("target_gap_ids"), limit=16)
        ),
    }
    encoded = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def assess_coverage(
    required_dimensions: Any,
    covered_dimensions: Any,
    *,
    has_material: bool = True,
    limit: int = 32,
) -> CoverageAssessment:
    required = normalize_string_list(required_dimensions, limit=limit)
    covered_candidates = normalize_string_list(covered_dimensions, limit=limit)
    required_set = set(required)
    covered = (
        [item for item in covered_candidates if item in required_set]
        if has_material
        else []
    )
    covered_set = set(covered)
    missing = [item for item in required if item not in covered_set]
    score = (len(covered) / len(required)) if required else 0.0
    return CoverageAssessment(tuple(required), tuple(covered), tuple(missing), score)


REPORT_BODY_INTERNAL_REFERENCE_RE = re.compile(
    r"(?:\bchild(?:ren)?(?:_[0-9]+)?\b|\bevidence(?:_path|_locator)?\b|"
    r"\bderived(?:/|\b)|result\.json|accepted_child_materials|"
    r"维度核对|结论边界|成稿降级原因|必答维度|分项材料|"
    r"已有分项材料支持|未覆盖该维度|审计字段|成稿机制)",
    re.IGNORECASE,
)


def report_body_contains_internal_reference(value: str) -> bool:
    """Return True when a reader-facing body leaks harness audit locators."""

    return bool(REPORT_BODY_INTERNAL_REFERENCE_RE.search(str(value or "")))


def sanitize_report_body(value: str) -> str:
    """Remove reader-facing audit/process leakage without rewriting analysis."""

    text = str(value or "")
    text = re.sub(r"(?im)^.*\[证据已落盘\].*(?:\n|$)", "", text)
    text = "\n".join(
        line
        for line in text.splitlines()
        if not REPORT_BODY_INTERNAL_REFERENCE_RE.search(line)
    )
    text = REPORT_BODY_INTERNAL_REFERENCE_RE.sub("", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*$\n?", "", text)
    text = re.sub(r"[ \t]+$", "", text, flags=re.MULTILINE)
    return re.sub(r"\n{3,}", "\n\n", text).strip(" -_:：\n")


_DSML_TOOL_MARKER_RE = re.compile(r"[|｜]{2}\s*DSML\s*[|｜]{2}", re.IGNORECASE)
_TOOL_CALL_XML_SIGNAL_RE = re.compile(
    r"<\s*/?\s*(?:tool_calls?|invoke|parameter)\b", re.IGNORECASE
)
_TOOL_CALL_XML_BLOCK_RES = (
    re.compile(
        r"<\s*tool_calls?\b[^>]*>.*?<\s*/\s*tool_calls?\s*>",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"<\s*invoke\b[^>]*>.*?<\s*/\s*invoke\s*>",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"<\s*parameter\b[^>]*>.*?<\s*/\s*parameter\s*>",
        re.IGNORECASE | re.DOTALL,
    ),
)
_UNCLOSED_TOOL_CALL_XML_RE = re.compile(
    r"<\s*(?:tool_calls?|invoke|parameter)\b[^>]*>.*\Z",
    re.IGNORECASE | re.DOTALL,
)


def strip_unparsed_tool_call_xml(value: Any) -> str:
    """Remove model-emitted tool-call XML while retaining surrounding prose."""

    text = str(value or "")
    normalized = _DSML_TOOL_MARKER_RE.sub("", text)
    if not _TOOL_CALL_XML_SIGNAL_RE.search(normalized):
        return text
    for block_re in _TOOL_CALL_XML_BLOCK_RES:
        normalized = block_re.sub("", normalized)
    normalized = _UNCLOSED_TOOL_CALL_XML_RE.sub("", normalized)
    return "\n".join(
        line.rstrip()
        for line in normalized.splitlines()
        if line.strip() and not _TOOL_CALL_XML_SIGNAL_RE.search(line)
    ).strip()


_NUM_RE = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?")


def collect_numeric_tokens(*texts: str, limit: int = 40) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for text in texts:
        for match in _NUM_RE.finditer(text or ""):
            token = match.group(0)
            if token in seen:
                continue
            seen.add(token)
            found.append(token)
            if len(found) >= max(0, int(limit)):
                return found
    return found


_DEPTH_RE = re.compile(r"全面(?:分析|评估)|深度(?:分析|研究|评估)|完整分析")
_CROSS_SOURCE_RE = re.compile(
    r"多源|多渠道|交叉(?:验证|核验|对照)|多个来源|"
    r"(?:两|2|多)轮核验|行情.*(?:公告|研报|新闻|资金)|"
    r"(?:公告|研报|新闻|资金).*(?:行情|公告|研报|新闻|资金)"
)
_COMPARE_RE = re.compile(r"比较|对比|横向|产业链|上中下游|同业")
_LONG_REPORT_RE = re.compile(
    r"长报告|完整(?:的)?(?:分析)?报告|详细(?:的)?报告|深度报告|"
    r"完整详实|结构化(?:的)?\s*Markdown|对比表"
)
_QUICK_LOOKUP_RE = re.compile(
    r"(?:查(?:一下|询)?|看一下|告诉我)?\s*"
    r"(?:最新|现在|当前|今日|今天)?\s*"
    r"(?:价格|现价|行情|涨跌|涨幅|净值|估值|成交量|代码|公告|研报)"
    r"|(?:现在|当前|今天).{0,8}(?:多少|多少钱|涨|跌)"
    r"|最近(?:表现|走势)(?:如何|怎么样|怎么)?"
)
_EXPLICIT_SINGLE_SOURCE_RE = re.compile(
    r"(?:只|仅)(?:查|看|用|基于|参考).{0,16}"
    r"(?:行情|公告|研报|新闻|资金流|净值|网页|来源|数据源)"
    r"|单一(?:来源|数据源)"
)
_SYMBOL_RE = re.compile(
    r"(?<!\d)\d{5,6}(?:\.(?:SH|SZ|HK))?(?!\d)|"
    r"\$[A-Za-z]{1,5}\b|(?:NASDAQ|NYSE|AMEX):[A-Za-z]{1,5}\b",
    re.IGNORECASE,
)
_QUANTIFIED_TARGET_RE = re.compile(
    r"(?P<count>[2-9]|两|二|三|四|五|六|七|八|九)"
    r"\s*(?:只|个|类)\s*(?:A股|港股|美股|股票|基金|ETF|etf|标的|代表)",
    re.IGNORECASE,
)
_CHINESE_COUNT = {
    "两": 2,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def _target_count(
    request_text: str, symbols: Sequence[str] | None, context: Mapping[str, Any] | None
) -> int:
    targets = {
        str(item).strip().upper() for item in (symbols or []) if str(item).strip()
    }
    if isinstance(context, Mapping):
        for key in ("symbols", "targets", "entities"):
            value = context.get(key)
            if isinstance(value, Sequence) and not isinstance(
                value, (str, bytes, bytearray)
            ):
                targets.update(
                    str(item).strip().upper() for item in value if str(item).strip()
                )
        explicit = context.get("asset_count")
        if not isinstance(explicit, bool):
            try:
                explicit_count = max(0, int(explicit))
            except (TypeError, ValueError, OverflowError):
                explicit_count = 0
            if explicit_count > len(targets):
                targets.update(f"__TARGET_{i}" for i in range(explicit_count))
    targets.update(
        match.group(0).upper() for match in _SYMBOL_RE.finditer(request_text)
    )
    for match in _QUANTIFIED_TARGET_RE.finditer(request_text):
        raw_count = match.group("count")
        quantified = _CHINESE_COUNT.get(
            raw_count, int(raw_count) if raw_count.isdigit() else 0
        )
        if quantified > len(targets):
            targets.update(f"__QUANTIFIED_{i}" for i in range(quantified))
    if re.search(r"多(?:只|个)\s*(?:股票|基金|ETF|etf|标的)", request_text):
        targets.update({"__MULTIPLE_0", "__MULTIPLE_1"})
    return len(targets)


def evaluate_research_mode(
    request_text: str,
    symbols: Sequence[str] | None = None,
    context: Mapping[str, Any] | None = None,
) -> tuple[str, int, list[str]]:
    """Recommend single/orchestrated mode without mutating effective routing.

    The raw additive score remains observable, while explicit quick/single-source
    requests are held to ``single`` even if a comparison happens to reach the
    upgrade threshold.  This conservative guard is the M1 precision policy.
    """

    text = " ".join(str(request_text or "").split())
    reasons: list[str] = []
    score = 0
    depth = bool(_DEPTH_RE.search(text))
    if depth:
        score += 2
        reasons.append("depth_intent:+2")
    target_count = _target_count(text, symbols, context)
    if target_count >= 2:
        score += 2
        reasons.append(f"multiple_targets:{target_count}:+2")
    cross_source = bool(_CROSS_SOURCE_RE.search(text))
    if cross_source:
        score += 2
        reasons.append("cross_source_verification:+2")
    comparison = bool(_COMPARE_RE.search(text))
    if comparison:
        score += 1
        reasons.append("comparison_or_value_chain:+1")
    long_report = bool(_LONG_REPORT_RE.search(text))
    if long_report:
        score += 1
        reasons.append("long_report:+1")

    quick_context = (
        bool(context.get("is_quick_lookup")) if isinstance(context, Mapping) else False
    )
    single_context = (
        bool(context.get("single_source")) if isinstance(context, Mapping) else False
    )
    quick_guard = bool(_QUICK_LOOKUP_RE.search(text)) or quick_context
    single_source_guard = (
        bool(_EXPLICIT_SINGLE_SOURCE_RE.search(text)) or single_context
    )
    if quick_guard and not (depth or cross_source or long_report):
        reasons.append("quick_lookup_guard:single")
        return ResearchMode.SINGLE.value, score, reasons
    if single_source_guard and not cross_source:
        reasons.append("single_source_guard:single")
        return ResearchMode.SINGLE.value, score, reasons
    mode = ResearchMode.ORCHESTRATED.value if score >= 3 else ResearchMode.SINGLE.value
    reasons.append(f"threshold:{score}/3:{mode}")
    return mode, score, reasons


class ChildStartedEvent(TypedDict):
    kind: Literal["child_started"]
    schema_version: int
    card_type: Literal["research_child_result"]
    card_key: str
    child_label: str
    objective_summary: str
    status: Literal["running"]
    start_ts: int
    duration_ms: int
    tool_calls: list[str]
    token_usage: dict[str, int]


class ChildCompleteEvent(TypedDict):
    kind: Literal["child_complete"]
    schema_version: int
    card_type: Literal["research_child_result"]
    card_key: str
    child_label: str
    objective_summary: str
    key_findings: list[str]
    confidence: Literal["high", "medium", "low"]
    status: Literal["success", "partial", "timeout"]
    duration_ms: int
    tool_calls: list[str]
    token_usage: dict[str, int]
    evidence_note: str
    data_status: NotRequired[dict[str, Any]]
    start_ts: NotRequired[int]


def extract_key_findings(text: str, *, limit: int = 5) -> list[str]:
    """Prefer concise numeric statements, then fill with other material lines."""

    candidates: list[str] = []
    clean_text = strip_unparsed_tool_call_xml(text)
    for raw in re.split(r"(?:\n+|(?<=[。！？；;!?])\s*)", clean_text):
        item = re.sub(r"^\s*(?:[-*•]|\d+[.)、])\s*", "", raw).strip()
        if item and item not in candidates:
            candidates.append(item[:240])
    numeric = [item for item in candidates if _NUM_RE.search(item)]
    other = [item for item in candidates if item not in numeric]
    return (numeric + other)[: max(0, min(5, int(limit)))]


def _public_child_label(value: str) -> str:
    label = re.sub(r"(?i)\bchild_[0-9]{2}\b", "", str(value or "")).strip(" -_:：")
    return label[:80] or "分项研究"


def _child_card_key(child_label: str, objective_summary: str) -> str:
    """Build a stable opaque key without exposing internal child identifiers."""

    public_label = _public_child_label(child_label)
    objective = str(objective_summary or "")[:240]
    digest = hashlib.sha256(f"{public_label}\0{objective}".encode()).hexdigest()
    return f"research-child-{digest[:16]}"


def build_child_started_event(
    *,
    child_label: str,
    objective_summary: str,
    start_ts: int,
) -> ChildStartedEvent:
    """Build the public running card emitted when a research child starts."""

    public_label = _public_child_label(child_label)
    objective = str(objective_summary or "")[:240]
    return {
        "kind": "child_started",
        "schema_version": 1,
        "card_type": "research_child_result",
        "card_key": _child_card_key(public_label, objective),
        "child_label": public_label,
        "objective_summary": objective,
        "status": "running",
        "start_ts": max(0, int(start_ts)),
        "duration_ms": 0,
        "tool_calls": [],
        "token_usage": {},
    }


def build_child_complete_event(
    *,
    child_label: str,
    objective_summary: str,
    key_findings: Sequence[str],
    confidence: str,
    status: str,
    duration_ms: int,
    tool_calls: Sequence[str],
    token_usage: Mapping[str, Any] | None,
    evidence_note: str,
    data_status: Mapping[str, Any] | None = None,
    card_key: str | None = None,
    start_ts: int | None = None,
) -> ChildCompleteEvent:
    safe_status = status if status in {"success", "partial", "timeout"} else "partial"
    safe_confidence = confidence if confidence in {"high", "medium", "low"} else "low"
    findings = []
    for item in key_findings:
        finding = strip_unparsed_tool_call_xml(item).strip()
        if finding:
            findings.append(finding[:240])
        if len(findings) >= 5:
            break
    usage = normalize_usage(token_usage) or {}
    public_label = _public_child_label(child_label)
    objective = str(objective_summary or "")[:240]
    expected_card_key = _child_card_key(public_label, objective)
    safe_card_key = (
        str(card_key)
        if re.fullmatch(r"research-child-[0-9a-f]{16}", str(card_key or ""))
        else expected_card_key
    )
    card: ChildCompleteEvent = {
        "kind": "child_complete",
        "schema_version": 1,
        "card_type": "research_child_result",
        "card_key": safe_card_key,
        "child_label": public_label,
        "objective_summary": objective,
        "key_findings": findings,
        "confidence": safe_confidence,  # type: ignore[typeddict-item]
        "status": safe_status,  # type: ignore[typeddict-item]
        "duration_ms": max(0, int(duration_ms)),
        "tool_calls": normalize_string_list(list(tool_calls), limit=64),
        "token_usage": {
            "input_tokens": max(0, int(usage.get("input_tokens") or 0)),
            "output_tokens": max(0, int(usage.get("output_tokens") or 0)),
            "cached_input_tokens": max(0, int(usage.get("cached_input_tokens") or 0)),
        },
        "evidence_note": str(evidence_note or "")[:500],
    }
    if start_ts is not None:
        card["start_ts"] = max(0, int(start_ts))
    if data_status is not None:
        card["data_status"] = {
            "state": str(data_status.get("state") or "partial")[:32],
            "reason_codes": normalize_string_list(
                list(data_status.get("reason_codes") or []), limit=16
            ),
            "message": str(data_status.get("message") or "")[:300],
        }
    return card


def summarize_child_card_events(
    events: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Summarize the latest public state of each paired research-child card."""

    cards: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for event in events:
        kind = str(event.get("kind") or "")
        if kind not in {"child_started", "child_complete"}:
            continue
        child_label = _public_child_label(str(event.get("child_label") or ""))
        objective = str(event.get("objective_summary") or "")[:240]
        raw_key = str(event.get("card_key") or "")
        card_key = (
            raw_key
            if re.fullmatch(r"research-child-[0-9a-f]{16}", raw_key)
            else _child_card_key(child_label, objective)
        )
        if card_key not in cards:
            order.append(card_key)
        cards[card_key] = {
            "card_key": card_key,
            "child_label": child_label,
            "objective_summary": objective,
            "status": (
                "running"
                if kind == "child_started"
                else str(event.get("status") or "partial")
            ),
            "start_ts": max(0, int(event.get("start_ts") or event.get("ts") or 0)),
        }

    terminal_counts = {status: 0 for status in TERMINAL_CHILD_STATUSES}
    running_children: list[dict[str, Any]] = []
    for card_key in order:
        card = cards[card_key]
        status = str(card["status"])
        if status == "running":
            running_children.append(dict(card))
        else:
            terminal_counts[
                status if status in TERMINAL_CHILD_STATUSES else "partial"
            ] += 1
    return {
        "child_total": len(cards),
        "child_running": len(running_children),
        "running_children": running_children,
        "child_terminal_counts": terminal_counts,
    }


def child_complete_events_enabled(context: Mapping[str, Any] | None) -> bool:
    """Prototype feature switch; absent/false means no event and zero UI change."""

    return bool(
        isinstance(context, Mapping)
        and context.get("_child_complete_events_enabled") is True
    )
