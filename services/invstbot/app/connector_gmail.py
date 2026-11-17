# -*- coding: utf-8 -*-
"""Gmail 官方远程 MCP 仍留在授权模块里，市场入口已暂停。

个人 Gmail 走 :mod:`app.connector_email` 的 ``gmailbox`` 卡片和应用专用密码。
这里的 REST 函数继续拒绝调用，避免绕过「只保存草稿、不发信」。
"""
from __future__ import annotations

from .connector_oauth import ConnectorError


def tool_defs() -> list[dict]:
    raise ConnectorError("Gmail 已改为官方远程 MCP 登录授权。", status_code=400)


def probe(cred: dict) -> dict:
    raise ConnectorError("Gmail 已改为官方远程 MCP 登录授权。", status_code=400)


def invoke(name: str, arguments: dict | None, cred: dict) -> str:
    raise ConnectorError("Gmail 已改为官方远程 MCP 登录授权。", status_code=400)
