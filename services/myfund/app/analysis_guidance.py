"""Resolve task analysis guidance from durable runtime-owned sources.

Asset-specific dimensions belong to a bound strategy revision or to the
currently registered guide.  Prompt code consumes this small resolver instead
of carrying another copy of business examples or metric checklists.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .asset_registry import get_asset_registry
from .guides_files import guide_report_contract, guide_report_modules_for_request

GUIDANCE_HEADING = "### 动态分析策略来源"
GUIDANCE_START = "<!-- analysis-guidance:start -->"
GUIDANCE_END = "<!-- analysis-guidance:end -->"


def _strings(value: Any, *, limit: int = 64) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    result: list[str] = []
    for item in value:
        if isinstance(item, Mapping):
            item = item.get("question", item.get("value"))
        text = " ".join(str(item or "").split())
        if text and text not in result:
            result.append(text)
        if len(result) >= limit:
            break
    return result


def _bound_strategy_analysis(task: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if (
        not isinstance(task, Mapping)
        or task.get("_strategy_revision_bound") is not True
    ):
        return None
    revision = task.get("_strategy_revision_definition")
    if not isinstance(revision, Mapping):
        return None
    analysis = revision.get("analysis")
    if not isinstance(analysis, Mapping):
        analysis = revision
    required = _strings(analysis.get("required_dimensions"))
    optional = _strings(analysis.get("optional_dimensions"))
    if not required and not optional:
        return None
    return {
        "status": "strategy_revision",
        "source": "strategy_revision",
        "reason": "bound_revision_analysis_contract",
        "strategy_revision_id": task.get("strategy_revision_id"),
        "required_dimensions": required,
        "optional_dimensions": optional,
        "guides": [],
    }


def resolve_analysis_guidance(
    request_text: str,
    symbols: Sequence[str] | None = None,
    *,
    task: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the effective analysis contract and auditable fallback state."""

    strategy = _bound_strategy_analysis(task)
    if strategy is not None:
        return strategy

    registry = get_asset_registry()
    asset_types = registry.resolve_types(
        str(request_text or ""),
        tuple(str(item) for item in symbols or ()),
    )
    guides: list[dict[str, Any]] = []
    required: list[str] = []
    fallback_reasons: list[str] = []
    for asset_type in asset_types:
        contract = guide_report_contract(asset_type)
        status = str(contract.get("status") or "generic_fallback")
        reason = str(contract.get("reason") or "guide_unavailable")
        modules = (
            guide_report_modules_for_request(asset_type, request_text)
            if status == "guide"
            else []
        )
        labels = [
            str(item.get("label") or item.get("title") or "").strip()
            for item in modules
            if isinstance(item, Mapping)
            and str(item.get("label") or item.get("title") or "").strip()
        ]
        guides.append(
            {
                "asset_type": asset_type,
                "status": status,
                "reason": reason,
                "modules": labels,
            }
        )
        if status == "guide":
            required.extend(labels)
        else:
            fallback_reasons.append(f"{asset_type}:{reason}")

    required = list(dict.fromkeys(required))
    if required:
        return {
            "status": "guide",
            "source": "guide",
            "reason": "current_registry_guides",
            "asset_types": list(asset_types),
            "required_dimensions": required,
            "optional_dimensions": [],
            "guides": guides,
        }
    return {
        "status": "generic_fallback",
        "source": "generic_fallback",
        "reason": ",".join(fallback_reasons)
        or ("asset_type_not_resolved" if not asset_types else "guide_unavailable"),
        "asset_types": list(asset_types),
        "required_dimensions": [],
        "optional_dimensions": [],
        "guides": guides,
    }


def render_analysis_guidance(
    request_text: str,
    symbols: Sequence[str] | None = None,
    *,
    task: Mapping[str, Any] | None = None,
) -> str:
    """Render only source identity and current contract, never embedded strategy prose."""

    resolved = resolve_analysis_guidance(request_text, symbols, task=task)
    lines = [GUIDANCE_HEADING, "", f"- **状态**：{resolved['status']}"]
    if resolved["status"] == "strategy_revision":
        revision_id = resolved.get("strategy_revision_id") or "已绑定版本"
        lines.append(
            f"- **来源**：strategy revision {revision_id}；其维度优先于通用提示。"
        )
    elif resolved["status"] == "guide":
        guide_types = [
            str(item.get("asset_type"))
            for item in resolved.get("guides") or []
            if item.get("status") == "guide"
        ]
        lines.append(
            "- **来源**：当前资产 registry 与 guide（"
            + "、".join(guide_types)
            + "）；执行时读取 guide 正文，不以提示词内置知识替代。"
        )
    else:
        lines.extend(
            [
                f"- **来源**：generic_fallback（{resolved['reason']}）。",
                "- 当前没有可用 guide 或绑定 strategy revision；仅执行用户原目标与显式任务契约，不自行扩展资产指标或策略事实。",
            ]
        )
    required = resolved.get("required_dimensions") or []
    if required:
        lines.append("- **当前必答维度**：" + "；".join(str(item) for item in required))
    optional = resolved.get("optional_dimensions") or []
    if optional:
        lines.append("- **当前可选维度**：" + "；".join(str(item) for item in optional))
    return "\n".join([GUIDANCE_START, *lines, GUIDANCE_END])


def append_analysis_guidance(
    prompt: str,
    request_text: str,
    symbols: Sequence[str] | None = None,
    *,
    task: Mapping[str, Any] | None = None,
) -> str:
    """Append the runtime-owned policy once to compiled or legacy task prompts."""

    text = str(prompt or "").strip()
    block = render_analysis_guidance(request_text, symbols, task=task)
    if GUIDANCE_START in text and GUIDANCE_END in text:
        before, tail = text.split(GUIDANCE_START, 1)
        _old, after = tail.split(GUIDANCE_END, 1)
        return f"{before.rstrip()}\n\n{block}{after}".strip()
    return f"{text}\n\n{block}".strip()
