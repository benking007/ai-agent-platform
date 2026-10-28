# -*- coding: utf-8 -*-
"""Gmail 官方 REST。只读邮件，草稿只调用 drafts.create，不调用 send。

范围是 ``gmail.readonly`` 和 ``gmail.compose``。Google 把「管理草稿」和
「发送」放在同一个 compose 范围里，这里没有发送工具，也不会请求 ``gmail.send``。
"""
from __future__ import annotations

import base64
import re
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlencode

from .connector_oauth import ConnectorError, http_request

_HOST = "https://gmail.googleapis.com/gmail/v1/users/me"
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "name": name,
        "description": description,
        "local": True,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required,
        },
    }


def tool_defs() -> list[dict]:
    return [
        _tool(
            "list_messages",
            "只读。列出邮箱里的邮件 id。不会发送、删除或归档。",
            {"query": {"type": "string", "description": "Gmail 搜索语法，可空"}},
            [],
        ),
        _tool(
            "get_message",
            "只读。查看一封邮件的发件人、主题、时间和摘要。不返回原文附件。",
            {"message_id": {"type": "string"}},
            ["message_id"],
        ),
        _tool(
            "create_draft",
            "只把一封邮件存成草稿。不会发送。",
            {
                "to": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
            },
            ["to", "subject", "body"],
        ),
    ]


def probe(cred: dict) -> dict:
    status, data, _text = http_request(
        "GET",
        f"{_HOST}/profile",
        headers=_headers(cred),
        secrets=_secrets(cred),
    )
    if status != 200 or not isinstance(data, dict) or not data.get("emailAddress"):
        raise ConnectorError(
            "Gmail 没有接受这次授权。请确认已启用 Gmail API，并重新授权。",
            status_code=502,
        )
    updated = dict(cred)
    updated["mode"] = "facade"
    updated["email"] = str(data.get("emailAddress") or "")
    return updated


def invoke(name: str, arguments: dict | None, cred: dict) -> str:
    args = arguments if isinstance(arguments, dict) else {}
    if name == "list_messages":
        return _list(args, cred)
    if name == "get_message":
        return _get(str(args.get("message_id") or ""), cred)
    if name == "create_draft":
        return _draft(args, cred)
    raise ConnectorError("这个工具不能调用", status_code=400)


def _list(args: dict, cred: dict) -> str:
    query = str(args.get("query") or "").replace("\n", " ").strip()[:120]
    params = {"maxResults": "8"}
    if query:
        params["q"] = query
    status, data, _text = http_request(
        "GET",
        f"{_HOST}/messages?{urlencode(params)}",
        headers=_headers(cred),
        secrets=_secrets(cred),
    )
    if status != 200 or not isinstance(data, dict):
        raise ConnectorError("暂时列不出邮件。", status_code=502)
    rows = data.get("messages") if isinstance(data.get("messages"), list) else []
    if not rows:
        return "没有匹配的邮件。"
    lines = []
    for item in rows[:8]:
        if not isinstance(item, dict):
            continue
        message_id = str(item.get("id") or "")
        if message_id:
            lines.append(f"id={message_id}")
    return "\n".join(lines) or "没有匹配的邮件。"


def _get(message_id: str, cred: dict) -> str:
    clean = (message_id or "").strip()
    if not _ID_RE.fullmatch(clean):
        raise ConnectorError("邮件 id 不正确。", status_code=400)
    status, data, _text = http_request(
        "GET",
        f"{_HOST}/messages/{clean}?format=metadata&metadataHeaders=From&metadataHeaders=Subject&metadataHeaders=Date",
        headers=_headers(cred),
        secrets=_secrets(cred),
    )
    if status != 200 or not isinstance(data, dict):
        raise ConnectorError("读不到这封邮件。", status_code=502)
    headers = _header_map(data)
    snippet = str(data.get("snippet") or "").replace("\n", " ")[:400]
    return "\n".join(
        (
            f"From: {headers.get('from', '')}",
            f"Subject: {headers.get('subject', '')}",
            f"Date: {headers.get('date', '')}",
            f"摘要: {snippet}",
        )
    )


def _draft(args: dict, cred: dict) -> str:
    to = str(args.get("to") or "").strip()
    subject = str(args.get("subject") or "").replace("\r", " ").replace("\n", " ").strip()
    body = str(args.get("body") or "")
    if not _EMAIL_RE.fullmatch(to):
        raise ConnectorError("收件人邮箱不正确。", status_code=400)
    if not subject or len(subject) > 180:
        raise ConnectorError("主题不能为空，也不要超过 180 字。", status_code=400)
    if not body.strip() or len(body) > 4000:
        raise ConnectorError("正文不能为空，也不要超过 4000 字。", status_code=400)
    message = EmailMessage()
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode().rstrip("=")
    status, data, _text = http_request(
        "POST",
        f"{_HOST}/drafts",
        headers=_headers(cred),
        json_body={"message": {"raw": raw}},
        secrets=_secrets(cred),
    )
    if status not in {200, 201} or not isinstance(data, dict):
        raise ConnectorError("草稿没有保存。", status_code=502)
    labels = []
    inner = data.get("message") if isinstance(data.get("message"), dict) else {}
    if isinstance(inner.get("labelIds"), list):
        labels = [str(item) for item in inner["labelIds"]]
    if "SENT" in labels:
        raise ConnectorError("服务返回了已发送状态，请到邮箱里确认。这里不会主动发信。", status_code=502)
    draft_id = str(data.get("id") or "")
    return f"已保存草稿，没有发送。draft_id={draft_id}"


def _headers(cred: dict) -> dict[str, str]:
    token = str(cred.get("access_token") or "")
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


def _secrets(cred: dict) -> list[str]:
    found = []
    for key in ("access_token", "refresh_token"):
        value = str(cred.get(key) or "")
        if len(value) >= 8:
            found.append(value)
    return found


def _header_map(data: dict[str, Any]) -> dict[str, str]:
    payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
    rows = payload.get("headers") if isinstance(payload.get("headers"), list) else []
    found: dict[str, str] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip().lower()
        if name:
            found[name] = str(item.get("value") or "")[:240]
    return found
