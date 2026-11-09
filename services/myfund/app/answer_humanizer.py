"""终稿去 AI 味：读取 humanizer-zh 技能，对 chat 与日常 Bot 终稿做一轮无工具改写。

技能正文与 HARD_RULES 都从服务目录现读（管理端编辑器写的就是这两份文件），
不在 import 期缓存。改写结果必须通过 ``validate_humanized_answer``，任何失败都
由调用方交付原初稿。
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

HUMANIZER_SKILL_NAME = "humanizer-zh"
HUMANIZER_INSTRUCTION = "按去 AI 味规则编辑以下成稿，保留格式、事实、来源和风险。"
HUMANIZER_ROLE = "summarize"
HARD_RULES_SECTIONS = ("输出结构", "来源规则", "对外表达禁令")
CHAT_HUMANIZER_RULES = (
    "【终稿润色约束】\n"
    "- 只改措辞与句式，不增删事实、数字、日期、来源、链接、风险提示和结论方向。\n"
    "- 保留 Markdown 结构：标题层级、列表、表格（行列与数值不变）、链接和「数据来源」小节。\n"
    "- 形如 ⟦KEEP_0⟧ 的占位符必须原样保留在原位置，不得改写、删除或复制。\n"
    "- 直接输出改后的完整正文，不要输出说明、评分或「以下是改写」之类的话。"
)

STATUS_APPLIED = "applied"
STATUS_FALLBACK = "fallback_draft"
STATUS_SKIPPED_MISSING_SKILL = "skipped_missing_skill"
STATUS_SKIPPED_STRUCTURED = "skipped_structured"

_PLACEHOLDER = "⟦KEEP_{}⟧"
_PLACEHOLDER_RE = re.compile(r"⟦KEEP_(\d+)⟧")
_FENCE_RE = re.compile(r"```[^\n]*\n.*?\n```", re.DOTALL)
_WRAPPED_RE = re.compile(r"```(?:markdown|md)?\s*\n(.*?)\n```", re.DOTALL)
_LIST_MARKER_RE = re.compile(r"^\s*\d+[.、)）]\s*", re.MULTILINE)
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_URL_RE = re.compile(r"https?://[^\s)\]>」』，。；]+")
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)
_HEADING_RE = re.compile(r"^#{1,6}\s", re.MULTILINE)
_CHATTY_PREFIX_RE = re.compile(r"^(?:以下|下面)(?:是|为).{0,12}(?:改写|润色|修改|编辑)")
_SHORT_DRAFT_CHARS = 200


class HumanizerSkillMissing(RuntimeError):
    """humanizer-zh 技能文件缺失或为空。"""


@dataclass
class HumanizeResult:
    text: str
    status: str
    reason: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    duration_ms: int = 0

    def as_meta(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "duration_ms": self.duration_ms,
        }


def load_humanizer_skill() -> str:
    """每次现读 skills/humanizer-zh/SKILL.md；workflow 成稿与 chat 共用。"""
    from .agent_tools import resolve_skill_path

    path = resolve_skill_path(HUMANIZER_SKILL_NAME)
    if path is None:
        raise HumanizerSkillMissing(f"未找到 skill: {HUMANIZER_SKILL_NAME}")
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise HumanizerSkillMissing(f"读取 skill 失败: {exc}") from exc
    if not text:
        raise HumanizerSkillMissing(f"skill 为空: {HUMANIZER_SKILL_NAME}")
    return text


def hard_rules_excerpt() -> str:
    """HARD_RULES 中与成稿形态相关的小节，防止润色破坏结构或触碰对外禁令。"""
    from .agent_prompts import load_hard_rules

    raw = load_hard_rules()
    if not raw:
        return ""
    keep: list[str] = []
    for section in re.split(r"(?=^##\s+)", raw, flags=re.MULTILINE):
        section = section.strip()
        heading = next(iter(section.splitlines()), "")
        if heading and any(
            re.match(rf"##\s+{re.escape(name)}\s*$", heading)
            for name in HARD_RULES_SECTIONS
        ):
            keep.append(section)
    return "\n\n".join(keep)


def split_structured_tail(draft: str) -> tuple[str, str] | None:
    """拆出末尾 ask_user / proposal JSON；拆不干净时返回 None（不润色）。"""
    from .chat_proposal import strip_display_json

    text = str(draft or "")
    prose = strip_display_json(text).rstrip()
    if prose == text.rstrip():
        return prose, text[len(prose):]
    if prose and text.startswith(prose):
        return prose, text[len(prose):]
    return None


def protect_blocks(prose: str) -> tuple[str, list[str]]:
    blocks: list[str] = []

    def keep(match: re.Match[str]) -> str:
        blocks.append(match.group(0))
        return _PLACEHOLDER.format(len(blocks) - 1)

    return _FENCE_RE.sub(keep, prose), blocks


def restore_blocks(text: str, blocks: list[str]) -> str:
    return _PLACEHOLDER_RE.sub(lambda m: blocks[int(m.group(1))], text)


def _numbers(text: str) -> set[str]:
    plain = _LIST_MARKER_RE.sub("", text.replace(",", ""))
    return set(_NUMBER_RE.findall(plain))


def validate_humanized_answer(
    draft: str, candidate: str, *, placeholder_count: int = 0
) -> str:
    """校验改写稿只动了措辞；不通过抛 ValueError，由调用方回退初稿。"""
    text = str(candidate or "").strip()
    wrapped = _WRAPPED_RE.fullmatch(text)
    if wrapped:
        text = wrapped.group(1).strip()
    if not text:
        raise ValueError("润色稿为空")
    if _CHATTY_PREFIX_RE.match(text):
        raise ValueError("润色稿带聊天口吻前缀")
    found = _PLACEHOLDER_RE.findall(text)
    if sorted(int(i) for i in found) != list(range(placeholder_count)):
        raise ValueError("结构化块占位符缺失或重复")
    source = str(draft or "").strip()
    if len(source) >= _SHORT_DRAFT_CHARS:
        ratio = len(text) / len(source)
        if not 0.6 <= ratio <= 1.3:
            raise ValueError(f"润色稿长度比例异常（{ratio:.2f}）")
    elif len(text) > max(2 * len(source), len(source) + 80):
        raise ValueError("润色稿相对短初稿膨胀")
    missing_numbers = _numbers(source) - _numbers(text)
    if missing_numbers:
        sample = "、".join(sorted(missing_numbers)[:5])
        raise ValueError(f"润色稿丢失数字：{sample}")
    missing_urls = set(_URL_RE.findall(source)) - set(_URL_RE.findall(text))
    if missing_urls:
        raise ValueError("润色稿丢失链接")
    if len(_TABLE_ROW_RE.findall(text)) != len(_TABLE_ROW_RE.findall(source)):
        raise ValueError("润色稿表格行数变化")
    if len(_HEADING_RE.findall(text)) < len(_HEADING_RE.findall(source)):
        raise ValueError("润色稿丢失小标题")
    if "数据来源" in source and "数据来源" not in text:
        raise ValueError("润色稿丢失「数据来源」小节")
    return text


def build_humanizer_messages(skill: str, protected: str) -> list[dict[str, str]]:
    system = "\n\n".join(
        part for part in (skill, hard_rules_excerpt(), CHAT_HUMANIZER_RULES) if part
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": f"{HUMANIZER_INSTRUCTION}\n\n{protected}"},
    ]


CompletionFn = Callable[..., Awaitable[dict[str, Any]]]


async def humanize_chat_answer(
    draft: str,
    *,
    backend: str,
    timeout_sec: float,
    max_output_tokens: int,
    on_delta: Callable[[str], None] | None = None,
    on_reset: Callable[[], None] | None = None,
    completion: CompletionFn | None = None,
) -> HumanizeResult:
    """单轮无工具改写；失败、超时或校验不通过都返回原初稿与原因。"""
    from .agent_prompts import clean_answer
    from .llm import LLMError, chat_completion

    call = completion or chat_completion
    started = time.monotonic()
    usage: dict[str, Any] = {}

    def finish(text: str, status: str, reason: str = "") -> HumanizeResult:
        return HumanizeResult(
            text=text,
            status=status,
            reason=reason[:400],
            usage=usage,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    try:
        skill = load_humanizer_skill()
        split = split_structured_tail(draft)
        if split is None or not split[0].strip():
            return finish(draft, STATUS_SKIPPED_STRUCTURED, "正文无可润色的散文部分")
        prose, tail = split
        protected, blocks = protect_blocks(prose)
        messages = build_humanizer_messages(skill, protected)
        deadline = started + max(0.001, float(timeout_sec))
    except HumanizerSkillMissing as exc:
        return finish(draft, STATUS_SKIPPED_MISSING_SKILL, str(exc))
    except Exception as exc:  # noqa: BLE001 - any failure delivers the draft
        return finish(draft, STATUS_FALLBACK, f"润色准备失败：{exc!r}")

    async def run(streaming: bool) -> dict[str, Any]:
        remaining = max(0.001, deadline - time.monotonic())
        kwargs: dict[str, Any] = {
            "max_tokens": int(max_output_tokens),
            "role": HUMANIZER_ROLE,
        }
        if streaming and on_delta is not None:
            kwargs["on_delta"] = on_delta
        return await asyncio.wait_for(call(backend, messages, **kwargs), remaining)

    try:
        try:
            response = await run(streaming=True)
        except LLMError:
            if on_delta is None:
                raise
            if on_reset is not None:
                on_reset()
            response = await run(streaming=False)
            if isinstance(response, dict) and response.get("content"):
                on_delta(str(response["content"]))
    except asyncio.TimeoutError:
        return finish(draft, STATUS_FALLBACK, f"润色超时（>{float(timeout_sec):g} 秒）")
    except Exception as exc:  # noqa: BLE001 - any failure delivers the draft
        return finish(draft, STATUS_FALLBACK, f"润色调用失败：{exc}")
    try:
        response = response if isinstance(response, dict) else {}
        if isinstance(response.get("usage"), dict):
            usage = dict(response["usage"])
        if response.get("finish_reason") == "length":
            return finish(draft, STATUS_FALLBACK, "润色输出被截断")
        text = validate_humanized_answer(
            protected,
            str(response.get("content") or ""),
            placeholder_count=len(blocks),
        )
        final = clean_answer(restore_blocks(text, blocks) + tail).strip()
    except ValueError as exc:
        return finish(draft, STATUS_FALLBACK, str(exc))
    except Exception as exc:  # noqa: BLE001 - any failure delivers the draft
        return finish(draft, STATUS_FALLBACK, f"润色收尾失败：{exc!r}")
    if not final:
        return finish(draft, STATUS_FALLBACK, "润色稿为空")
    return finish(final, STATUS_APPLIED)
