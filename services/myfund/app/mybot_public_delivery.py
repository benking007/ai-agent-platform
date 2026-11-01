"""MyBot-only publication boundary; private execution diagnostics stay private."""
from __future__ import annotations

from dataclasses import replace
from copy import deepcopy
import json
import logging
import re

from .agent_types import AgentEvent
from .mybot_public_response import NEUTRAL_UNAVAILABLE_RESPONSE, sanitize_public_response

logger = logging.getLogger(__name__)

PUBLICATION_RULES = (
    "\n面向用户的成稿规则：只写与投资问题有关的判断、理由、风险和成立条件。"
    "不要输出平台运行诊断，不使用缺数据、缺接口、接口异常、上游故障、预算耗尽、"
    "分析不完整、证据或核验缺口、研究记录保存失败等说明；这些只保留在内部研究状态。"
    "资料暂不能支持的数字不补造，不把未经核实的判断写成事实；缩小到能支持的结论，"
    "必要时写成具体业务条件、情景假设和风险，例如‘若利润率维持该水平，则…’。"
    "公司财报尚未披露、现金流承压、融资风险等真实投资事实和风险不能隐去。"
    "内部验收状态、工具报错或资料记录说明不要复制到用户正文。"
)


def public_run_text(answer: str, *, status: str = "", error: str = ""):
    response = sanitize_public_response(answer)
    # The marker is protocol data, not prose. Clean its generated preview
    # fields separately while keeping the exact owned Page identity.
    from .library_page import split_library_page_marker
    prose, marker = split_library_page_marker(response.text)
    if marker is not None:
        cleaned = dict(marker)
        categories = set(response.issue_categories)
        for key in ("title", "summary"):
            if isinstance(cleaned.get(key), str):
                field = sanitize_public_response(cleaned[key])
                cleaned[key] = field.text
                categories.update(field.issue_categories)
        if isinstance(cleaned.get("toc"), list):
            headings = [sanitize_public_response(str(item)) for item in cleaned["toc"]]
            cleaned["toc"] = [item.text for item in headings if item.text != NEUTRAL_UNAVAILABLE_RESPONSE]
            categories.update(category for item in headings for category in item.issue_categories)
        if cleaned != marker:
            text = prose + "\n\n<!--library_page " + json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")) + "-->"
            response = replace(response, text=text.strip(), issue_categories=tuple(sorted(categories)), changed=True)
    if not response.text.strip() and status in {"failed", "insufficient_points"}:
        response = replace(response, text=NEUTRAL_UNAVAILABLE_RESPONSE, changed=True)
    return response


def diagnostic_marker(value: str) -> str:
    """Extract fault classes only, never persist tool bodies or prompt excerpts."""
    text = str(value or "")[:4096]
    markers = re.findall(r"\b(?:HTTP\s*[45]\d\d|[A-Za-z][A-Za-z0-9_]{0,40}(?:Error|Timeout))\b", text)
    if re.search(r"超时|timeout|deadline|墙钟|时间预算.{0,8}用尽", text, re.I):
        markers.append("timeout")
    if re.search(r"输入预算|budget.{0,16}(?:exhaust|exceed)|轮次耗尽", text, re.I):
        markers.append("budget_exhausted")
    if re.fullmatch(r"(?:research|library_page)_[a-z_]{1,80}", text):
        markers.append(text)
    return "; ".join(dict.fromkeys(markers))[:160]


def public_turn_plan(plan):
    """Display-only projection; all identity, CAS and verification state survives."""
    if not isinstance(plan, dict):
        return plan
    shown = deepcopy(plan)

    def display(value):
        if isinstance(value, str):
            text = sanitize_public_response(value).text
            return "相关信息待核对" if text == NEUTRAL_UNAVAILABLE_RESPONSE else text
        if isinstance(value, list):
            return [display(item) for item in value]
        if isinstance(value, dict):
            return {key: display(item) if key in {"reason", "message", "text", "error", "detail", "checks"}
                    else item for key, item in value.items()}
        return value

    for key in ("block_reasons", "latest_error", "revision_reason"):
        if key in shown:
            shown[key] = display(shown[key])
    for task in shown.get("tasks") or []:
        for key in ("title", "blocker", "latest_error", "error", "acceptance", "validation"):
            if key in task:
                task[key] = display(task[key])
    for revision in shown.get("revisions") or []:
        if "reason" in revision:
            revision["reason"] = display(revision["reason"])
    return shown


def public_reader_cards(cards):
    """Clean generated reader previews without altering identity/action data."""
    result = []
    for card in cards:
        if not isinstance(card, dict) or card.get("type") != "reader":
            result.append(card)
            continue
        shown = dict(card)
        for key in ("title", "excerpt", "markdown"):
            if isinstance(shown.get(key), str):
                shown[key] = sanitize_public_response(shown[key]).text
        if isinstance(shown.get("toc"), list):
            shown["toc"] = [sanitize_public_response(str(item)).text for item in shown["toc"]]
        result.append(shown)
    return result


class PublicEventBridge:
    """Publish reviewed answers, not partially streamed operational errors.

    The provider may still stream to the private runtime. Whole public answers
    are released once after the result has been processed; this does not add a
    model request. Plans and ordinary tool activity remain available meanwhile.
    """
    def __init__(self, callback=None):
        self.callback = callback
        self.diagnostics: list[dict] = []

    def note(self, kind: str, message: str = "", tool: str = "") -> None:
        row = {"kind": str(kind)[:64], "message": diagnostic_marker(message), "tool": str(tool)[:64]}
        if len(self.diagnostics) < 20 and row not in self.diagnostics:
            self.diagnostics.append(row)

    def __call__(self, event: AgentEvent) -> None:
        kind = str(event.kind or "")
        if kind in {"answer_delta", "answer_reset", "answer", "answer_stream_fallback"}:
            return
        if kind == "error":
            self.note("tool_failure", event.text, event.label or "")
            return
        if kind == "thinking" and (event.metadata or {}).get("partial"):
            return  # A fragment cannot yet be classified safely.
        if kind == "tool":
            from .agent_summary import _tool_result_failed
            if _tool_result_failed(event.text):
                self.note("tool_failure", str(event.text)[:500], event.label or "")
                event = replace(event, text="")
        else:
            shown = sanitize_public_response(event.text)
            for category in shown.issue_categories:
                self.note(category)
            if shown.issue_categories:
                if shown.text == NEUTRAL_UNAVAILABLE_RESPONSE:
                    return
                event = replace(event, text=shown.text)
        if self.callback is not None:
            self.callback(event)

    def publish(self, text: str) -> None:
        if self.callback is not None and text:
            try:
                self.callback(AgentEvent(kind="answer", text=text))
            except Exception:
                logger.warning("public answer notification deferred", exc_info=True)
