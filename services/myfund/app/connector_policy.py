# -*- coding: utf-8 -*-
"""远程工具露出前的只读过滤。写工具不进模型工具面。"""
from __future__ import annotations

_GITHUB_WRITE = (
    "create",
    "update",
    "delete",
    "push",
    "merge",
    "request",
    "add_",
    "remove_",
    "dismiss",
    "submit",
    "fork",
    "star",
    "unstar",
    "close",
    "reopen",
    "assign",
    "write",
    "upload",
    "lock",
    "unlock",
    "approve",
    "comment",
)
_GITHUB_READ = ("get", "list", "search", "read", "fetch", "find")
_NOTION_WRITE = (
    "create",
    "update",
    "delete",
    "move",
    "duplicate",
    "append",
    "insert",
    "trash",
    "send",
)
_NOTION_READ = ("search", "fetch", "get", "read", "list", "query", "retrieve")


def github_tool_allowed(name: str) -> bool:
    low = (name or "").lower()
    if any(hint in low for hint in _GITHUB_WRITE):
        return False
    return any(hint in low for hint in _GITHUB_READ)


def notion_tool_allowed(name: str) -> bool:
    low = (name or "").lower().replace("-", "_")
    if low in {"notion_get_comments", "get_comments"}:
        return True
    if any(hint in low for hint in _NOTION_WRITE):
        return False
    if "comment" in low and "get" not in low:
        return False
    return any(hint in low for hint in _NOTION_READ)


_GMAIL_BLOCK = (
    "trash",
    "spam",
    "delete",
    "send",
    "create_label",
    "label_thread",
    "unlabel",
    "label_message",
    "update_message_labels",
    "apply_sensitive",
)
_DING_BLOCK = (
    "send",
    "delete",
    "remove",
    "recall",
    "trash",
    "create",
    "update",
    "write",
    "append",
    "insert",
    "invite",
    "forward",
)


def gmail_tool_allowed(name: str) -> bool:
    """草稿可以留，发信、垃圾箱和改标签不行。"""

    low = (name or "").lower()
    return not any(hint in low for hint in _GMAIL_BLOCK)


def email_tool_allowed(name: str) -> bool:
    """授权码邮箱只露出读信、测试连接和保存草稿。发信不进工具面。"""

    from .connector_email import EXPOSED_TOOLS

    return (name or "").strip() in EXPOSED_TOOLS


def _is_mailbox(slug: str) -> bool:
    from .connector_email import is_mailbox_slug

    return is_mailbox_slug(slug)


def dingtalk_tool_allowed(name: str) -> bool:
    """钉钉远程工具默认只读，不发消息、不改文档。"""

    low = (name or "").lower().replace("-", "_")
    return not any(hint in low for hint in _DING_BLOCK)


def remote_allowed(slug: str, name: str) -> bool:
    if slug == "github":
        return github_tool_allowed(name)
    if slug == "notion":
        return notion_tool_allowed(name)
    if slug == "gmail":
        return gmail_tool_allowed(name)
    if _is_mailbox(slug):
        return email_tool_allowed(name)
    if slug in {"dingtalk", "dingdoc", "dingtable"}:
        return dingtalk_tool_allowed(name)
    return True
