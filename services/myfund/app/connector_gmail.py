# -*- coding: utf-8 -*-
"""Gmail 已改走官方远程 MCP，不再调用 gmail.googleapis.com REST。

连接、授权和工具调用在 :mod:`app.connector_market` 与 :mod:`app.connector_oauth`。
"""
from __future__ import annotations

from .connector_oauth import ConnectorError


def tool_defs() -> list[dict]:
    raise ConnectorError("Gmail 已改为官方远程 MCP 登录授权。", status_code=400)


def probe(cred: dict) -> dict:
    raise ConnectorError("Gmail 已改为官方远程 MCP 登录授权。", status_code=400)


def invoke(name: str, arguments: dict | None, cred: dict) -> str:
    raise ConnectorError("Gmail 已改为官方远程 MCP 登录授权。", status_code=400)
