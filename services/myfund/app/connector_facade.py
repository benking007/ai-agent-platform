# -*- coding: utf-8 -*-
"""钉钉与 Google 的平台侧工具。

钉钉没有公开的单一 HTTP MCP（官方包是 stdio）。这里只调用开放平台文档里的接口：

- 身份：GET /v1.0/contact/users/me
- 日历：GET /v1.0/calendar/users/{unionId}/calendars
- 日程：GET /v1.0/calendar/users/{unionId}/calendars/primary/events
- 待办：POST /v1.0/todo/users/{unionId}/org/tasks/query
- 文档块：GET /v1.0/doc/suites/documents/{docKey}/blocks
- AI 表格读：POST /v1.0/notable/bases/{baseId}/sheets/{sheet}/records/list
- AI 表格追加：POST .../records ，仅名称包含「测试」的数据表

Google 官方 MCP 优先。MCP 不可用时，Drive / Sheets 走公开 REST。
追加一行只允许标题包含「测试」的表格。不提供发信、分享或删除。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from .connector_oauth import (
    ConnectorError,
    dingtalk_app_token,
    http_request,
)

DING_HOST = "api.dingtalk.com"
GOOGLE_HOSTS = frozenset({"www.googleapis.com", "sheets.googleapis.com"})
CN_TZ = timezone(timedelta(hours=8))
_ID_RE_MAX = 128

GOOGLE_READ = {
    "google": frozenset(
        {
            "search_files",
            "read_file_content",
            "get_file_metadata",
            "list_recent_files",
            "download_file_content",
        }
    ),
    "gsheets": frozenset({"get_values", "get_spreadsheet"}),
}
_WRITE_HINTS = (
    "create",
    "copy",
    "delete",
    "trash",
    "update",
    "write",
    "insert",
    "share",
    "permission",
    "upload",
    "move",
    "rename",
    "append",
    "send",
    "invite",
)
_READ_HINTS = ("search", "read", "get", "list", "download", "export", "find")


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


def tool_defs(slug: str) -> list[dict]:
    if slug == "dingtalk":
        return [
            _tool(
                "list_calendars",
                "只读。列出当前授权用户的钉钉日历，不会创建或修改日程。",
                {},
                [],
            ),
            _tool(
                "list_events",
                "只读。列出主日历上的日程标题和时间。不会发邀请。",
                {
                    "time_min": {"type": "string", "description": "ISO-8601，可空"},
                    "time_max": {"type": "string", "description": "ISO-8601，可空"},
                },
                [],
            ),
            _tool(
                "list_todos",
                "只读。列出未完成或已完成的待办标题。不会新建待办，也不会发消息。",
                {"done": {"type": "boolean", "description": "true 表示已完成，默认 false"}},
                [],
            ),
        ]
    if slug == "dingdoc":
        return [
            _tool(
                "read_doc",
                "只读。按 docKey 或文档链接里的 dentryUuid 读取文档块文本。不会改文档。",
                {
                    "doc_key": {"type": "string"},
                    "end_index": {"type": "integer", "description": "最多读到第几个块，默认 10"},
                },
                ["doc_key"],
            )
        ]
    if slug == "dingtable":
        return [
            _tool(
                "list_records",
                "只读。列出钉钉 AI 表格里的记录。",
                {
                    "base_id": {"type": "string"},
                    "sheet": {"type": "string", "description": "数据表 ID 或名称"},
                    "max_results": {"type": "integer"},
                },
                ["base_id", "sheet"],
            ),
            _tool(
                "append_test_row",
                "向名称包含「测试」的数据表追加一行。其它表会拒绝。不会发消息。",
                {
                    "base_id": {"type": "string"},
                    "sheet": {"type": "string"},
                    "fields": {"type": "object", "description": "字段名到文本或数字"},
                },
                ["base_id", "sheet", "fields"],
            ),
        ]
    if slug == "google":
        return [
            _tool(
                "search_files",
                "只读。按文件名在 Google Drive 里查找。",
                {"name": {"type": "string"}},
                ["name"],
            ),
            _tool(
                "read_file_content",
                "只读。读取指定文件的文本。Google 文档会导出成纯文本。",
                {"file_id": {"type": "string"}},
                ["file_id"],
            ),
            _tool(
                "get_file_metadata",
                "只读。查看文件名、类型和修改时间。",
                {"file_id": {"type": "string"}},
                ["file_id"],
            ),
            _tool(
                "list_recent_files",
                "只读。列出最近修改的文件。",
                {},
                [],
            ),
        ]
    if slug == "gsheets":
        return [
            _tool(
                "get_spreadsheet",
                "只读。查看表格标题和工作表名称。",
                {"spreadsheet_id": {"type": "string"}},
                ["spreadsheet_id"],
            ),
            _tool(
                "get_values",
                "只读。读取一个 A1 范围。",
                {
                    "spreadsheet_id": {"type": "string"},
                    "range": {"type": "string"},
                },
                ["spreadsheet_id", "range"],
            ),
            _tool(
                "append_test_row",
                "向标题包含「测试」的 Google 表格追加一行。其它表格会拒绝。",
                {
                    "spreadsheet_id": {"type": "string"},
                    "range": {"type": "string", "description": "例如 测试表!A1"},
                    "values": {"type": "array", "items": {"type": "string"}},
                },
                ["spreadsheet_id", "values"],
            ),
        ]
    return []


def mcp_extras(slug: str) -> list[dict]:
    """官方 MCP 已连通时，只额外挂上受限制的追加工具。"""

    if slug != "gsheets":
        return []
    return [item for item in tool_defs(slug) if item["name"] == "append_test_row"]


def google_tool_allowed(slug: str, remote: str, tool: dict | None = None) -> bool:
    if slug not in {"google", "gsheets"}:
        return True
    if isinstance(tool, dict) and tool.get("local"):
        return True
    name = (remote or "").strip()
    low = name.lower()
    if any(hint in low for hint in _WRITE_HINTS):
        return False
    if name in GOOGLE_READ.get(slug, frozenset()):
        return True
    return any(hint in low for hint in _READ_HINTS)


def probe_identity(cred: dict) -> dict:
    updated = dict(cred)
    updated["union_id"] = _users_me(str(cred.get("access_token") or ""))
    updated["mode"] = "facade"
    return updated


def probe_office(cred: dict) -> dict:
    updated = probe_identity(cred)
    if _calendar_ok(updated) or _todo_ok(updated):
        return updated
    raise ConnectorError(
        "钉钉身份已确认，但日程和待办都读不到。请在开放平台开通 "
        "Calendar.Event.Read 或 Todo.Todo.Read 后重新授权。",
        status_code=502,
    )


def probe_google_rest(cred: dict) -> None:
    status, _data, _text = http_request(
        "GET",
        "https://www.googleapis.com/drive/v3/about?fields=user",
        headers=_google_headers(str(cred.get("access_token") or "")),
        secrets=_token_secrets(cred),
    )
    if status != 200:
        raise ConnectorError(
            "Google 云端硬盘没有接受这次授权。请确认已启用 Drive API，并重新授权。",
            status_code=502,
        )


def invoke(slug: str, name: str, arguments: dict | None, cred: dict) -> str:
    args = arguments if isinstance(arguments, dict) else {}
    if slug == "dingtalk":
        return _ding_office(name, args, cred)
    if slug == "dingdoc":
        return _ding_doc(name, args, cred)
    if slug == "dingtable":
        return _ding_table(name, args, cred)
    if slug == "google":
        return _drive(name, args, cred)
    if slug == "gsheets":
        return _sheets(name, args, cred)
    raise ConnectorError("这个工具不能调用", status_code=400)


def _ding_office(name: str, args: dict, cred: dict) -> str:
    union = _union(cred)
    token = str(cred.get("access_token") or "")
    if name == "list_calendars":
        status, data, _text = _ding(
            "GET",
            f"/v1.0/calendar/users/{quote(union, safe='')}/calendars",
            token=token,
            user=True,
        )
        _raise_ding(status)
        rows = _calendars(data)
        lines = [
            f"{item.get('summary') or '未命名'} id={item.get('id') or ''} type={item.get('type') or ''}"
            for item in rows[:20]
        ]
        return "\n".join(lines) or "没有日历。"
    if name == "list_events":
        start, end = _window(args.get("time_min"), args.get("time_max"))
        query = urlencode(
            {
                "timeMin": start,
                "timeMax": end,
                "maxResults": "20",
                "showDeleted": "false",
            }
        )
        status, data, _text = _ding(
            "GET",
            f"/v1.0/calendar/users/{quote(union, safe='')}/calendars/primary/events?{query}",
            token=token,
            user=True,
        )
        _raise_ding(status)
        events = data.get("events") if isinstance(data, dict) else None
        if not isinstance(events, list):
            events = []
        lines = []
        for item in events[:20]:
            if not isinstance(item, dict):
                continue
            begin = item.get("start") if isinstance(item.get("start"), dict) else {}
            when = begin.get("dateTime") or begin.get("date") or ""
            lines.append(f"{item.get('summary') or '未命名'} {when}")
        return "\n".join(lines) or "这段时间没有日程。"
    if name == "list_todos":
        done = bool(args.get("done"))
        status, data, _text = _ding(
            "POST",
            f"/v1.0/todo/users/{quote(union, safe='')}/org/tasks/query",
            token=dingtalk_app_token(),
            user=False,
            json_body={"isDone": done},
        )
        _raise_ding(status)
        cards = data.get("todoCards") if isinstance(data, dict) else None
        if not isinstance(cards, list):
            cards = []
        lines = []
        for item in cards[:20]:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"{item.get('subject') or '未命名'} done={bool(item.get('isDone'))} due={item.get('dueTime') or ''}"
            )
        return "\n".join(lines) or "没有待办。"
    raise ConnectorError("这个工具不能调用", status_code=400)


def _ding_doc(name: str, args: dict, cred: dict) -> str:
    if name != "read_doc":
        raise ConnectorError("这个工具不能调用", status_code=400)
    doc_key = _seg(args.get("doc_key"), "文档 ID")
    try:
        end_index = int(args.get("end_index") or 10)
    except (TypeError, ValueError):
        end_index = 10
    end_index = max(1, min(end_index, 20))
    query = urlencode({"operatorId": _union(cred), "startIndex": "0", "endIndex": str(end_index)})
    status, data, _text = _ding(
        "GET",
        f"/v1.0/doc/suites/documents/{quote(doc_key, safe='')}/blocks?{query}",
        token=dingtalk_app_token(),
        user=False,
    )
    _raise_ding(status)
    texts: list[str] = []
    _collect_text(data, texts)
    body = "\n".join(texts[:40]).strip()
    return body[:4000] or "文档没有可读文本。"


def _ding_table(name: str, args: dict, cred: dict) -> str:
    base_id = _seg(args.get("base_id"), "表格 ID")
    sheet = _seg(args.get("sheet"), "数据表")
    union = _union(cred)
    if name == "list_records":
        try:
            limit = int(args.get("max_results") or 20)
        except (TypeError, ValueError):
            limit = 20
        limit = max(1, min(limit, 20))
        status, data, _text = _ding(
            "POST",
            f"/v1.0/notable/bases/{quote(base_id, safe='')}/sheets/{quote(sheet, safe='')}/records/list?operatorId={quote(union, safe='')}",
            token=dingtalk_app_token(),
            user=False,
            json_body={"maxResults": limit},
        )
        _raise_ding(status)
        records = data.get("records") if isinstance(data, dict) else None
        if not isinstance(records, list):
            records = []
        brief = []
        for item in records[:limit]:
            if not isinstance(item, dict):
                continue
            brief.append({"id": item.get("id"), "fields": item.get("fields") or {}})
        return json.dumps(brief, ensure_ascii=False)[:4000] or "没有记录。"
    if name == "append_test_row":
        if not _ding_sheet_is_test(base_id, sheet, union):
            raise ConnectorError("只允许向名称包含「测试」的数据表追加一行。", status_code=400)
        fields = _flat_fields(args.get("fields"))
        status, data, _text = _ding(
            "POST",
            f"/v1.0/notable/bases/{quote(base_id, safe='')}/sheets/{quote(sheet, safe='')}/records?operatorId={quote(union, safe='')}",
            token=dingtalk_app_token(),
            user=False,
            json_body={"records": [{"fields": fields}]},
        )
        _raise_ding(status)
        record_id = ""
        values = data.get("value") if isinstance(data, dict) else None
        if isinstance(values, list) and values and isinstance(values[0], dict):
            record_id = str(values[0].get("id") or "")
        return f"已向测试表追加一行。{record_id}".strip()
    raise ConnectorError("这个工具不能调用", status_code=400)


def _drive(name: str, args: dict, cred: dict) -> str:
    token = str(cred.get("access_token") or "")
    if name == "search_files":
        title = _safe_name(args.get("name") or args.get("query"))
        query = urlencode(
            {
                "q": f"name contains '{title}' and trashed = false",
                "pageSize": "10",
                "fields": "files(id,name,mimeType,modifiedTime,webViewLink)",
            }
        )
        status, data, _text = _google(
            "GET",
            f"https://www.googleapis.com/drive/v3/files?{query}",
            token,
            cred,
        )
        _raise_google(status)
        return _files_text(data)
    if name == "list_recent_files":
        query = urlencode(
            {
                "orderBy": "modifiedTime desc",
                "pageSize": "10",
                "q": "trashed = false",
                "fields": "files(id,name,mimeType,modifiedTime,webViewLink)",
            }
        )
        status, data, _text = _google(
            "GET",
            f"https://www.googleapis.com/drive/v3/files?{query}",
            token,
            cred,
        )
        _raise_google(status)
        return _files_text(data)
    if name == "get_file_metadata":
        file_id = _google_id(args.get("file_id"), "文件 ID")
        status, data, _text = _google(
            "GET",
            "https://www.googleapis.com/drive/v3/files/"
            f"{quote(file_id, safe='')}?fields=id,name,mimeType,modifiedTime,webViewLink",
            token,
            cred,
        )
        _raise_google(status)
        return _files_text({"files": [data or {}]})
    if name == "read_file_content":
        file_id = _google_id(args.get("file_id"), "文件 ID")
        status, meta, _text = _google(
            "GET",
            "https://www.googleapis.com/drive/v3/files/"
            f"{quote(file_id, safe='')}?fields=id,name,mimeType,modifiedTime,webViewLink",
            token,
            cred,
        )
        _raise_google(status)
        mime = str((meta or {}).get("mimeType") or "")
        if mime.startswith("application/vnd.google-apps."):
            export = urlencode({"mimeType": "text/plain"})
            status, _data, text = _google(
                "GET",
                f"https://www.googleapis.com/drive/v3/files/{quote(file_id, safe='')}/export?{export}",
                token,
                cred,
                raw_ok=True,
            )
            _raise_google(status)
            body = text
        elif mime.startswith("text/"):
            status, _data, text = _google(
                "GET",
                f"https://www.googleapis.com/drive/v3/files/{quote(file_id, safe='')}?alt=media",
                token,
                cred,
                raw_ok=True,
            )
            _raise_google(status)
            body = text
        else:
            raise ConnectorError("这个文件不能直接读成文本，请换一个文档。", status_code=400)
        header = _files_text({"files": [meta or {}]})
        return f"{header}\n{body[:4000]}".strip()
    raise ConnectorError("这个工具不能调用", status_code=400)


def _sheets(name: str, args: dict, cred: dict) -> str:
    token = str(cred.get("access_token") or "")
    spreadsheet_id = _google_id(args.get("spreadsheet_id"), "表格 ID")
    if name == "get_spreadsheet":
        status, data, _text = _google(
            "GET",
            "https://sheets.googleapis.com/v4/spreadsheets/"
            f"{quote(spreadsheet_id, safe='')}?fields=properties.title,sheets.properties.title",
            token,
            cred,
        )
        _raise_google(status)
        return _sheet_titles(data)
    if name == "get_values":
        cell_range = _a1(args.get("range"))
        status, data, _text = _google(
            "GET",
            "https://sheets.googleapis.com/v4/spreadsheets/"
            f"{quote(spreadsheet_id, safe='')}/values/{quote(cell_range, safe='')}",
            token,
            cred,
        )
        _raise_google(status)
        values = (data or {}).get("values") if isinstance(data, dict) else None
        return json.dumps(values or [], ensure_ascii=False)[:4000]
    if name == "append_test_row":
        cell_range = _a1(args.get("range") or "A1")
        meta_status, meta, _text = _google(
            "GET",
            "https://sheets.googleapis.com/v4/spreadsheets/"
            f"{quote(spreadsheet_id, safe='')}?fields=properties.title,sheets.properties.title",
            token,
            cred,
        )
        _raise_google(meta_status)
        if not _google_sheet_is_test(meta, cell_range):
            raise ConnectorError("只允许向名称包含「测试」的表格追加一行。", status_code=400)
        row = _row_values(args.get("values"))
        query = urlencode({"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"})
        status, data, _text = _google(
            "POST",
            "https://sheets.googleapis.com/v4/spreadsheets/"
            f"{quote(spreadsheet_id, safe='')}/values/{quote(cell_range, safe='')}:append?{query}",
            token,
            cred,
            json_body={"values": [row]},
        )
        _raise_google(status)
        updated = ""
        if isinstance(data, dict):
            updates = data.get("updates") if isinstance(data.get("updates"), dict) else {}
            updated = str(updates.get("updatedRange") or data.get("tableRange") or "")
        return f"已向测试表追加一行。{updated}".strip()
    raise ConnectorError("这个工具不能调用", status_code=400)


def _users_me(token: str) -> str:
    status, data, _text = _ding("GET", "/v1.0/contact/users/me", token=token, user=True)
    union = ""
    if isinstance(data, dict):
        union = str(data.get("unionId") or data.get("unionid") or "")
    if status != 200 or not union:
        raise ConnectorError(
            "钉钉没有确认用户身份。请确认应用已开通通讯录个人信息权限后重新授权。",
            status_code=502,
        )
    return union


def _calendar_ok(cred: dict) -> bool:
    union = str(cred.get("union_id") or "")
    status, _data, _text = _ding(
        "GET",
        f"/v1.0/calendar/users/{quote(union, safe='')}/calendars",
        token=str(cred.get("access_token") or ""),
        user=True,
    )
    return status == 200


def _todo_ok(cred: dict) -> bool:
    try:
        token = dingtalk_app_token()
    except ConnectorError:
        return False
    union = str(cred.get("union_id") or "")
    status, _data, _text = _ding(
        "POST",
        f"/v1.0/todo/users/{quote(union, safe='')}/org/tasks/query",
        token=token,
        user=False,
        json_body={"isDone": False},
    )
    return status == 200


def _ding_sheet_is_test(base_id: str, sheet: str, union: str) -> bool:
    if "测试" in sheet:
        return True
    status, data, _text = _ding(
        "GET",
        f"/v1.0/notable/bases/{quote(base_id, safe='')}/sheets?operatorId={quote(union, safe='')}",
        token=dingtalk_app_token(),
        user=False,
    )
    if status != 200 or not isinstance(data, dict):
        return False
    rows = data.get("value") or data.get("sheets") or []
    if not isinstance(rows, list):
        return False
    for item in rows:
        if not isinstance(item, dict):
            continue
        if str(item.get("id") or "") == sheet or str(item.get("name") or "") == sheet:
            return "测试" in str(item.get("name") or "")
    return False


def _ding(method: str, path: str, *, token: str, user: bool, json_body: dict | None = None):
    url = f"https://{DING_HOST}{path}"
    _https(url, {DING_HOST})
    header = "x-acs-dingtalk-access-token"
    return http_request(
        method,
        url,
        headers={header: token},
        json_body=json_body,
        secrets=[token],
    )


def _google(method, url, token, cred, json_body=None, raw_ok=False):
    _https(url, GOOGLE_HOSTS)
    status, data, text = http_request(
        method,
        url,
        headers=_google_headers(token),
        json_body=json_body,
        secrets=_token_secrets(cred),
    )
    if raw_ok and data is None:
        return status, data, text
    return status, data, text


def _google_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _token_secrets(cred: dict) -> list[str]:
    return [str(cred.get("access_token") or ""), str(cred.get("refresh_token") or "")]


def _https(url: str, hosts: set[str] | frozenset[str]) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in hosts:
        raise ConnectorError("上游地址无效", status_code=502)


def _raise_ding(status: int) -> None:
    if status == 200:
        return
    if status == 403:
        raise ConnectorError("没有权限。请让管理员在钉钉开放平台开通对应接口权限。", status_code=502)
    if status == 404:
        raise ConnectorError("没有找到对应的钉钉资源。", status_code=502)
    raise ConnectorError("钉钉接口暂时不可用，请稍后再试。", status_code=502)


def _raise_google(status: int) -> None:
    if status == 200:
        return
    if status in {401, 403}:
        raise ConnectorError("Google 拒绝了这次访问，请重新授权或检查权限。", status_code=502)
    if status == 404:
        raise ConnectorError("没有找到这个文件或表格。", status_code=404)
    raise ConnectorError("Google 接口暂时不可用，请稍后再试。", status_code=502)


def _union(cred: dict) -> str:
    union = str(cred.get("union_id") or "").strip()
    if not union:
        raise ConnectorError("连接里没有钉钉用户身份，请重新授权。", status_code=400)
    return union


def _calendars(data: dict | None) -> list:
    if not isinstance(data, dict):
        return []
    rows = data.get("calendars")
    if isinstance(rows, list):
        return [item for item in rows if isinstance(item, dict)]
    nested = data.get("response")
    if isinstance(nested, dict) and isinstance(nested.get("calendars"), list):
        return [item for item in nested["calendars"] if isinstance(item, dict)]
    return []


def _window(time_min: Any, time_max: Any) -> tuple[str, str]:
    start = _iso(time_min)
    end = _iso(time_max)
    now = datetime.now(CN_TZ)
    if not start:
        start = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    if not end:
        end = (now + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    return start, end


def _iso(value: Any) -> str:
    text = str(value or "").strip()
    if len(text) < 20 or len(text) > 40:
        return ""
    if "T" not in text:
        return ""
    return text


def _seg(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > _ID_RE_MAX or any(ch in text for ch in "/\\?&#"):
        raise ConnectorError(f"{label}格式不正确。", status_code=400)
    return text


def _google_id(value: Any, label: str) -> str:
    text = _seg(value, label)
    if any(ord(ch) > 127 for ch in text):
        raise ConnectorError(f"{label}格式不正确。", status_code=400)
    return text


def _safe_name(value: Any) -> str:
    text = str(value or "").strip().replace("'", "")
    cleaned = "".join(
        ch for ch in text if ch.isalnum() or ch in " ._-" or "\u4e00" <= ch <= "\u9fff"
    ).strip()[:80]
    if not cleaned:
        raise ConnectorError("请提供要查找的文件名。", status_code=400)
    return cleaned


def _a1(value: Any) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 80 or any(ch in text for ch in " ?&"):
        raise ConnectorError("范围格式不正确。", status_code=400)
    return text


def _flat_fields(value: Any) -> dict[str, Any]:
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            value = parsed
    if not isinstance(value, dict) or not value:
        raise ConnectorError("请提供要写入的字段。", status_code=400)
    out: dict[str, Any] = {}
    for key, item in list(value.items())[:12]:
        name = str(key).strip()
        if not name or name.lower() in {"token", "access_token", "secret", "password"}:
            continue
        if isinstance(item, bool) or isinstance(item, (int, float)) or isinstance(item, str):
            if isinstance(item, str) and len(item) > 200:
                item = item[:200]
            out[name[:40]] = item
    if not out:
        raise ConnectorError("请提供要写入的字段。", status_code=400)
    return out


def _row_values(value: Any) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                value = parsed
            else:
                value = [value]
        else:
            value = [value]
    if not isinstance(value, list) or not value:
        raise ConnectorError("请提供要追加的一行。", status_code=400)
    row = []
    for item in value[:12]:
        if isinstance(item, (dict, list)):
            continue
        row.append(str(item)[:200])
    if not row:
        raise ConnectorError("请提供要追加的一行。", status_code=400)
    return row


def _files_text(data: dict | None) -> str:
    files = (data or {}).get("files") if isinstance(data, dict) else None
    if isinstance(data, dict) and not files and data.get("id"):
        files = [data]
    if not isinstance(files, list) or not files:
        return "没有找到文件。"
    lines = []
    for item in files[:10]:
        if not isinstance(item, dict):
            continue
        lines.append(
            f"{item.get('name') or '未命名'} id={item.get('id') or ''} "
            f"{item.get('mimeType') or ''} {item.get('modifiedTime') or ''} {item.get('webViewLink') or ''}"
        )
    return "\n".join(lines) or "没有找到文件。"


def _sheet_titles(data: dict | None) -> str:
    if not isinstance(data, dict):
        return "没有表格信息。"
    title = str(((data.get("properties") or {}) if isinstance(data.get("properties"), dict) else {}).get("title") or "")
    names = []
    for sheet in data.get("sheets") or []:
        if not isinstance(sheet, dict):
            continue
        props = sheet.get("properties") if isinstance(sheet.get("properties"), dict) else {}
        names.append(str(props.get("title") or ""))
    body = "、".join(name for name in names if name)
    return f"{title}\n{body}".strip() or "没有表格信息。"


def _google_sheet_is_test(meta: dict | None, cell_range: str) -> bool:
    if not isinstance(meta, dict):
        return False
    props = meta.get("properties") if isinstance(meta.get("properties"), dict) else {}
    title = str(props.get("title") or "")
    target = cell_range.split("!", 1)[0] if "!" in cell_range else ""
    if target:
        return "测试" in target
    if "测试" in title:
        return True
    return False


def _collect_text(node: Any, out: list[str]) -> None:
    if len(out) >= 40:
        return
    if isinstance(node, dict):
        text = node.get("text")
        if isinstance(text, str) and text.strip():
            out.append(text.strip())
        for value in node.values():
            if isinstance(value, (dict, list)):
                _collect_text(value, out)
    elif isinstance(node, list):
        for item in node:
            _collect_text(item, out)
