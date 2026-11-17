# -*- coding: utf-8 -*-
"""聊天里的软 @：偏好连接器，以及指向另一只 bot 的提及。

只产生本轮系统提示。不改工具白名单，不设置 tool_choice，
不新开 Jev / 关键词短路，也不读 ROUTING / CUTOVER。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Iterable, Sequence

logger = logging.getLogger(__name__)

# 第一批。不要把 Tushare / FMP / 盈米 / PandaData / 可选层（files、ledger、
# 钉钉办公、gsheets、dingtable）放进来。投研数据与内置行情重叠，不进 @ 芯片。
PREFERRED_CONNECTORS: dict[str, str] = {
    "docling": "Docling",
    "tavily": "Tavily",
    "qqmail": "QQ邮箱",
    "netease": "网易邮箱",
    "gmailbox": "Gmail",
    "outlook": "Outlook",
    "sinamail": "新浪邮箱",
    "sohumail": "搜狐邮箱",
    "notion": "Notion",
    "github": "GitHub",
    "google": "Google Drive",
    "dingdoc": "钉钉文档",
}

# google 连接器是云端硬盘文件工具，不是日历（日历在钉钉办公）也不是表格。
GOOGLE_DRIVE_FILE_TOOLS: tuple[str, ...] = (
    "search_files",
    "read_file_content",
    "get_file_metadata",
    "list_recent_files",
    "download_file_content",
)

_ALIAS_GROUPS: dict[str, tuple[str, ...]] = {
    "docling": ("docling",),
    "tavily": ("tavily",),
    "qqmail": ("qqmail", "qq邮箱", "foxmail"),
    "netease": ("netease", "网易邮箱", "网易", "163邮箱", "126邮箱"),
    "gmailbox": ("gmailbox", "gmail", "googlemail"),
    "outlook": ("outlook", "hotmail", "outlook邮箱"),
    "sinamail": ("sinamail", "新浪邮箱", "新浪"),
    "sohumail": ("sohumail", "搜狐邮箱", "搜狐"),
    "notion": ("notion",),
    "github": ("github",),
    "google": (
        "google",
        "googledrive",
        "gdrive",
        "drive",
        "谷歌",
        "谷歌网盘",
        "谷歌云盘",
        "谷歌云端硬盘",
        "谷歌硬盘",
    ),
    "dingdoc": ("dingdoc", "钉钉文档", "钉钉云文档"),
}

CONNECTOR_ALIASES: dict[str, str] = {
    alias.casefold(): slug
    for slug, aliases in _ALIAS_GROUPS.items()
    for alias in aliases
}

# 明确指「另一只 bot」的说法。单独的 @foo 只有对上用户的 bot 名才算。
GENERIC_BOT_ALIASES: tuple[str, ...] = (
    "其他机器人",
    "其它机器人",
    "另一个机器人",
    "其他bot",
    "其它bot",
    "另一个bot",
    "别的bot",
    "bot",
)

_AT_RE = re.compile(r"(?<![A-Za-z0-9_@.])[@＠]([A-Za-z0-9_\u4e00-\u9fff]{1,64})")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


@dataclass(frozen=True)
class BotRef:
    id: int
    name: str
    enabled: bool = True


@dataclass(frozen=True)
class ConnectorMention:
    slug: str
    token: str


@dataclass(frozen=True)
class BotMention:
    token: str
    status: str
    bot: BotRef | None = None
    candidates: tuple[BotRef, ...] = ()


@dataclass
class MentionAnalysis:
    connectors: list[ConnectorMention] = field(default_factory=list)
    bots: list[BotMention] = field(default_factory=list)

    @property
    def has_signal(self) -> bool:
        return bool(self.connectors or self.bots)


def _rest_is_cjk(rest: str) -> bool:
    return bool(rest) and _CJK_RE.match(rest) is not None


def _longest_alias(token: str, aliases: Iterable[tuple[str, str]]) -> str | None:
    """别名等于整段，或别名后面紧跟中文。避免把 githubcopilot 收成 github。"""

    folded = token.casefold()
    best_alias = ""
    best_slug = ""
    for alias, slug in aliases:
        if folded == alias:
            if len(alias) >= len(best_alias):
                best_alias = alias
                best_slug = slug
            continue
        if folded.startswith(alias) and _rest_is_cjk(token[len(alias) :]):
            if len(alias) > len(best_alias):
                best_alias = alias
                best_slug = slug
    return best_slug or None


def match_connector_slug(token: str) -> str | None:
    return _longest_alias(token, CONNECTOR_ALIASES.items())


def match_generic_bot(token: str) -> str | None:
    pairs = ((alias.casefold(), alias) for alias in GENERIC_BOT_ALIASES)
    found = _longest_alias(token, pairs)
    return found


def _enabled(bots: Sequence[BotRef]) -> list[BotRef]:
    return [bot for bot in bots if bot.enabled]


def _outcome(token: str, bot: BotRef) -> BotMention:
    if not bot.enabled:
        return BotMention(token=token, status="disabled", bot=bot)
    return BotMention(token=token, status="resolved", bot=bot)


def resolve_bot_token(
    token: str,
    bots: Sequence[BotRef],
    current_bot_id: int | None,
) -> BotMention:
    """把一个 @ 词解析成另一只 bot。对不上就当普通文字（ignored）。"""

    text = str(token or "").strip()
    if text.startswith("@") or text.startswith("＠"):
        text = text[1:].strip()
    if not text:
        return BotMention(token=token, status="ignored")
    current_id = int(current_bot_id) if current_bot_id is not None else None
    others = [bot for bot in bots if current_id is None or bot.id != current_id]
    current = next((bot for bot in bots if bot.id == current_id), None)
    folded = text.casefold()

    exact = [bot for bot in others if bot.name.strip().casefold() == folded]
    if len(exact) == 1:
        return _outcome(text, exact[0])
    if len(exact) > 1:
        return BotMention(token=text, status="ambiguous", candidates=tuple(exact))
    if current is not None and current.name.strip().casefold() == folded:
        return BotMention(token=text, status="ignored")

    embedded: list[BotRef] = []
    for bot in others:
        name = bot.name.strip()
        if not name:
            continue
        if folded.startswith(name.casefold()) and _rest_is_cjk(text[len(name) :]):
            embedded.append(bot)
    if embedded:
        longest = max(len(bot.name.strip()) for bot in embedded)
        best = tuple(bot for bot in embedded if len(bot.name.strip()) == longest)
        if len(best) == 1:
            return _outcome(text, best[0])
        return BotMention(token=text, status="ambiguous", candidates=best)

    if match_generic_bot(text):
        enabled = _enabled(others)
        if len(enabled) == 1:
            return BotMention(token=text, status="resolved", bot=enabled[0])
        if len(enabled) > 1:
            return BotMention(token=text, status="ambiguous", candidates=tuple(enabled))
        if others:
            return BotMention(token=text, status="unavailable", candidates=tuple(others))
        return BotMention(token=text, status="missing")

    if text.isascii() and len(text) < 2:
        return BotMention(token=text, status="ignored")
    prefixed = [
        bot
        for bot in others
        if bot.name.strip() and bot.name.strip().casefold().startswith(folded)
        and bot.name.strip().casefold() != folded
    ]
    if prefixed:
        longest = max(len(bot.name.strip()) for bot in prefixed)
        best = tuple(bot for bot in prefixed if len(bot.name.strip()) == longest)
        if len(best) == 1:
            return _outcome(text, best[0])
        return BotMention(token=text, status="ambiguous", candidates=best)
    return BotMention(token=text, status="ignored")


def resolve_send_target(
    target: str,
    bots: Sequence[BotRef],
    current_bot_id: int | None,
) -> BotMention:
    """工具参数：名称、@名称，或另一只 bot 的数字 id。"""

    text = str(target or "").strip()
    if text.startswith("@") or text.startswith("＠"):
        text = text[1:].strip()
    if not text:
        return BotMention(token="", status="missing")
    current_id = int(current_bot_id) if current_bot_id is not None else None
    if text.isdigit():
        bot_id = int(text)
        if current_id is not None and bot_id == current_id:
            return BotMention(token=text, status="self")
        found = next((bot for bot in bots if bot.id == bot_id), None)
        if found is None:
            return BotMention(token=text, status="missing")
        return _outcome(text, found)
    mention = resolve_bot_token(text, bots, current_bot_id)
    if mention.status == "ignored":
        if current_id is not None:
            current = next((bot for bot in bots if bot.id == current_id), None)
            if current is not None and current.name.strip().casefold() == text.casefold():
                return BotMention(token=text, status="self")
        return BotMention(token=text, status="missing")
    return mention


def analyze_mentions(
    text: str,
    bots: Sequence[BotRef] | None = None,
    current_bot_id: int | None = None,
) -> MentionAnalysis:
    """扫描可见正文。邮件地址里的 @ 不当提及。未知 @foo 留在原文里。"""

    owned = list(bots or [])
    analysis = MentionAnalysis()
    seen_slugs: set[str] = set()
    seen_bots: set[tuple] = set()
    for match in _AT_RE.finditer(str(text or "")):
        token = match.group(1)
        slug = match_connector_slug(token)
        if slug and slug not in seen_slugs:
            seen_slugs.add(slug)
            analysis.connectors.append(ConnectorMention(slug=slug, token=token))
            continue
        if slug:
            continue
        mention = resolve_bot_token(token, owned, current_bot_id)
        if mention.status == "ignored":
            continue
        key = (
            mention.status,
            mention.bot.id if mention.bot else None,
            mention.token.casefold(),
        )
        if key in seen_bots:
            continue
        seen_bots.add(key)
        analysis.bots.append(mention)
    return analysis


def _names(bots: Sequence[BotRef], limit: int = 8) -> str:
    labels = [f"「{bot.name.strip() or f'bot {bot.id}'}」" for bot in list(bots)[:limit]]
    return "、".join(labels)


def compose_soft_hint(
    analysis: MentionAnalysis,
    states: dict[str, dict] | None = None,
    *,
    peer_message: bool = False,
) -> str:
    """给本轮系统提示的偏好段。空分析且不是 peer 转入时返回空串。"""

    if not analysis.has_signal and not peer_message:
        return ""
    lines: list[str] = []
    if peer_message:
        lines.append(
            "本轮是另一只 bot 转来的消息。先在这个对话里直接回答。"
            "只有正文明确要求再转给别的 bot 时才调用 send_to_bot，不要自动回传。"
        )
    if analysis.has_signal:
        lines.append(
            "本轮软提示：用户用 @ 点了名，这只表示偏好。"
            "回答仍走当前 bot 的本地工具。被点名的连接器优先，但其它工具也可以用。"
            "不要因为点名就改走专家。"
            "连接器还没连上时，告诉用户如何连接，不要假装已经调用。"
        )
    catalog = states or {}
    for item in analysis.connectors:
        lines.append(_connector_line(item, catalog.get(item.slug)))
    for item in analysis.bots:
        lines.append(_bot_line(item))
    return "\n".join(line for line in lines if line).strip()


def _connector_line(item: ConnectorMention, state: dict | None) -> str:
    label = PREFERRED_CONNECTORS.get(item.slug, item.slug)
    info = state or {}
    name = str(info.get("name") or label)
    prefix = f"mcp_{item.slug}__"
    drive = ""
    if item.slug == "google":
        tools = "、".join(GOOGLE_DRIVE_FILE_TOOLS)
        drive = (
            f"这个连接是 Google Drive 文件，优先 {tools}。"
            "不要改去查日历或表格。"
        )
    from .connector_email import is_mailbox_slug

    if is_mailbox_slug(item.slug):
        drive = "只读或保存草稿，不会发信。"
    ready = info.get("ready")
    if ready is True:
        return (
            f"用户点名了{name}。相关时优先调用 {prefix}* 工具。{drive}"
            "不相关时照常用别的工具，不要硬调。"
        )
    if ready is None:
        return (
            f"用户点名了{name}。相关时优先调用 {prefix}* 工具。{drive}"
            "暂时确认不了是否已连接。请告诉用户到连接应用查看「"
            f"{name}」，不要假装已经调用。"
        )
    hint = str(info.get("credential_hint") or "").strip()
    how = hint or "按页面上的说明完成连接。"
    return (
        f"用户点名了{name}，但现在还不能调用 {prefix}*。{drive}"
        f"请用中文告诉用户：打开连接应用，连接「{name}」。{how}"
        "不要假装已经调用成功。"
    )


def _bot_line(item: BotMention) -> str:
    if item.status == "resolved" and item.bot is not None:
        name = item.bot.name.strip() or f"bot {item.bot.id}"
        return (
            f"用户要把内容发给 bot「{name}」（id {item.bot.id}）。"
            f"调用 send_to_bot，target 用「{name}」，message 用要转达的正文。"
            "调用后用一句短话告诉用户已经送到。这一轮不要自己把对方的任务做完。"
        )
    if item.status == "ambiguous":
        return (
            f"用户写了 @{item.token}，想发给另一只 bot，但还没定是哪一只。"
            f"可选：{_names(item.candidates)}。"
            "先问清目标，不要猜测，也不要调用 send_to_bot。"
        )
    if item.status == "disabled" and item.bot is not None:
        name = item.bot.name.strip() or f"bot {item.bot.id}"
        return (
            f"用户点名的 bot「{name}」已停用。"
            "请说明消息没有发出，不要调用 send_to_bot。"
        )
    if item.status == "unavailable":
        return "其他 bot 都已停用。请说明现在发不出去，不要编造已经发送。"
    if item.status == "missing":
        return (
            f"用户写了 @{item.token}，想发给另一只 bot，但账号下没有其他可用 bot。"
            "请直接说明可以先新建一只，不要编造已经发送。"
        )
    return ""


def list_owned_bots(user_id: int) -> list[BotRef]:
    from .db import get_conn
    from .mybot_internal import public_bot_predicate

    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, name, enabled FROM mybot WHERE user_id = ? AND "+public_bot_predicate(conn)+" ORDER BY id",
            (int(user_id),),
        ).fetchall()
    out: list[BotRef] = []
    for row in rows:
        try:
            enabled = bool(int(row["enabled"] if row["enabled"] is not None else 1))
        except (TypeError, ValueError):
            enabled = True
        out.append(
            BotRef(
                id=int(row["id"]),
                name=str(row["name"] or ""),
                enabled=enabled,
            )
        )
    return out


def load_connector_states(user_id: int, slugs: Sequence[str]) -> dict[str, dict]:
    from .connector_market import list_catalog

    catalog = {str(item.get("slug") or ""): item for item in list_catalog(int(user_id))}
    out: dict[str, dict] = {}
    for slug in slugs:
        row = catalog.get(slug) or {}
        connected = bool(row.get("connected"))
        try:
            tool_count = int(row.get("tool_count") or 0)
        except (TypeError, ValueError):
            tool_count = 0
        known = bool(row)
        out[slug] = {
            "name": str(row.get("name") or PREFERRED_CONNECTORS.get(slug, slug)),
            "connected": connected,
            "tool_count": tool_count,
            "ready": connected and tool_count > 0 if known else None,
            "credential_hint": str(row.get("credential_hint") or ""),
            "known": known,
        }
    return out


def load_turn_mention_hint(
    text: str,
    *,
    user_id: int,
    bot_id: int,
    peer_message: bool = False,
) -> str:
    """本轮要追加的软提示。没有 @ 且不是 peer 转入时不查库。"""

    preliminary = analyze_mentions(text, (), None)
    pending = bool(_AT_RE.search(str(text or ""))) and (
        preliminary.has_signal or _unclassified_ats(text)
    )
    if not pending and not peer_message:
        return ""
    bots: list[BotRef] = []
    if _unclassified_ats(text) or preliminary.bots:
        try:
            bots = list_owned_bots(int(user_id))
        except Exception:
            logger.warning("mybot mention bot list skipped", exc_info=True)
            bots = []
    analysis = analyze_mentions(text, bots, int(bot_id))
    if not analysis.has_signal and not peer_message:
        return ""
    states: dict[str, dict] | None = None
    if analysis.connectors:
        try:
            states = load_connector_states(
                int(user_id),
                [item.slug for item in analysis.connectors],
            )
        except Exception:
            logger.warning("mybot mention connector status skipped", exc_info=True)
            states = {item.slug: {} for item in analysis.connectors}
    return compose_soft_hint(analysis, states, peer_message=peer_message)


def _unclassified_ats(text: str) -> bool:
    for match in _AT_RE.finditer(str(text or "")):
        if not match_connector_slug(match.group(1)):
            return True
    return False
