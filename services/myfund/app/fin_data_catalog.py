"""Generated fin-data inventory access, catalogue rendering, and path policy."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SERVICE_DIR = Path(__file__).resolve().parent.parent
CATALOG_PATH = SERVICE_DIR / "FIN_DATA_CATALOG.json"
CATALOG_MAX_BYTES = 2_048

_CACHE_LOCK = threading.RLock()
_CACHE: tuple[Path, int, dict[str, Any]] | None = None

_GROUP_ALIASES = {
    "stock": ("股票数据", "/stock/", "stock-", "a-share"),
    "quote": ("market_quotes",),
    "market": ("market_quotes",),
    "financial": ("financials",),
    "fina": ("financials",),
    "flow": ("capital_flows",),
    "capital": ("capital_flows",),
    "research": ("research_news",),
    "news": ("research_news",),
    "fund": ("公募基金", "funds_etf"),
    "etf": ("ETF专题", "funds_etf"),
    "funds_etf": ("funds_etf",),
    "index": ("指数专题",),
    "macro": ("宏观经济", "macro"),
    "bond": ("债券专题", "bond", "/cb/", "rate"),
    "fut": ("期货数据", "/fut/"),
    "opt": ("期权数据", "/opt/"),
    "hk": ("港股数据", "/hk/", "hk-"),
    "us": ("美股数据", "/us/", "us-"),
    "fx": ("外汇数据", "/fx/"),
    "spot": ("现货数据", "/spot/", "/sge/"),
    "raw": ("raw",),
}


def load_catalog(
    *, catalog_path: Path | None = None, force: bool = False
) -> dict[str, Any]:
    """Load the generated inventory with a cheap mtime cache."""
    global _CACHE
    path = (catalog_path or CATALOG_PATH).resolve()
    stat = path.stat()
    with _CACHE_LOCK:
        if (
            not force
            and _CACHE is not None
            and _CACHE[0] == path
            and _CACHE[1] == stat.st_mtime_ns
        ):
            return _CACHE[2]
        payload = json.loads(path.read_text(encoding="utf-8"))
        counts = payload.get("counts") if isinstance(payload, dict) else None
        paths = payload.get("paths") if isinstance(payload, dict) else None
        if not isinstance(counts, dict) or not isinstance(paths, dict):
            raise TypeError("FIN_DATA_CATALOG.json 缺少 counts/paths")
        if (
            payload.get("schema_version") != 2
            or counts.get("tushare_calls") != 243
            or counts.get("tushare_paths") != 247
            or counts.get("queryable_get_paths") != len(paths)
            or counts.get("queryable_get_paths")
            != len(payload.get("query_endpoints") or [])
        ):
            raise ValueError("FIN_DATA_CATALOG.json 覆盖口径不是 243/247")
        _CACHE = (path, stat.st_mtime_ns, payload)
        return payload


def _compact_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _json_size(payload: Mapping[str, Any]) -> int:
    return len(_compact_json(payload).encode("utf-8"))


def _match_group(
    entry: Mapping[str, Any], catalog: Mapping[str, Any], group: str
) -> bool:
    raw = group.strip().casefold()
    if not raw:
        return True
    wanted = _GROUP_ALIASES.get(raw, (raw,))
    category = str(entry.get("category") or "")
    category_root = str(entry.get("category_root") or "")
    if any(token.casefold() in category.casefold() for token in wanted):
        return True
    if any(token.casefold() == category_root.casefold() for token in wanted):
        return True
    route = str(entry.get("path") or "")
    groups = [str(value).casefold() for value in entry.get("automation_groups") or []]
    if "raw" in wanted and bool(entry.get("is_raw")):
        return True
    if any(token.casefold() in groups for token in wanted):
        return True
    return any(token.casefold() in route.casefold() for token in wanted)


def _match_keyword(entry: Mapping[str, Any], keyword: str) -> bool:
    raw = keyword.strip().casefold()
    if not raw:
        return True
    fields = [
        *(entry.get("call_names") or []),
        entry.get("title"),
        entry.get("category"),
        entry.get("path"),
        *(entry.get("automation_groups") or []),
    ]
    return any(raw in str(field or "").casefold() for field in fields)


def _endpoint_line(entry: Mapping[str, Any]) -> str:
    calls = ",".join(f"pro.{name}" for name in entry.get("call_names") or [])
    prefix = f"{calls} — " if calls else ""
    flags: list[str] = []
    if entry.get("is_raw"):
        flags.append("raw")
    if entry.get("is_template"):
        flags.append("模板-替换花括号段")
    suffix = f" [{'|'.join(flags)}]" if flags else ""
    return (
        f"{prefix}{entry.get('title')} | {entry.get('category')} | "
        f"GET {entry.get('path')}{suffix}"
    )


def catalog_payload(
    *,
    group: str = "",
    keyword: str = "",
    catalog_path: Path | None = None,
    max_bytes: int = CATALOG_MAX_BYTES,
) -> dict[str, Any]:
    """Return overview or filtered details while keeping the serialized result <=2KB."""
    catalog = load_catalog(catalog_path=catalog_path)
    counts = catalog["counts"]
    group = str(group or "").strip()
    keyword = str(keyword or "").strip()
    if not group and not keyword:
        query_group_counts: dict[str, int] = {}
        for record in catalog["paths"].values():
            for name in record.get("automation_groups") or []:
                key = str(name)
                query_group_counts[key] = query_group_counts.get(key, 0) + 1
        payload = {
            "ok": True,
            "mode": "overview",
            "version": catalog["inventory_hash"],
            "generated_at": catalog["generated_at"],
            "coverage": {
                "tushare_calls": counts["tushare_calls"],
                "business_paths": counts["tushare_business_paths"],
                "diagnostic_paths": counts["tushare_diagnostic_paths"],
                "paths": counts["tushare_paths"],
                "raw": counts["raw_paths"],
                "raw_get": counts["raw_get_paths"],
                "raw_post_denied": counts["raw_post_paths"],
                "queryable_get": counts["queryable_get_paths"],
                "queryable_templates": counts["queryable_template_paths"],
                "query_excluded": counts["query_excluded_paths"],
            },
            "runtime": {
                "tushare_paths": counts["runtime_tushare_paths"],
                "raw": counts["runtime_raw_paths"],
                "stale": counts["runtime_tushare_paths"] != counts["tushare_paths"],
            },
            "categories": [
                {"name": item["name"], "count": item["count"]}
                for item in catalog["categories"]
            ],
            "query_groups": [
                {"name": name, "count": count}
                for name, count in sorted(query_group_counts.items())
            ],
            "usage": "优先专用工具；按 categories/query_groups 传 group，或传 keyword 缩小结果，再把目录中的 GET path 交给 fin_data_query。",
        }
        if _json_size(payload) > max_bytes:
            raise ValueError("fin-data 顶层目录超过 2KB 预算")
        return payload

    entries = [
        entry
        for entry in catalog.get("query_endpoints") or []
        if _match_group(entry, catalog, group) and _match_keyword(entry, keyword)
    ]
    base: dict[str, Any] = {
        "ok": True,
        "mode": "detail",
        "version": catalog["inventory_hash"],
        "group": group or None,
        "keyword": keyword or None,
        "matched": len(entries),
        "items": [],
    }
    for entry in entries:
        line = _endpoint_line(entry)
        candidate = {**base, "items": [*base["items"], line]}
        candidate.pop("truncated", None)
        candidate.pop("hint", None)
        remaining = len(entries) - len(candidate["items"])
        if remaining:
            candidate["truncated"] = remaining
        if _json_size(candidate) > max_bytes:
            break
        base = candidate
    omitted = len(entries) - len(base["items"])
    if omitted:
        base["truncated"] = omitted
        base["hint"] = "结果受 2KB 上限截断，请缩小 group 或增加 keyword。"
        while base["items"] and _json_size(base) > max_bytes:
            base["items"].pop()
            base["truncated"] += 1
    if _json_size(base) > max_bytes:
        raise ValueError("fin-data 目录元数据超过 2KB 预算")
    return base


def catalog_text(
    *, group: str = "", keyword: str = "", catalog_path: Path | None = None
) -> str:
    return _compact_json(
        catalog_payload(group=group, keyword=keyword, catalog_path=catalog_path)
    )


_TEMPLATE_SEGMENT = re.compile(r"^\{([a-z][a-z0-9_]*)\}$")
_SAFE_SLUG = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,127})$")
_SAFE_CODE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,31})$")
_INTEGER_PARAMETERS = frozenset(
    {"run_id", "task_id", "job_id", "log_id", "leader_id", "position_id"}
)
_CODE_PARAMETERS = frozenset({"code", "stock_code", "symbol", "ts_code"})


def _valid_template_value(name: str, value: str) -> bool:
    if not value or value in {".", ".."} or ".." in value:
        return False
    if name in _INTEGER_PARAMETERS or name.endswith("_id"):
        return bool(re.fullmatch(r"[0-9]{1,20}", value))
    if name in _CODE_PARAMETERS or name.endswith("_code"):
        return bool(_SAFE_CODE.fullmatch(value))
    return bool(_SAFE_SLUG.fullmatch(value))


def _template_match(template: str, concrete: str) -> tuple[bool, bool]:
    """Return (literal shape matched, all parameter values valid)."""
    template_parts = template.strip("/").split("/")
    concrete_parts = concrete.strip("/").split("/")
    if len(template_parts) != len(concrete_parts):
        return False, False
    has_parameter = False
    parameters_valid = True
    for expected, actual in zip(template_parts, concrete_parts, strict=True):
        match = _TEMPLATE_SEGMENT.fullmatch(expected)
        if match:
            has_parameter = True
            if not _valid_template_value(match.group(1), actual):
                parameters_valid = False
        elif expected != actual:
            return False, False
    return has_parameter, has_parameter and parameters_valid


def endpoint_record(
    path: str, *, catalog_path: Path | None = None
) -> dict[str, Any] | None:
    catalog = load_catalog(catalog_path=catalog_path)
    if "{" in path or "}" in path:
        return None
    record = catalog["paths"].get(path)
    if isinstance(record, dict):
        return dict(record)
    for template, candidate in catalog["paths"].items():
        if "{" not in template or not isinstance(candidate, dict):
            continue
        shape_matches, valid = _template_match(template, path)
        if shape_matches and valid:
            return {**candidate, "path_template": template}
    return None


def _invalid_template_parameter(path: str, catalog: Mapping[str, Any]) -> bool:
    for template in catalog.get("paths") or {}:
        if "{" not in template:
            continue
        shape_matches, valid = _template_match(str(template), path)
        if shape_matches and not valid:
            return True
    return False


def endpoint_policy_error(
    path: str,
    *,
    automation_role: str = "",
    automation_tool_groups: Mapping[str, Any] | None = None,
    catalog_path: Path | None = None,
) -> dict[str, Any] | None:
    """Validate OpenAPI membership, read-only method, and automation switches."""
    if "{" in path or "}" in path:
        return {
            "ok": False,
            "error": "fin_data_path_template_unresolved",
            "status": 400,
            "message": "模板路径必须先把花括号参数替换为具体值",
            "hint": "从 fin_data_catalog 读取模板并按参数类型替换；不可原样传入 {code}/{run_id}。",
        }
    catalog = load_catalog(catalog_path=catalog_path)
    record = endpoint_record(path, catalog_path=catalog_path)
    if record is None:
        if _invalid_template_parameter(path, catalog):
            return {
                "ok": False,
                "error": "fin_data_path_parameter_invalid",
                "status": 400,
                "message": "模板路径参数格式非法",
                "hint": "code 仅限字母数字、点和连字符；各类 *_id 仅限数字。",
            }
        return {
            "ok": False,
            "error": "fin_data_endpoint_not_found",
            "status": 404,
            "message": "path 不在本地 OpenAPI 成员索引中",
            "hint": "先调用 fin_data_catalog 按 group/keyword 查找有效路径；不要重复猜测。",
        }
    methods = [str(method).lower() for method in record.get("methods") or []]
    if "get" not in methods:
        return {
            "ok": False,
            "error": "fin_data_read_only_denied",
            "status": 405,
            "message": "该端点不是只读 GET，普通对话与自动化均不可调用",
            "methods": methods,
            "hint": "仅可使用 fin_data_catalog 列出的 GET 端点。",
        }
    role = str(automation_role or "").strip().lower()
    if role not in {"automation_child", "executor"}:
        return None
    required = ["general_data_web", *(record.get("automation_groups") or [])]
    required = list(dict.fromkeys(str(name) for name in required))
    if not isinstance(automation_tool_groups, Mapping):
        return {
            "ok": False,
            "error": "fin_data_automation_config_missing",
            "status": 403,
            "message": "自动化查询缺少可信的工具组配置，已按 fail-closed 拒绝",
            "required_groups": required,
            "hint": "由运行时重新绑定完整 automation_config 后再试。",
        }
    invalid = [
        name
        for name in required
        if name not in automation_tool_groups
        or not isinstance(automation_tool_groups.get(name), bool)
    ]
    if invalid:
        return {
            "ok": False,
            "error": "fin_data_automation_config_invalid",
            "status": 403,
            "message": "自动化工具组配置缺项或类型错误，已按 fail-closed 拒绝",
            "invalid_groups": invalid,
            "required_groups": required,
            "hint": "修复管理员 automation_config 后再试。",
        }
    disabled = [name for name in required if not automation_tool_groups[name]]
    if disabled:
        return {
            "ok": False,
            "error": "fin_data_automation_group_disabled",
            "status": 403,
            "message": "自动化开关禁止通过通用查询访问该端点分类",
            "disabled_groups": disabled,
            "required_groups": required,
            "hint": "启用对应管理员工具组，或使用当前已允许分类的数据源。",
        }
    return None


def structured_error_text(payload: Mapping[str, Any]) -> str:
    return _compact_json(payload)
