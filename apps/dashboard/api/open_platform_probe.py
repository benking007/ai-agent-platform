"""开放平台数据接口只读探测。

浏览器只提交这一次请求使用的 API Key。服务端再请求网关公开目录里、
且出现在 OpenAPI 映射中的数据接口。不含健康检查。

每个接口只使用自己的文档示例里已经有的、并且该路由接受的字段，
不另加字段，也不套用统一的代码或日期。不做过期、TTL 或新鲜度判断。

状态：
- 可用：HTTP 200，且业务码为 0 或没有业务码；返回体不是空列表
  （有数据行，或者根本不是列表，例如布尔值，都算可用）
- 空数据：HTTP 200，且数据列表长度为 0
- 无数据：网关业务码 50301
- 超时：网关业务码 50302，或单次请求在网关超时（约 8 秒）之前先超时
- 其他：其余情况
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
from typing import Any, AsyncIterator
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

log = logging.getLogger("dashboard.open_platform_probe")

router = APIRouter(tags=["open-platform-probe"])

DEFAULT_GATEWAY = "https://api.invstbot.com"
PUBLIC_HOSTS = frozenset({"api.invstbot.com", "api.invstbot.ai"})
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
GATEWAY_DEADLINE = 8.0
DEFAULT_TIMEOUT = 7.5
DEFAULT_CONCURRENCY = 6
CATALOG_TIMEOUT = 10.0
CATALOG_BYTES = 20_000_000
BODY_BYTES = 262_144
ERROR_LIMIT = 180
STATUSES = ("可用", "空数据", "无数据", "超时", "其他")
_LIST_KEYS = ("list", "rows", "items", "records")
_SKIP_TAILS = frozenset({"health", "live", "docs", "openapi.json"})
_MIN_REDACT = 8

_active_keys: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "open_platform_probe_keys",
    default=frozenset(),
)
_CLIENT_FACTORY = None


class _KeyRedactFilter(logging.Filter):
    """Drop the in-flight API key from httpx / probe log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        keys = _active_keys.get()
        if not keys:
            return True
        record.msg = _scrub(record.msg, keys)
        if isinstance(record.args, dict):
            record.args = {k: _scrub(v, keys) for k, v in record.args.items()}
        elif isinstance(record.args, tuple):
            record.args = tuple(_scrub(v, keys) for v in record.args)
        return True


def _install_redact_filter() -> None:
    redact = _KeyRedactFilter()
    for name in ("httpx", "httpcore", "dashboard.open_platform_probe"):
        target = logging.getLogger(name)
        if not any(isinstance(item, _KeyRedactFilter) for item in target.filters):
            target.addFilter(redact)


_install_redact_filter()


class ProbeError(Exception):
    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


def _scrub(value: Any, keys: frozenset[str]) -> Any:
    usable = frozenset(key for key in keys if key and len(key) >= _MIN_REDACT)
    if not usable:
        return value
    if isinstance(value, str):
        for key in usable:
            if key in value:
                value = value.replace(key, "******")
        return value
    if isinstance(value, dict):
        return {k: _scrub(v, usable) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(_scrub(v, usable) for v in value)
    if isinstance(value, list):
        return [_scrub(v, usable) for v in value]
    try:
        text = str(value)
    except Exception:
        return value
    if any(key in text for key in usable):
        return _scrub(text, usable)
    return value


def probe_timeout_seconds() -> float:
    raw = os.getenv("OPEN_PLATFORM_PROBE_TIMEOUT", "").strip()
    try:
        value = float(raw) if raw else DEFAULT_TIMEOUT
    except ValueError:
        value = DEFAULT_TIMEOUT
    if value <= 0 or value >= GATEWAY_DEADLINE:
        return DEFAULT_TIMEOUT
    return value


def probe_concurrency() -> int:
    raw = os.getenv("OPEN_PLATFORM_PROBE_CONCURRENCY", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_CONCURRENCY
    except ValueError:
        value = DEFAULT_CONCURRENCY
    return min(8, max(4, value))


def normalize_gateway_base(raw: str) -> str:
    parsed = urlsplit((raw or "").strip())
    host = (parsed.hostname or "").lower()
    if (
        parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.scheme not in {"http", "https"}
        or not host
    ):
        raise ProbeError("网关地址未允许")
    path = (parsed.path or "").rstrip("/")
    if path:
        raise ProbeError("网关地址未允许")
    loopback = host in LOOPBACK_HOSTS
    if host not in PUBLIC_HOSTS and not loopback:
        raise ProbeError("网关地址未允许")
    if not loopback and parsed.scheme != "https":
        raise ProbeError("网关地址未允许")
    netloc = f"[{host}]" if ":" in host else host
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    return f"{parsed.scheme}://{netloc}"


def gateway_base() -> str:
    raw = (
        os.getenv("OPEN_PLATFORM_BASE_URL", "").strip()
        or os.getenv("COMPAT_PUBLIC_ORIGIN", "").strip()
        or DEFAULT_GATEWAY
    )
    return normalize_gateway_base(raw)


def gateway_label(base: str) -> str:
    return urlsplit(base).netloc


def _safe_data_path(path: str) -> bool:
    if not isinstance(path, str) or not path.startswith("/api/compat/v1/"):
        return False
    if any(token in path for token in ("..", "\\", "//", "%", " ", "?")):
        return False
    tail = path.rstrip("/").rsplit("/", 1)[-1].lower()
    return tail not in _SKIP_TAILS


def _resolve_schema(schema: Any, components: dict, depth: int = 0) -> dict:
    if not isinstance(schema, dict) or depth > 8:
        return {}
    if "$ref" in schema:
        name = str(schema.get("$ref") or "").rsplit("/", 1)[-1]
        target = (components.get("schemas") or {}).get(name) or {}
        return _resolve_schema(target, components, depth + 1)
    if isinstance(schema.get("allOf"), list):
        merged: dict[str, Any] = {"properties": {}, "required": []}
        for part in schema["allOf"]:
            resolved = _resolve_schema(part, components, depth + 1)
            merged["properties"].update(resolved.get("properties") or {})
            merged["required"] = list(dict.fromkeys(
                [*(merged.get("required") or []), *(resolved.get("required") or [])]
            ))
            if resolved.get("type"):
                merged["type"] = resolved["type"]
            if resolved.get("format"):
                merged["format"] = resolved["format"]
        return merged
    for key in ("anyOf", "oneOf"):
        if isinstance(schema.get(key), list):
            branches = [
                _resolve_schema(part, components, depth + 1)
                for part in schema[key]
                if isinstance(part, dict)
            ]
            concrete = [branch for branch in branches if branch.get("type") != "null"]
            for prefer in ("object", "array", "string", "integer", "number", "boolean"):
                for branch in concrete:
                    if branch.get("type") == prefer or (prefer == "object" and branch.get("properties")):
                        return branch
            return concrete[0] if concrete else {}
    return schema


def _make_field(name: str, schema: dict, location: str, required: bool, sample: Any) -> dict:
    if not isinstance(schema, dict):
        schema = {}
    if sample is None:
        sample = schema.get("example")
    array = schema.get("type") == "array" or name.endswith("Codes")
    return {
        "location": location,
        "required": bool(required),
        "schema": schema,
        "array": array,
        "sample": sample,
    }


def _body_schema(operation: dict, components: dict) -> dict:
    content = ((operation.get("requestBody") or {}).get("content") or {})
    if not isinstance(content, dict):
        return {}
    for key, value in content.items():
        if str(key).split(";", 1)[0].strip() == "application/json" and isinstance(value, dict):
            return _resolve_schema(value.get("schema") or {}, components)
    return {}


def _fields_for(operation: dict, components: dict) -> dict[str, dict]:
    fields: dict[str, dict] = {}
    for param in operation.get("parameters") or []:
        if not isinstance(param, dict) or "$ref" in param or param.get("in") != "query":
            continue
        name = param.get("name")
        if not isinstance(name, str) or not name:
            continue
        schema = _resolve_schema(param.get("schema") or {}, components)
        fields[name] = _make_field(name, schema, "query", bool(param.get("required")), param.get("example"))
    body = _body_schema(operation, components)
    required = {item for item in (body.get("required") or []) if isinstance(item, str)}
    properties = body.get("properties") if isinstance(body.get("properties"), dict) else {}
    for name, schema in properties.items():
        if not isinstance(name, str) or name in fields:
            continue
        resolved = _resolve_schema(schema or {}, components)
        fields[name] = _make_field(name, resolved, "body", name in required, None)
    return fields


def _catalog_index(catalog: dict) -> dict[tuple[str, str], dict]:
    index: dict[tuple[str, str], dict] = {}
    for item in catalog.get("operations") or []:
        if not isinstance(item, dict):
            continue
        method = str(item.get("method") or "").upper()
        path = str(item.get("path") or "")
        if method not in {"GET", "POST"} or not path:
            continue
        key = (method, path)
        previous = index.get(key)
        if previous is None:
            index[key] = item
            continue
        item_example = isinstance(item.get("example"), dict)
        prev_example = isinstance(previous.get("example"), dict)
        if item_example and not prev_example:
            index[key] = item
        elif item_example == prev_example and _as_number(item.get("number")) < _as_number(previous.get("number")):
            index[key] = item
    return index


def _as_number(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return 10**9


def select_operations(openapi: dict, catalog: dict | None) -> list[dict]:
    """Data operations that the OpenAPI mapping actually publishes."""
    paths = openapi.get("paths") if isinstance(openapi, dict) else None
    if not isinstance(paths, dict):
        return []
    components = openapi.get("components") if isinstance(openapi.get("components"), dict) else {}
    by_key = _catalog_index(catalog or {})
    selected = []
    for path, path_item in paths.items():
        if not _safe_data_path(path) or not isinstance(path_item, dict):
            continue
        for method in ("GET", "POST"):
            operation = path_item.get(method.lower())
            if not isinstance(operation, dict):
                continue
            cat = by_key.get((method, path)) or {}
            fields = _fields_for(operation, components)
            for name in cat.get("queryFields") or []:
                if isinstance(name, str) and name in fields:
                    fields[name]["location"] = "query"
            example = cat.get("example") if isinstance(cat.get("example"), dict) else None
            operation_id = operation.get("operationId") or cat.get("operationId") or path
            catalog_id = cat.get("id") or operation_id
            name = cat.get("name") or cat.get("title") or operation.get("summary") or operation_id
            selected.append({
                "id": f"{method} {path}",
                "catalogId": str(catalog_id),
                "operationId": str(operation_id),
                "name": str(name),
                "method": method,
                "path": path,
                "number": _as_number(cat.get("number")),
                "example": example,
                "fields": fields,
            })
    selected.sort(key=lambda item: (item["number"], item["path"], item["method"]))
    return selected


def _query_value(value: Any) -> Any:
    if isinstance(value, list):
        return ",".join(str(item) for item in value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return value
    return json.dumps(value, ensure_ascii=False)


def build_call(op: dict) -> dict:
    """Send the documented example unchanged. Do not add fields it does not have."""
    fields: dict[str, dict] = op.get("fields") or {}
    example = op.get("example") if isinstance(op.get("example"), dict) else {}
    params = {key: value for key, value in example.items() if key in fields}
    query: dict[str, Any] = {}
    body: dict[str, Any] = {}
    method = op.get("method")
    for name, value in params.items():
        spec = fields.get(name) or {}
        if method == "GET" or spec.get("location") == "query":
            query[name] = _query_value(value)
        else:
            body[name] = value
    return {"query": query, "body": None if method == "GET" else body}


def row_count(body: Any) -> int | None:
    """Length of the row list, or None when the payload is not a list."""
    if isinstance(body, list):
        return len(body)
    if not isinstance(body, dict):
        return None
    if "data" in body:
        data = body.get("data")
        if isinstance(data, list):
            return len(data)
        if isinstance(data, dict):
            lists = [data[key] for key in _LIST_KEYS if isinstance(data.get(key), list)]
            if lists:
                return len(lists[0])
            return None
        if data is None:
            total = body.get("totalCount", body.get("total"))
            if total == 0:
                return 0
        return None
    for key in _LIST_KEYS:
        if isinstance(body.get(key), list):
            return len(body[key])
    return None


def _gateway_code(body: Any) -> int | None:
    if not isinstance(body, dict) or "code" not in body:
        return None
    raw = body.get("code")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def _message(body: Any) -> str:
    if isinstance(body, dict) and isinstance(body.get("message"), str):
        return body["message"]
    return ""


def public_error(text: str) -> str:
    line = (text or "").replace("\r", " ").split("\n", 1)[0].strip()
    line = _scrub(line, _active_keys.get())
    if len(line) > ERROR_LIMIT:
        return line[:ERROR_LIMIT] + "…"
    return line


def classify_response(
    http_status: int | None,
    body: Any,
    *,
    timed_out: bool = False,
    transport_error: str = "",
) -> dict:
    code = _gateway_code(body)
    message = _message(body)
    if timed_out or code == 50302:
        status = "超时"
        error = message or "请求超时"
    elif code == 50301:
        status = "无数据"
        error = message
    elif http_status == 200 and code not in (None, 0):
        status = "其他"
        error = message or f"HTTP {http_status}"
    elif http_status == 200:
        rows = row_count(body)
        if rows == 0:
            status = "空数据"
            error = ""
        else:
            status = "可用"
            error = ""
    else:
        status = "其他"
        error = message or transport_error or (f"HTTP {http_status}" if http_status else "请求失败")
    return {
        "httpStatus": http_status,
        "gatewayCode": code,
        "status": status,
        "error": public_error(error),
    }


def _row(op: dict, **fields: Any) -> dict:
    base = {
        "id": op["id"],
        "catalogId": op.get("catalogId") or op.get("operationId") or op["id"],
        "operationId": op.get("operationId") or "",
        "name": op.get("name") or op.get("operationId") or op["path"],
        "method": op["method"],
        "path": op["path"],
        "httpStatus": None,
        "gatewayCode": None,
        "status": "其他",
        "error": "",
    }
    base.update(fields)
    base["error"] = public_error(str(base.get("error") or ""))
    return base


def _parse_json(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return None


async def _read_capped(resp: httpx.Response, limit: int) -> tuple[bytes, bool]:
    chunks: list[bytes] = []
    size = 0
    truncated = False
    async for chunk in resp.aiter_bytes():
        if not chunk:
            continue
        if size + len(chunk) > limit:
            chunks.append(chunk[: max(0, limit - size)])
            truncated = True
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks), truncated


async def _get_json(client: httpx.AsyncClient, url: str, timeout: float) -> dict:
    try:
        async with client.stream(
            "GET",
            url,
            headers={"Accept": "application/json"},
            timeout=timeout,
            follow_redirects=False,
        ) as resp:
            raw, truncated = await _read_capped(resp, CATALOG_BYTES)
            status = resp.status_code
    except httpx.HTTPError as exc:
        raise ProbeError("开放平台目录暂时不可用") from exc
    if status != 200 or truncated:
        raise ProbeError("开放平台目录暂时不可用")
    data = _parse_json(raw)
    if not isinstance(data, dict):
        raise ProbeError("开放平台目录暂时不可用")
    return data


async def load_operations(client: httpx.AsyncClient, base: str) -> list[dict]:
    spec = await _get_json(client, base.rstrip("/") + "/api/compat/v1/openapi.json", CATALOG_TIMEOUT)
    try:
        catalog = await _get_json(client, base.rstrip("/") + "/catalog", CATALOG_TIMEOUT)
    except ProbeError:
        log.warning("open-platform catalog unavailable; using openapi only")
        catalog = {"operations": []}
    return select_operations(spec, catalog)


async def probe_one(
    client: httpx.AsyncClient,
    base: str,
    op: dict,
    api_key: str,
    timeout: float,
) -> dict:
    if not _safe_data_path(op.get("path") or ""):
        return _row(op, status="其他", error="接口路径无效")
    call = build_call(op)
    url = base.rstrip("/") + op["path"]
    kwargs: dict[str, Any] = {
        "headers": {"apiKey": api_key, "Accept": "application/json"},
        "timeout": timeout,
        "follow_redirects": False,
    }
    if call["query"]:
        kwargs["params"] = call["query"]
    if call["body"] is not None:
        kwargs["json"] = call["body"]
    try:
        async with client.stream(op["method"], url, **kwargs) as resp:
            status = resp.status_code
            if 300 <= status < 400:
                return _row(op, httpStatus=status, status="其他", error="未跟随重定向")
            raw, truncated = await _read_capped(resp, BODY_BYTES)
    except httpx.TimeoutException:
        return _row(op, status="超时", error="请求超时")
    except httpx.HTTPError:
        return _row(op, status="其他", error="连接失败")
    body = _parse_json(raw)
    if truncated and status == 200 and row_count(body) == 0:
        code_hint = _gateway_code(body)
        body = {"code": 0 if code_hint is None else code_hint, "data": {"truncated": True}}
    classified = classify_response(status, body)
    return _row(op, **classified)


def _empty_counts() -> dict[str, int]:
    return {status: 0 for status in STATUSES}


def _new_client() -> httpx.AsyncClient:
    if _CLIENT_FACTORY is not None:
        return _CLIENT_FACTORY()
    return httpx.AsyncClient(follow_redirects=False, trust_env=False)


async def iter_probe_events(
    client: httpx.AsyncClient,
    *,
    api_key: str,
    redact_keys: frozenset[str] | None = None,
    concurrency: int | None = None,
    timeout: float | None = None,
) -> AsyncIterator[dict]:
    keys = {api_key, *(redact_keys or frozenset())}
    token = _active_keys.set(frozenset(key for key in keys if key))
    try:
        yield {"type": "phase", "message": "正在读取接口目录…"}
        try:
            base = gateway_base()
        except ProbeError:
            yield {"type": "error", "message": "网关地址未允许"}
            return
        try:
            operations = await load_operations(client, base)
        except ProbeError as exc:
            yield {"type": "error", "message": exc.message}
            return
        except Exception:
            log.warning("open-platform catalog failed error_type=unexpected")
            yield {"type": "error", "message": "开放平台目录暂时不可用"}
            return
        pending_rows = [
            _row(op, status="探测中", error="")
            for op in operations
        ]
        yield {
            "type": "start",
            "total": len(operations),
            "gatewayHost": gateway_label(base),
            "operations": pending_rows,
        }
        if not operations:
            yield {"type": "done", "total": 0, "counts": _empty_counts()}
            return
        limit = concurrency if concurrency is not None else probe_concurrency()
        limit = min(8, max(1, int(limit)))
        budget = timeout if timeout is not None else probe_timeout_seconds()
        if budget <= 0 or budget >= GATEWAY_DEADLINE:
            budget = DEFAULT_TIMEOUT
        log.info(
            "open-platform probe start total=%s concurrency=%s timeout=%s host=%s",
            len(operations),
            limit,
            budget,
            gateway_label(base),
        )
        sem = asyncio.Semaphore(limit)

        async def bounded(op: dict) -> dict:
            async with sem:
                try:
                    return await probe_one(client, base, op, api_key, budget)
                except Exception:
                    log.warning("open-platform probe row failed error_type=unexpected")
                    return _row(op, status="其他", error="探测失败")

        tasks = [asyncio.create_task(bounded(op)) for op in operations]
        pending = set(tasks)
        finished = 0
        counts = _empty_counts()
        try:
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    try:
                        row = task.result()
                    except Exception:
                        log.warning("open-platform probe task failed error_type=unexpected")
                        continue
                    counts[row["status"]] = counts.get(row["status"], 0) + 1
                    finished += 1
                    yield {"type": "row", "done": finished, "total": len(operations), "row": row}
        finally:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        log.info("open-platform probe finish total=%s", len(operations))
        yield {"type": "done", "total": len(operations), "counts": counts}
    finally:
        _active_keys.reset(token)


def _meta_payload() -> dict:
    payload = {
        "gatewayHost": "",
        "gatewayError": "",
    }
    try:
        payload["gatewayHost"] = gateway_label(gateway_base())
    except ProbeError:
        payload["gatewayError"] = "网关地址未允许"
    return payload


@router.get("/api/open-platform/probe/meta")
async def probe_meta():
    return JSONResponse(_meta_payload(), headers={"Cache-Control": "no-store"})


@router.post("/api/open-platform/probe")
async def probe(request: Request):
    raw = await request.body()
    if len(raw) > 8192:
        return JSONResponse({"error": "请求过大"}, status_code=400)
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except (UnicodeError, json.JSONDecodeError):
        return JSONResponse({"error": "请求格式无效"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "请求格式无效"}, status_code=400)
    supplied = payload.get("apiKey") if isinstance(payload.get("apiKey"), str) else ""
    payload.clear()
    api_key = supplied.strip()
    if not api_key or len(api_key) > 256 or any(ch in api_key for ch in "\r\n"):
        return JSONResponse({"error": "需要 API Key"}, status_code=400)
    try:
        gateway_base()
    except ProbeError:
        return JSONResponse({"error": "网关地址未允许"}, status_code=400)
    redact = frozenset({api_key})

    async def generate():
        client = _new_client()
        try:
            token = _active_keys.set(redact)
            try:
                async for event in iter_probe_events(
                    client,
                    api_key=api_key,
                    redact_keys=redact,
                ):
                    yield json.dumps(_scrub(event, redact), ensure_ascii=False) + "\n"
            finally:
                _active_keys.reset(token)
        except Exception:
            log.warning("open-platform probe stream failed error_type=unexpected")
            yield json.dumps({"type": "error", "message": "探测失败"}, ensure_ascii=False) + "\n"
        finally:
            await client.aclose()

    return StreamingResponse(
        generate(),
        media_type="application/x-ndjson; charset=utf-8",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
