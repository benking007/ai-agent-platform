# -*- coding: utf-8 -*-
"""平台托管的 Docling Serve。用户不提供地址，也不在边车里跑 stdio。

环境变量：

- ``DOCLING_SERVE_URL`` 例如 ``http://127.0.0.1:5001``
- ``DOCLING_SERVE_API_KEY`` 可选，只放在 ``X-Api-Key`` 头里

官方接口是 ``POST /v1/convert/file``。``partial_success``、``failure`` 和
``errors`` 都不会被说成完整成功。
"""
from __future__ import annotations

import json
import os
import secrets
from typing import Any
from urllib.parse import urlsplit

from .connector_oauth import ConnectorError, http_request
from .uploads import resolve_upload_path

_FORMATS = {"pdf": "pdf", "docx": "docx", "xlsx": "xlsx", "pptx": "pptx"}
_MIME = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
_MAX_BYTES = 15_000_000
_TEXT_LIMIT = 6000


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
            "parse_document",
            "把当前账号上传的 PDF、Word、Excel 或 PPT 交给平台上的 Docling 解析。"
            "返回正文、来源定位和警告。有警告时不算完整成功。",
            {"file_id": {"type": "string"}},
            ["file_id"],
        )
    ]


def probe() -> None:
    base = _base_url()
    key = _api_key()
    status, _data, _text = http_request(
        "GET",
        f"{base}/health",
        headers=_headers(key),
        secrets=[key],
        timeout=20,
    )
    if status != 200:
        raise ConnectorError("文档解析服务暂时不可用，请稍后再试。", status_code=502)


def invoke(name: str, arguments: dict | None, user_id: int) -> str:
    if name != "parse_document":
        raise ConnectorError("这个工具不能调用", status_code=400)
    args = arguments if isinstance(arguments, dict) else {}
    return _parse(int(user_id), str(args.get("file_id") or ""))


def _parse(user_id: int, file_id: str) -> str:
    path = resolve_upload_path(file_id, int(user_id))
    if path is None or not path.is_file():
        raise ConnectorError("找不到这个文件。", status_code=404)
    ext = path.suffix.lower().lstrip(".")
    kind = _FORMATS.get(ext)
    if not kind:
        raise ConnectorError("文档解析目前支持 PDF、Word（docx）、Excel（xlsx）和 PPT（pptx）。", status_code=400)
    data = path.read_bytes()
    if not data:
        raise ConnectorError("文件是空的。", status_code=400)
    if len(data) > _MAX_BYTES:
        raise ConnectorError("文件超过 15MB，没有送去解析。", status_code=400)
    body, content_type = _multipart(
        [
            ("from_formats", kind),
            ("to_formats", "md"),
            ("to_formats", "json"),
            ("do_ocr", "false"),
            ("abort_on_error", "false"),
        ],
        filename=f"upload.{ext}",
        payload=data,
        mime=_MIME[ext],
    )
    base = _base_url()
    key = _api_key()
    status, parsed, _text = http_request(
        "POST",
        f"{base}/v1/convert/file",
        headers=_headers(key),
        raw_body=body,
        content_type=content_type,
        secrets=[key],
        timeout=60,
    )
    if status != 200 or not isinstance(parsed, dict):
        raise ConnectorError("文档解析没有完成，请稍后再试。", status_code=502)
    return _render(parsed)


def _render(payload: dict[str, Any]) -> str:
    document = payload.get("document") if isinstance(payload.get("document"), dict) else {}
    markdown = str(document.get("md_content") or document.get("text_content") or "").strip()
    status = str(payload.get("status") or "").strip().lower()
    errors = _errors(payload.get("errors"))
    locations = _provenance(document.get("json_content"))
    incomplete = status != "success" or bool(errors) or not markdown
    lines: list[str] = []
    if incomplete:
        reason = status or "empty"
        lines.append(f"解析未完整成功（{reason}）。下面的正文不能当成完整结果。")
    else:
        lines.append("解析完成。")
    if errors:
        lines.append("警告：")
        lines.extend(f"- {item}" for item in errors[:8])
    if markdown:
        snippet = markdown[:_TEXT_LIMIT]
        lines.append("正文：")
        lines.append(snippet)
        if len(markdown) > _TEXT_LIMIT:
            lines.append("…正文已截断")
    else:
        lines.append("没有抽出正文。")
    if locations:
        lines.append("来源定位：")
        lines.extend(locations[:8])
    else:
        lines.append("来源定位：响应里没有页码或坐标。")
    text = "\n".join(lines)
    if incomplete and "解析完成" in text.split("\n", 1)[0]:
        text = text.replace("解析完成", "解析未完整成功", 1)
    return text


def _errors(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    found: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            found.append(item.strip()[:240])
        elif isinstance(item, dict):
            text = str(item.get("message") or item.get("error") or "").strip()
            if text:
                found.append(text[:240])
    return found


def _provenance(raw: Any) -> list[str]:
    found: list[str] = []

    def walk(node: Any) -> None:
        if len(found) >= 8:
            return
        if isinstance(node, dict):
            prov = node.get("prov")
            if isinstance(prov, list):
                snippet = str(node.get("text") or node.get("orig") or "")[:40]
                for item in prov:
                    if not isinstance(item, dict) or len(found) >= 8:
                        continue
                    page = item.get("page_no")
                    bbox = item.get("bbox") if isinstance(item.get("bbox"), dict) else {}
                    span = item.get("charspan")
                    box = ""
                    if bbox:
                        box = " bbox={l},{t},{r},{b}".format(
                            l=bbox.get("l", ""),
                            t=bbox.get("t", ""),
                            r=bbox.get("r", ""),
                            b=bbox.get("b", ""),
                        )
                    span_text = f" charspan={span}" if isinstance(span, list) else ""
                    label = snippet or "片段"
                    found.append(f"- 第{page}页{box}{span_text} {label}")
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = None
    walk(raw)
    return found


def _base_url() -> str:
    raw = os.getenv("DOCLING_SERVE_URL", "").strip().rstrip("/")
    if not raw:
        raise ConnectorError(
            "平台还没有配置文档解析服务。请设置 DOCLING_SERVE_URL，指向已托管的 Docling Serve。",
            status_code=503,
        )
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ConnectorError("DOCLING_SERVE_URL 不是有效的 HTTP 地址。", status_code=503)
    if parts.username or parts.password:
        raise ConnectorError("DOCLING_SERVE_URL 不能带用户名或密码。", status_code=503)
    return raw


def _api_key() -> str:
    return os.getenv("DOCLING_SERVE_API_KEY", "").strip()


def _headers(key: str) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if key:
        headers["X-Api-Key"] = key
    return headers


def _multipart(
    fields: list[tuple[str, str]],
    *,
    filename: str,
    payload: bytes,
    mime: str,
) -> tuple[bytes, str]:
    boundary = "docling" + secrets.token_hex(8)
    chunks: list[bytes] = []
    for key, value in fields:
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                f"{value}\r\n"
            ).encode()
        )
    safe_name = filename.replace('"', "")
    chunks.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="{safe_name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        ).encode()
        + payload
        + b"\r\n"
    )
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"
