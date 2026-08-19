# -*- coding: utf-8 -*-
"""问财宏观自然语言查询：POST /api/v1/macro/query。

复用 hithink-macro-query 的网关约定，但核心逻辑独立实现（不 import 外部技能脚本）。
API Key 只从环境变量 IWENCAI_API_KEY 读取，不接受客户端传入。
"""
from __future__ import annotations

import json
import os
import secrets
import urllib.error
import urllib.request
from typing import Any, Optional, Union

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

SKILL_NAME = "hithink-macro-query"
SKILL_VERSION = "1.0.0"
DEFAULT_API_URL = "https://openapi.iwencai.com/v1/query2data"
DEFAULT_TIMEOUT = 30
EMPTY_DATA_TIP = (
    "未查询到符合条件的数据。建议放宽或简化查询条件后重试。"
    "如仍无数据，可引导用户访问同花顺问财: "
    "https://www.iwencai.com/unifiedwap/chat"
)

router = APIRouter(prefix="/api/v1/macro", tags=["iwencai-macro"])


class MacroQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, description="自然语言宏观查询")
    page: int = Field(1, ge=1, description="页码，从 1 起")
    limit: int = Field(10, ge=1, le=50, description="每页条数，最大 50")


class IwencaiConfigError(Exception):
    """环境未配置 API Key。"""


class IwencaiGatewayError(Exception):
    """网关 HTTP 错误，透传 status_code + 原始 body。"""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        response: Union[str, dict, list, None] = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.response = response


class IwencaiCallError(Exception):
    """网络 / 超时等调用失败。"""


def generate_trace_id() -> str:
    """每次请求新生成 64 位十六进制追踪 ID。"""
    return secrets.token_hex(32)


def _get_api_key() -> str:
    key = os.environ.get("IWENCAI_API_KEY", "").strip()
    if not key:
        raise IwencaiConfigError("IWENCAI_API_KEY 未配置")
    return key


def build_headers(api_key: str, trace_id: str, call_type: str = "normal") -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-Claw-Call-Type": call_type,
        "X-Claw-Skill-Id": SKILL_NAME,
        "X-Claw-Skill-Version": SKILL_VERSION,
        "X-Claw-Plugin-Id": "none",
        "X-Claw-Plugin-Version": "none",
        "X-Claw-Trace-Id": trace_id,
    }


def _decode_body(raw: bytes | str) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return raw


def _parse_json_or_text(text: str) -> Any:
    if not text.strip():
        return ""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def query_macro(
    query: str,
    page: int = 1,
    limit: int = 10,
    call_type: str = "normal",
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """POST 问财 query2data，解析 JSON / 文本，并按 dict/list 分支包装。

    成功时返回解析后的 dict（含 trace_id）。网关 HTTP 错误抛 IwencaiGatewayError。
    """
    api_key = _get_api_key()
    trace_id = generate_trace_id()
    payload = {
        "query": query,
        "page": str(page),
        "limit": str(limit),
        "is_cache": "1",
        "expand_index": "true",
    }
    headers = build_headers(api_key, trace_id, call_type)
    request = urllib.request.Request(
        DEFAULT_API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response_body = _decode_body(response.read())
    except urllib.error.HTTPError as exc:
        error_body = ""
        try:
            error_body = _decode_body(exc.read() if exc.fp else b"")
        except Exception:  # noqa: BLE001
            error_body = ""
        parsed = _parse_json_or_text(error_body)
        raise IwencaiGatewayError(
            f"HTTP 错误 {exc.code}: {exc.reason}",
            status_code=exc.code,
            response=parsed,
        ) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise IwencaiCallError(f"网络错误: {reason}") from exc
    except TimeoutError as exc:
        raise IwencaiCallError(f"请求超时: {exc}") from exc

    if not response_body.strip():
        return {"text_response": "", "trace_id": trace_id}

    parsed_response = _parse_json_or_text(response_body)
    if isinstance(parsed_response, dict):
        parsed_response["trace_id"] = trace_id
        return parsed_response
    if isinstance(parsed_response, list):
        return {"data": parsed_response, "trace_id": trace_id}
    return {"text_response": str(parsed_response), "trace_id": trace_id}


def _passthrough(status_code: Optional[int], response: Any) -> JSONResponse:
    status = int(status_code) if status_code else 502
    if isinstance(response, dict):
        body = dict(response)
        body.setdefault("status_code", status)
        return JSONResponse(status_code=status, content=body)
    if isinstance(response, list):
        return JSONResponse(status_code=status, content=response)
    if isinstance(response, str) and response.strip():
        parsed = _parse_json_or_text(response)
        if parsed is not response:
            return _passthrough(status, parsed)
        return JSONResponse(
            status_code=status,
            content={"error": response, "status_code": status},
        )
    return JSONResponse(
        status_code=status,
        content={"error": "网关错误", "status_code": status},
    )


def _success_payload(
    query: str,
    page: int,
    limit: int,
    result: dict[str, Any],
) -> dict[str, Any]:
    datas = result.get("datas")
    if not isinstance(datas, list):
        datas = []
    try:
        code_count = int(result.get("code_count", 0) or 0)
    except (TypeError, ValueError):
        code_count = 0
    has_more = page * limit < code_count
    output: dict[str, Any] = {
        "success": True,
        "query": query,
        "code_count": code_count,
        "returned_count": len(datas),
        "page": page,
        "limit": limit,
        "has_more": has_more,
        "trace_id": result.get("trace_id", ""),
        "datas": datas,
        "chunks_info": result.get("chunks_info", {}),
    }
    if not datas:
        output["empty_data_tip"] = EMPTY_DATA_TIP
    return output


@router.post("/query")
def macro_query(body: MacroQueryRequest):
    query = body.query.strip()
    if not query:
        return JSONResponse(status_code=400, content={"error": "query 不能为空"})

    try:
        result = query_macro(query=query, page=body.page, limit=body.limit)
    except IwencaiConfigError as exc:
        return JSONResponse(status_code=503, content={"error": str(exc)})
    except IwencaiGatewayError as exc:
        return _passthrough(exc.status_code, exc.response)
    except IwencaiCallError as exc:
        return JSONResponse(status_code=502, content={"error": str(exc)})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(status_code=502, content={"error": f"调用失败: {exc}"})

    if not isinstance(result, dict):
        return JSONResponse(status_code=502, content={"error": "调用失败: 响应无法解析"})

    # 网关 200 但无 datas（额度不足 / 次数超限等）：透传原响应 + HTTP 状态码
    if "datas" not in result:
        passthrough = dict(result)
        passthrough.setdefault("status_code", 200)
        return JSONResponse(status_code=200, content=passthrough)

    return _success_payload(query, body.page, body.limit, result)
