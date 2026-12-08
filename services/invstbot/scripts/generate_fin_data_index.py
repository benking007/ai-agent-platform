#!/usr/bin/env python3
"""Generate myfund's compact fin-data prompt index and runtime catalogue.

The Tushare call inventory comes from the reviewed 243-row manifest.  Route
membership comes from the current fin-data Python sources (still declared on
``/api/v1/tushare``), while emitted catalog / index paths use the public
``/api/v1/findata`` prefix.  The cached OpenAPI document contributes the
existing non-Tushare surface.  This lets the generated catalogue describe
code that has not yet been loaded by the process on port 8000 without
treating that old process as authoritative.

The default inputs are frozen, reviewable files in ``scripts/`` so a clean
checkout can regenerate byte-stable outputs without a running fin-data service
or a workspace-external manifest.

Usage:
    .venv/bin/python scripts/generate_fin_data_index.py
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from app.findata_http import (  # noqa: E402
    FINDATA_API_PREFIX,
    TUSHARE_API_PREFIX,
    is_branded_fin_path,
    is_raw_fin_path,
    public_brand_path,
    rewrite_branded_text,
    rewrite_path_map,
)
REPO_ROOT = Path(__file__).resolve().parents[3]
FIN_DATA_DIR = REPO_ROOT / "services" / "fin_data"
DEFAULT_OPENAPI = SERVICE_DIR / "scripts" / "fin_data_openapi_baseline.json"
DEFAULT_CATALOG = SERVICE_DIR / "FIN_DATA_CATALOG.json"
DEFAULT_INDEX = SERVICE_DIR / "FIN_DATA_INDEX.md"
DEFAULT_MANIFEST = SERVICE_DIR / "scripts" / "fin_data_manifest.md"
CATALOG_RESPONSE_MAX_BYTES = 2_048
DATA_INDEX_SEARCH_MAX_ITEMS = 20
HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})
WRITE_CALLS = frozenset({"p_save", "p_delete"})
QUERY_AUTOMATION_GROUPS = frozenset(
    {
        "market_quotes",
        "financials",
        "capital_flows",
        "research_news",
        "funds_etf",
        "catalog_watchlist",
    }
)

# These surfaces are operational/configuration APIs rather than financial data
# queries.  A GET method alone is not enough to make them safe for generic agent
# access.
QUERY_DENIED_PREFIXES = (
    "/api/v1/admin/",
    "/api/v1/cron/",
    "/api/v1/jobs/",
    "/api/v1/quality/",
    "/api/v1/paper-trade/",
    "/api/v1/qieman/",
    "/api/v1/redk-short-wave/",
    "/api/v1/mirror/",
)
QUERY_DENIED_PATHS = frozenset(
    {
        "/api/v1/decision/run",
        "/api/v1/jobs",
        "/api/v1/us-backtest/run",
        "/api/v1/composite/onepage/prompt",
        "/api/v1/composite/onepage/llm-settings",
    }
)

# Manual supplements for constraints that OpenAPI/Query() cannot express
# (e.g. "at least one of these params"). Merged into key_parameters.description
# and, when needed, purpose. Keys starting with "_" are purpose-only notes.
PARAM_CONSTRAINT_OVERRIDES: dict[str, dict[str, str]] = {
    "/api/v1/realtime/conditions": {
        "strategy": (
            "与 q 至少提供一个，否则 400 query_is_empty；优先于 q 使用 strategy。"
        ),
        "q": ("与 strategy 至少提供一个，否则 400 query_is_empty；优先使用 strategy。"),
    },
    # OpenAPI 只说缓存刷新，未说明「查合法名 / 调 value 前先查目录」。
    f"{FINDATA_API_PREFIX}/factor/list": {
        "_purpose": (
            f"用于查询合法因子名；调 {FINDATA_API_PREFIX}/factor/value 前先查本目录。"
        ),
    },
}

# 来源：badcase 归因——月度宏观缺少至少其一参数（7 次）、黄金因子枚举
# 猜错（3 次）、黄金历史 days=1200 超限（1 次）。补齐上游未暴露的业务契约，
# 不改变 required 的单参数语义；description 同时供搜索详情和目录摘要使用。
_GOLD_FACTOR_ENUM = [
    "gold_etf_entry",
    "gold_smart_money",
    "gold_crowding",
    "gold_anchoring",
    "gold_sge_premium",
    "gold_gsr",
]
PARAM_CONSTRAINT_PATCHES: dict[str, dict[str, dict[str, Any]]] = {
    **{
        f"{FINDATA_API_PREFIX}/macro/{endpoint}": {
            name: {
                "description": "至少提供 m/start_m/end_m 之一（月份格式 YYYYMM）。",
                "example": "202604",
            }
            for name in ("m", "start_m", "end_m")
        }
        for endpoint in ("m", "pmi", "sf")
    },
}
# 2026-10-27：cn_pmi 上游 fields 只接受小写 pmi020101 族。紧凑目录只渲染 purpose，
# 必须把默认列名写进摘要，否则模型仍照旧文档请求 pmi010000 或大写 MONTH。
PARAM_CONSTRAINT_PATCHES[f"{FINDATA_API_PREFIX}/macro/pmi"] = {
    **PARAM_CONSTRAINT_PATCHES[f"{FINDATA_API_PREFIX}/macro/pmi"],
    "fields": {
        "description": (
            "指定字段，默认 month,pmi020101,pmi020301,pmi020202；"
            "旧名 pmi010000→pmi020101，pmi010400→pmi020301"
        ),
    },
}
# 上面的合并会把字典提前闭合；后续条目继续并进同一张补丁表。
PARAM_CONSTRAINT_PATCHES.update({
    # 来源：rate/us-trycr 等缺参调用触发上游 400；逐端点实测确认 13 条 any_of。
    # rate 本轮只补参数描述，保留既有 purpose 和 example。
    **{
        f"{FINDATA_API_PREFIX}/rate/{endpoint}": {
            name: {"description": "date / start_date / end_date 至少提供一个。"}
            for name in ("date", "start_date", "end_date")
        }
        for endpoint in (
            "guangzhou",
            "hibor",
            "libor",
            "lpr",
            "shibor",
            "shibor-quote",
            "us-tbr",
            "us-tltr",
            "us-trltr",
            "us-trycr",
            "us-tycr",
            "wenzhou",
        )
    },
    f"{FINDATA_API_PREFIX}/rate/yc-cb": {
        name: {
            "description": "ts_code / trade_date / start_date / end_date 至少提供一个。"
        }
        for name in ("ts_code", "trade_date", "start_date", "end_date")
    },
    "/api/v1/composite/gold-factors": {
        "factor": {
            "description": f"factor 合法值仅限：{' / '.join(_GOLD_FACTOR_ENUM)}。",
            "enum": _GOLD_FACTOR_ENUM,
        },
    },
    "/api/v1/composite/gold-extra-history": {
        "days": {"description": "days ≤365（天数上限 365）。"},
    },
    # 来源：生产 P1 badcase 归因。紧凑目录只渲染 purpose，不展示 key_parameters；
    # 这 5 个端点的缺参此前只在 OpenAPI 文案或运行时规则里，模型看不到。
    # required 单参：p_get.name、watchlist-calendar.codes、flow/top-list.trade_date。
    # any_of：daily-basic。one_of：industry-valuation（与运行时文案一致）。
    f"{FINDATA_API_PREFIX}/raw/p_get": {
        "name": {
            "description": "name 必填（自选组合名，不是通用取数）。",
            "required": True,
            "example": "我的自选",
        },
    },
    "/api/v1/composite/watchlist-calendar": {
        "codes": {
            "description": "必填参数 codes：逗号分隔、必带 .SH/.SZ/.BJ/.HK 后缀。",
            "required": True,
            "example": "000426.SZ,00700.HK",
        },
    },
    f"{FINDATA_API_PREFIX}/flow/top-list": {
        "trade_date": {
            "description": "trade_date 必填，格式 YYYYMMDD（如 20261009）。",
            "required": True,
        },
    },
    f"{FINDATA_API_PREFIX}/stock/daily-basic": {
        name: {
            "description": (
                "ts_code / trade_date / start_date / end_date 至少提供一个"
            ),
        }
        for name in ("ts_code", "trade_date", "start_date", "end_date")
    },
    "/api/v1/composite/industry-valuation": {
        name: {
            "description": "必须且只能提供 ind / keyword 之一。",
        }
        for name in ("ind", "keyword")
    },
})


def apply_param_constraint_patches(
    route: str, parameters: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """追加业务契约，保留既有参数字段；约束文本不随原描述一起截断。"""
    patches = PARAM_CONSTRAINT_PATCHES.get(route, {})
    updated = []
    for item in parameters:
        param = dict(item)
        patch = patches.get(str(param.get("name") or ""), {})
        for key, value in patch.items():
            if key == "description":
                desc = str(param.get(key) or "").strip()
                if value not in desc:
                    param[key] = f"{desc} {value}".strip()
            else:
                param[key] = list(value) if isinstance(value, list) else value
        updated.append(param)
    return updated


_GENERIC_USE_CASES = frozenset(
    {
        "市场行情",
        "财务数据",
        "资金流",
        "研报资讯",
        "基金ETF",
        "目录自选",
        "realtime",
        "sources",
        "composite",
        "tushare-etf",
        "decision_model",
    }
)
_PATH_CONVERTER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*):[^}]+\}")
_SKIP_SOURCE_PARTS = frozenset(
    {"tests", "__pycache__", ".venv", "venv", "node_modules"}
)

_ROW_RE = re.compile(r"^\|\s*(\d+)\s*\|")
_CALL_RE = re.compile(r"`pro\.([A-Za-z0-9_]+)")
_PATH_RE = re.compile(r"`?(GET|POST)\s+(/api/v1/[^`<\s]+)", re.IGNORECASE)

_SEMANTIC_TAG_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("moneyflow", "资金流"), ("资金流",)),
    (
        ("个股资金流", "/raw/moneyflow", "moneyflow_dc", "moneyflow_ths"),
        ("个股资金流",),
    ),
    (("top-list", "top_list", "龙虎榜每日"), ("龙虎榜",)),
    (("top-inst", "top_inst", "机构交易"), ("龙虎榜", "机构交易")),
    (("stk_surv", "机构调研"), ("机构调研",)),
    (("research", "report", "研报"), ("研报",)),
    (("announcement", "公告"), ("公告",)),
    (("holder", "股东", "持股"), ("股东数据",)),
    (("hsgt", "沪深港通"), ("北向资金", "沪深港通")),
    (("/hk/ggt/", "港股通"), ("南向资金", "港股通")),
    (("/etf/", "etf_", "etf专题"), ("ETF",)),
    (("/etf/daily", "etf日线"), ("ETF日线",)),
    (("/fina/", "财务指标", "利润表", "资产负债表", "现金流量表"), ("财务数据",)),
    (("margin", "两融", "融资融券"), ("融资融券",)),
    (("index", "指数"), ("指数数据",)),
    (("macro", "宏观"), ("宏观数据",)),
    (("bond", "债券", "可转债", "/cb/"), ("债券数据",)),
    (("fund", "基金"), ("基金数据",)),
    (("/hk/", "港股"), ("港股数据",)),
    (("/us/", "美股"), ("美股数据",)),
    (("daily", "日线", "日行情"), ("日线行情",)),
    (("realtime", "实时"), ("实时行情",)),
)

_PARAM_EXAMPLES: dict[str, Any] = {
    "code": "600519",
    "stock_code": "600519",
    "symbol": "600519",
    "trade_date": "20250102",
    "start_date": "20250101",
    "end_date": "20250131",
    "ann_date": "20250102",
    "date": "20250102",
    "freq": "D",
    "period": "daily",
    "exchange": "SSE",
    "market": "主板",
    "limit": 20,
    "offset": 0,
}


def _call_title(cell: str, call_name: str) -> str:
    """Extract the outer call title while preserving nested Chinese brackets."""
    marker = re.search(rf"`pro\.{re.escape(call_name)}`?", cell)
    start = cell.find("（", marker.end() if marker else 0)
    if start < 0:
        return call_name
    depth = 0
    for index, char in enumerate(cell[start:], start=start):
        if char in {"（", "("}:
            depth += 1
        elif char in {"）", ")"} and depth:
            depth -= 1
            if depth == 0:
                return cell[start + 1 : index].strip() or call_name
    # A few source rows historically mixed full-width and ASCII brackets.  The
    # final full-width bracket is still the authoritative outer delimiter.
    end = cell.rfind("）")
    if end > start:
        return cell[start + 1 : end].strip() or call_name
    return call_name


def _literal(node: ast.AST | None, default: Any = None) -> Any:
    if node is None:
        return default
    try:
        return ast.literal_eval(node)
    except (TypeError, ValueError):
        return default


def _normalize_route_path(path: str) -> str:
    """Strip FastAPI path converters so `{id:int}` matches OpenAPI `{id}`."""
    return _PATH_CONVERTER_RE.sub(r"{\1}", path)


def _join_route(prefix: str, route: str) -> str:
    full = f"{prefix.rstrip('/')}/{route.lstrip('/')}" if route else prefix
    if not full.startswith("/"):
        full = f"/{full}"
    return _normalize_route_path(full)


def _iter_python_sources(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(root.rglob("*.py")):
        if _SKIP_SOURCE_PARTS.intersection(path.parts):
            continue
        if path.name.startswith("test_"):
            continue
        files.append(path)
    return files


def _imported_modules(tree: ast.AST, file: Path) -> dict[str, Path]:
    """Map imported aliases to sibling/package module files."""
    mapping: dict[str, Path] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.level:
            continue
        base = file.parent
        for _ in range(node.level - 1):
            base = base.parent
        for alias in node.names:
            name = alias.asname or alias.name
            if node.module:
                target = base.joinpath(*node.module.split("."))
            else:
                target = base / alias.name
            if target.with_suffix(".py").is_file():
                mapping[name] = target.with_suffix(".py")
            elif (target / "__init__.py").is_file():
                mapping[name] = target / "__init__.py"
    return mapping


def _router_ref(node: ast.AST) -> tuple[str | None, str | None]:
    if isinstance(node, ast.Name):
        return None, node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return node.value.id, node.attr
    return None, None


def _decorator_deprecated(call: ast.Call) -> bool:
    for keyword in call.keywords:
        if keyword.arg == "deprecated" and _literal(keyword.value) is True:
            return True
    return False


def parse_manifest(path: Path) -> tuple[list[dict[str, Any]], str]:
    """Parse the authoritative Markdown table into deployable metadata."""
    text = path.read_text(encoding="utf-8")
    verified = ""
    match = re.search(r"生成/核验日期：([^（\n]+)", text)
    if match:
        verified = match.group(1).strip()
    entries: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not _ROW_RE.match(line):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 9:
            raise ValueError(f"manifest row has {len(cells)} cells: {line[:120]}")
        call_match = _CALL_RE.search(cells[3])
        if call_match is None:
            raise ValueError(f"manifest row lacks pro.* call name: {line[:120]}")
        endpoints = [
            {"method": method.lower(), "path": public_brand_path(route)}
            for method, route in _PATH_RE.findall(cells[4])
        ]
        if not endpoints:
            raise ValueError(f"manifest row lacks fin-data path: {line[:120]}")
        category = cells[1]
        entries.append(
            {
                "ordinal": int(cells[0]),
                "call_name": call_match.group(1),
                "title": _call_title(cells[3], call_match.group(1)),
                "category": category,
                "category_root": category.split("/", 1)[0].strip(),
                "endpoints": endpoints,
                "availability": cells[7],
                "is_raw": any(is_raw_fin_path(item["path"]) for item in endpoints),
                "is_write": call_match.group(1) in WRITE_CALLS,
            }
        )
    names = {entry["call_name"] for entry in entries}
    if len(entries) != 243 or len(names) != 243:
        raise ValueError(
            f"manifest coverage mismatch: rows={len(entries)} unique_calls={len(names)}; expected 243"
        )
    return entries, verified


def write_manifest_baseline(
    path: Path, entries: list[dict[str, Any]], verified: str
) -> None:
    """Write the reviewed inventory as a compact repository-local manifest."""
    lines = [
        "# Tushare → fin-data 端点权威清单（生成器稳定输入）",
        "",
        f"> 生成/核验日期：{verified or 'unknown'}（Asia/Shanghai）",
        "> 本文件由 generate_fin_data_index.py 从已审查的 243 项清单净化生成。",
        "",
        "| # | 分类 | doc_id | Tushare 接口 | fin-data 路径 | 策略 | 新增 | 可用性/降级 | 验证状态 |",
        "| ---: | --- | ---: | --- | --- | --- | :---: | --- | --- |",
    ]
    for entry in entries:
        endpoints = "<br>".join(
            f"`{item['method'].upper()} {item['path']}`" for item in entry["endpoints"]
        )
        lines.append(
            "| "
            f"{entry['ordinal']} | {entry['category']} | - | "
            f"`pro.{entry['call_name']}`（{entry['title']}） | {endpoints} | - | - | "
            f"{entry['availability']} | 已审查 |"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _router_metadata(tree: ast.Module) -> dict[str, tuple[str, list[str]]]:
    routers: dict[str, tuple[str, list[str]]] = {"app": ("", [])}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        else:
            continue
        if not isinstance(target, ast.Name) or not isinstance(value, ast.Call):
            continue
        func = value.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr
            if isinstance(func, ast.Attribute)
            else ""
        )
        if name not in {"APIRouter", "FastAPI"}:
            continue
        kwargs = {kw.arg: kw.value for kw in value.keywords if kw.arg}
        prefix = str(_literal(kwargs.get("prefix"), "") or "")
        raw_tags = _literal(kwargs.get("tags"), [])
        tags = [str(tag) for tag in raw_tags] if isinstance(raw_tags, list) else []
        routers[target.id] = (prefix, tags)
    return routers


def scan_tushare_routes(root: Path) -> dict[str, dict[str, Any]]:
    """Extract the code-side Tushare OpenAPI membership without importing the service."""
    paths: dict[str, dict[str, Any]] = {}
    route_dir = root / "routes"
    for source in sorted(route_dir.glob("tushare_*_routes.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        routers = _router_metadata(tree)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call) or not isinstance(
                    decorator.func, ast.Attribute
                ):
                    continue
                method = decorator.func.attr.lower()
                owner = decorator.func.value
                if (
                    method not in HTTP_METHODS
                    or not isinstance(owner, ast.Name)
                    or owner.id not in routers
                    or not decorator.args
                ):
                    continue
                route = _literal(decorator.args[0])
                if not isinstance(route, str):
                    continue
                prefix, tags = routers[owner.id]
                full = f"{prefix.rstrip('/')}/{route.lstrip('/')}" if route else prefix
                if not full.startswith("/"):
                    full = f"/{full}"
                if not full.startswith(TUSHARE_API_PREFIX + "/"):
                    continue
                record = paths.setdefault(
                    full,
                    {
                        "methods": [],
                        "tags": tags,
                        "source": str(source.relative_to(REPO_ROOT)),
                    },
                )
                if method not in record["methods"]:
                    record["methods"].append(method)

    # The 90 explicit raw routes are registered in a loop, so recover their
    # static EndpointSpec declarations instead of importing fin-data.
    extended = route_dir / "tushare_extended_routes.py"
    tree = ast.parse(extended.read_text(encoding="utf-8"), filename=str(extended))
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "EndpointSpec"
            and node.args
        ):
            continue
        call_name = _literal(node.args[0])
        if not isinstance(call_name, str):
            continue
        method = "get"
        for keyword in node.keywords:
            if keyword.arg == "method":
                method = str(_literal(keyword.value, "GET")).lower()
        route = f"{TUSHARE_API_PREFIX}/raw/{call_name}"
        paths[route] = {
            "methods": [method],
            "tags": ["Tushare 全量透传"],
            "source": str(extended.relative_to(REPO_ROOT)),
        }
    for record in paths.values():
        record["methods"].sort()
    return dict(sorted(rewrite_path_map(paths).items()))


def scan_deprecated_routes(root: Path) -> dict[str, dict[str, Any]]:
    """AST-scan fin-data sources for route decorators with ``deprecated=True``.

    Resolves local ``APIRouter(prefix=...)`` plus same-package
    ``include_router`` so composite children inherit the parent prefix.
    """
    files = _iter_python_sources(root)
    routers_by_file: dict[Path, dict[str, tuple[str, list[str]]]] = {}
    imports_by_file: dict[Path, dict[str, Path]] = {}
    includes: list[tuple[Path, str, Path, str, str]] = []
    local_routes: list[tuple[Path, str, str, str]] = []

    for source in files:
        try:
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        except (OSError, SyntaxError):
            continue
        routers_by_file[source] = _router_metadata(tree)
        imports_by_file[source] = _imported_modules(tree, source)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "include_router"
                and isinstance(node.func.value, ast.Name)
                and node.args
            ):
                alias, child_name = _router_ref(node.args[0])
                if not child_name:
                    continue
                extra = ""
                for keyword in node.keywords:
                    if keyword.arg == "prefix":
                        extra = str(_literal(keyword.value, "") or "")
                parent_name = node.func.value.id
                if alias is None:
                    child_file = source
                else:
                    child_file = imports_by_file[source].get(alias)
                    if child_file is None:
                        continue
                includes.append((source, parent_name, child_file, child_name, extra))
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call) or not isinstance(
                    decorator.func, ast.Attribute
                ):
                    continue
                method = decorator.func.attr.lower()
                owner = decorator.func.value
                if (
                    method not in HTTP_METHODS
                    or not isinstance(owner, ast.Name)
                    or not decorator.args
                    or not _decorator_deprecated(decorator)
                ):
                    continue
                route = _literal(decorator.args[0])
                if isinstance(route, str):
                    local_routes.append((source, owner.id, method, route))

    effective: dict[tuple[Path, str], set[str]] = {}

    def _prefixes(
        file: Path, name: str, stack: frozenset[tuple[Path, str]]
    ) -> set[str]:
        key = (file, name)
        if key in effective:
            return effective[key]
        if key in stack:
            return {routers_by_file.get(file, {}).get(name, ("", []))[0]}
        local = routers_by_file.get(file, {}).get(name, ("", []))[0]
        parents = [
            (parent_file, parent_name, extra)
            for parent_file, parent_name, child_file, child_name, extra in includes
            if child_file == file and child_name == name
        ]
        if not parents:
            result = {local}
        else:
            result = set()
            next_stack = stack | {key}
            for parent_file, parent_name, extra in parents:
                for parent_prefix in _prefixes(parent_file, parent_name, next_stack):
                    composed = parent_prefix
                    if extra:
                        composed = _join_route(composed, extra)
                    if local:
                        composed = _join_route(composed, local)
                    if composed and not composed.startswith("/"):
                        composed = f"/{composed}"
                    result.add(composed)
        effective[key] = result
        return result

    paths: dict[str, dict[str, Any]] = {}
    for source, router_name, method, route in local_routes:
        prefixes = _prefixes(source, router_name, frozenset())
        if not prefixes:
            prefixes = {routers_by_file.get(source, {}).get(router_name, ("", []))[0]}
        rel = (
            str(source.relative_to(REPO_ROOT))
            if source.is_relative_to(REPO_ROOT)
            else str(source)
        )
        for prefix in prefixes:
            full = _join_route(prefix, route)
            record = paths.setdefault(
                full,
                {"methods": [], "source": rel, "deprecated": True},
            )
            if method not in record["methods"]:
                record["methods"].append(method)
    for record in paths.values():
        record["methods"].sort()
    return dict(sorted(rewrite_path_map(paths).items()))


def _schema_type(schema: dict[str, Any]) -> str:
    raw_type = str(schema.get("type") or "").strip()
    if raw_type and raw_type != "null":
        return raw_type
    for branch in schema.get("anyOf") or schema.get("oneOf") or []:
        if isinstance(branch, dict):
            branch_type = str(branch.get("type") or "").strip()
            if branch_type and branch_type != "null":
                return branch_type
    if "$ref" in schema:
        return "object"
    return "any"


def _resolve_schema(
    schema: dict[str, Any], components: dict[str, Any]
) -> dict[str, Any]:
    ref = str(schema.get("$ref") or "")
    prefix = "#/components/schemas/"
    if ref.startswith(prefix):
        candidate = components.get(ref.removeprefix(prefix))
        if isinstance(candidate, dict):
            return candidate
    return schema


def _normalize_parameters(
    raw_parameters: Any, components: dict[str, Any]
) -> list[dict[str, Any]]:
    if not isinstance(raw_parameters, list):
        return []
    normalized: list[dict[str, Any]] = []
    for raw in raw_parameters:
        if not isinstance(raw, dict):
            continue
        schema = raw.get("schema") if isinstance(raw.get("schema"), dict) else {}
        schema = _resolve_schema(schema, components)
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        description = str(
            raw.get("description") or schema.get("description") or ""
        ).strip()
        item: dict[str, Any] = {
            "name": name,
            "in": str(raw.get("in") or "query"),
            "required": bool(raw.get("required")),
            "type": _schema_type(schema),
            "description": re.sub(r"\s+", " ", description)[:240],
        }
        for key in ("default", "example"):
            value = raw.get(key, schema.get(key))
            if value is not None and isinstance(value, (str, int, float, bool)):
                item[key] = value
        enum = schema.get("enum")
        if isinstance(enum, list) and enum:
            item["enum"] = [
                value
                for value in enum[:12]
                if isinstance(value, (str, int, float, bool))
            ]
        normalized.append(item)
    return normalized


def _response_metadata(
    operation: dict[str, Any], components: dict[str, Any]
) -> dict[str, Any]:
    responses = operation.get("responses")
    response: dict[str, Any] = {}
    if isinstance(responses, dict):
        candidate = responses.get("200")
        if not isinstance(candidate, dict):
            candidate = next(
                (
                    value
                    for status, value in sorted(responses.items())
                    if str(status).startswith("2") and isinstance(value, dict)
                ),
                {},
            )
        response = candidate if isinstance(candidate, dict) else {}
    content = (
        response.get("content") if isinstance(response.get("content"), dict) else {}
    )
    media = content.get("application/json") if isinstance(content, dict) else {}
    schema = media.get("schema") if isinstance(media, dict) else {}
    schema = schema if isinstance(schema, dict) else {}
    resolved = _resolve_schema(schema, components)
    shape = _schema_type(resolved)
    field_schema = resolved
    if shape == "array" and isinstance(resolved.get("items"), dict):
        field_schema = _resolve_schema(resolved["items"], components)
    properties = (
        field_schema.get("properties")
        if isinstance(field_schema.get("properties"), dict)
        else {}
    )
    fields = [str(name) for name in list(properties)[:16]]
    description = re.sub(r"\s+", " ", str(response.get("description") or "").strip())
    if not schema:
        return {
            "shape": "json",
            "fields": [],
            "description": (
                "OpenAPI 未声明具体响应字段；返回 fin-data 端点的 JSON 对象或数组，"
                "字段以运行时响应为准。"
            ),
            "source": "fin-data OpenAPI（通用回退）",
        }
    return {
        "shape": shape,
        "fields": fields,
        "description": description or "fin-data OpenAPI 200 响应结构",
        "source": "fin-data OpenAPI",
    }


def _rewrite_parameter_text(parameters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rewritten: list[dict[str, Any]] = []
    for item in parameters:
        param = dict(item)
        if isinstance(param.get("description"), str):
            param["description"] = rewrite_branded_text(param["description"])
        rewritten.append(param)
    return rewritten


def _rewrite_response_text(response: dict[str, Any]) -> dict[str, Any]:
    payload = dict(response)
    if isinstance(payload.get("description"), str):
        payload["description"] = rewrite_branded_text(payload["description"])
    return payload


def load_openapi_baseline(
    path: Path,
) -> tuple[dict[str, dict[str, Any]], str]:
    """Load either a raw cache snapshot or the normalized repository baseline."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    src = raw.get("paths") if isinstance(raw, dict) else None
    if not isinstance(src, dict):
        raise TypeError(f"OpenAPI baseline has no paths object: {path}")
    captured_at = str(raw.get("captured_at") or "").strip()
    if not captured_at and raw.get("fetchedAt") is not None:
        try:
            captured_at = datetime.fromtimestamp(
                float(raw["fetchedAt"]) / 1000,
                tz=ZoneInfo("Asia/Shanghai"),
            ).isoformat(timespec="seconds")
        except (TypeError, ValueError, OSError, OverflowError):
            captured_at = ""
    raw_components = raw.get("components") if isinstance(raw, dict) else {}
    components = (
        raw_components.get("schemas")
        if isinstance(raw_components, dict)
        and isinstance(raw_components.get("schemas"), dict)
        else {}
    )
    paths: dict[str, dict[str, Any]] = {}
    for route, item in src.items():
        if not isinstance(route, str) or not isinstance(item, dict):
            continue
        normalized_methods = item.get("methods")
        if isinstance(normalized_methods, list):
            methods = sorted(
                {
                    str(method).lower()
                    for method in normalized_methods
                    if str(method).lower() in HTTP_METHODS
                }
            )
        else:
            methods = sorted(
                str(method).lower()
                for method in item
                if str(method).lower() in HTTP_METHODS
            )
        if methods:
            get_operation = item.get("get") if isinstance(item.get("get"), dict) else {}
            summary = str(
                item.get("summary") or get_operation.get("summary") or ""
            ).strip()
            raw_tags = item.get("tags", get_operation.get("tags", []))
            tags = [str(tag) for tag in raw_tags] if isinstance(raw_tags, list) else []
            description = str(
                item.get("description") or get_operation.get("description") or ""
            ).strip()
            deprecated = bool(item.get("deprecated") or get_operation.get("deprecated"))
            raw_parameters: list[Any] = []
            if isinstance(item.get("parameters"), list):
                raw_parameters.extend(item["parameters"])
            if isinstance(get_operation.get("parameters"), list):
                raw_parameters.extend(get_operation["parameters"])
            normalized_parameters = item.get("parameters_normalized")
            parameters = (
                [
                    dict(value)
                    for value in normalized_parameters
                    if isinstance(value, dict)
                ]
                if isinstance(normalized_parameters, list)
                else _normalize_parameters(raw_parameters, components)
            )
            response = item.get("response")
            if not isinstance(response, dict):
                response = _response_metadata(get_operation, components)
            paths[route] = {
                "methods": methods,
                "summary": rewrite_branded_text(summary),
                "description": rewrite_branded_text(
                    re.sub(r"\s+", " ", description)[:500]
                ),
                "tags": tags,
                "parameters": _rewrite_parameter_text(parameters),
                "response": _rewrite_response_text(response),
                "deprecated": deprecated,
                "source": "openapi-baseline",
            }
    return dict(sorted(rewrite_path_map(paths).items())), captured_at


def _frozen_openapi_record(route: str, record: dict[str, Any]) -> dict[str, Any]:
    frozen: dict[str, Any] = {
        "methods": sorted(set(record.get("methods") or [])),
        "summary": str(record.get("summary") or ""),
        "tags": sorted(set(record.get("tags") or [])),
    }
    if record.get("deprecated"):
        frozen["deprecated"] = True
    if query_exclusion_reason(route, record) is not None:
        return frozen
    frozen.update(
        {
            "description": str(record.get("description") or ""),
            "parameters_normalized": [
                dict(value)
                for value in record.get("parameters") or []
                if isinstance(value, dict)
            ],
            "response": dict(record.get("response") or {}),
        }
    )
    return frozen


def write_openapi_baseline(
    path: Path, records: dict[str, dict[str, Any]], captured_at: str
) -> None:
    """Write semantics for queryable routes and membership for denied routes."""
    payload = {
        "schema_version": 2,
        "captured_at": captured_at,
        "paths": {
            route: _frozen_openapi_record(route, record)
            for route, record in sorted(records.items())
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def query_exclusion_reason(route: str, record: dict[str, Any]) -> str | None:
    """Return why a route cannot be exposed through generic read-only query."""
    if record.get("deprecated"):
        return "deprecated"
    if not route.startswith("/api/v1/"):
        return "non_v1"
    if "get" not in {str(method).lower() for method in record.get("methods") or []}:
        return "non_get"
    if route in QUERY_DENIED_PATHS or route.startswith(QUERY_DENIED_PREFIXES):
        return "operational"
    return None


def automation_groups_for(
    route: str,
    *,
    call_name: str = "",
    title: str = "",
    category: str = "",
) -> list[str]:
    """Map every query member to one or more of the six data switches."""
    haystack = f"{route} {call_name} {title} {category}".lower()
    if route in {"/api/v1/kaipanla/institution-ranking", "/api/v1/kaipanla/dragon-tiger"}:
        return ["capital_flows"]
    if route in {"/api/v1/kaipanla/tag-stocks", "/api/v1/kaipanla/stock-deep-analysis", "/api/v1/kaipanla/stock-profile"}:
        return ["financials"]
    if route.startswith("/api/v1/composite/stock-dossier"):
        return ["market_quotes", "financials", "capital_flows"]
    if route.startswith("/api/v1/composite/product-analysis"):
        # One package can include price, financials, events and specialty flows.
        # Requiring every switch prevents the aggregate bypassing a disabled
        # category through generic fin_data_query.
        return ["market_quotes", "financials", "capital_flows", "research_news"]
    if any(token in haystack for token in ("watchlist", "p_get", "p_list", "自选组合")):
        return ["catalog_watchlist"]
    if any(
        token in haystack
        for token in ("/fund/", "/fund-", "/etf/", "fund_", "公募基金", "etf专题")
    ):
        return ["funds_etf"]
    if any(
        token in haystack for token in ("/fina/", "financial", "财务数据", "财务指标")
    ):
        return ["financials"]
    if any(
        token in haystack
        for token in (
            "/flow/",
            "moneyflow",
            "margin",
            "资金流",
            "两融",
            "龙虎榜",
            "机构交易",
            "港股通",
        )
    ):
        return ["capital_flows"]
    if any(
        token in haystack
        for token in (
            "/research/",
            "/news/",
            "/announcements",
            "/sources/ths_flash",
            "research",
            "report",
            "news",
            "公告",
            "研报",
            "大模型语料",
        )
    ):
        return ["research_news"]
    # Macro, rates, bonds, futures, options, factors and diagnostics are still
    # market data.  ``general_data_web`` gates the query tool itself and is not
    # an endpoint classification.
    return ["market_quotes"]


_GROUP_CATEGORY = {
    "market_quotes": "市场行情",
    "financials": "财务数据",
    "capital_flows": "资金流",
    "research_news": "研报资讯",
    "funds_etf": "基金ETF",
    "catalog_watchlist": "目录自选",
}


def _query_category(linked: list[dict[str, Any]], groups: list[str]) -> tuple[str, str]:
    if linked:
        category = str(linked[0]["category"])
        return category, str(linked[0]["category_root"])
    category = _GROUP_CATEGORY[groups[0]]
    return category, category


def _purpose_constraint_note(route: str) -> str:
    overrides = PARAM_CONSTRAINT_OVERRIDES.get(route) or {}
    notes = [str(value).strip() for value in overrides.values() if str(value).strip()]
    if not notes:
        return ""
    # Keep the existing conditions purpose wording; other routes extract the
    # compact "至少提供一个" sentence so long param glosses do not leak into
    # purpose (and so conditions text is not applied to unrelated endpoints).
    if route == "/api/v1/realtime/conditions":
        return "strategy 与 q 至少提供一个，否则 400 query_is_empty（优先于 q 使用 strategy）。"
    for note in notes:
        if "至少提供一个" not in note:
            continue
        for part in re.split(r"[。；]", note):
            sentence = part.strip()
            if "至少提供一个" in sentence:
                return sentence if sentence.endswith("。") else f"{sentence}。"
    return notes[0]


def _semantic_purpose(
    route: str, title: str, category: str, record: dict[str, Any]
) -> tuple[str, str]:
    description = re.sub(r"\s+", " ", str(record.get("description") or "")).strip()
    if description:
        purpose, source = description[:300], "fin-data OpenAPI description"
    elif title and title != route:
        purpose, source = (
            f"查询{title}；归属{category}，具体字段以 fin-data 响应为准。",
            "catalog + route inference",
        )
    else:
        purpose, source = (
            f"{category}只读查询；OpenAPI 未提供详细说明，具体字段以 fin-data 响应为准。",
            "catalog + route inference（通用回退）",
        )
    extra = _purpose_constraint_note(route)
    if extra and extra not in purpose:
        purpose = f"{purpose} {extra}".strip()[:400]
    # catalog_text 的紧凑条目只渲染 purpose，不展示 key_parameters；将补丁
    # 约束去重后同步到摘要，沿用现有预算和文案结构，避免模型只见无效示例。
    notes = dict.fromkeys(
        patch["description"]
        for patch in PARAM_CONSTRAINT_PATCHES.get(route, {}).values()
        if patch.get("description") and not route.startswith(FINDATA_API_PREFIX + "/rate/")
    )
    for note in notes:
        if note not in purpose:
            purpose = f"{purpose} {note}"
    return purpose, source


def _semantic_tags(
    route: str,
    *,
    title: str,
    purpose: str,
    category: str,
    source_tags: list[str],
) -> list[str]:
    haystack = f"{route} {title} {purpose} {category}".casefold()
    tags: list[str] = [category]
    if route.startswith("/api/v1/composite/product-analysis"):
        tags.extend(["产品研究", "股票分析", "数据包", "个股分析"])
        if route.endswith("/monitor"):
            tags.extend(["健康监控", "缓存健康", "调用成本"])
        elif route.endswith("/section"):
            tags.extend(["研究明细", "证据续查"])
    for needles, values in _SEMANTIC_TAG_RULES:
        if any(needle.casefold() in haystack for needle in needles):
            tags.extend(values)
    tags.extend(tag for tag in source_tags if tag)
    return list(dict.fromkeys(tags))[:10]


def _description_example(description: str) -> str | None:
    match = re.search(
        r"(?:e\.g\.|例如|如)[：:\s]*([A-Za-z0-9][A-Za-z0-9._:-]{1,31})",
        description,
        flags=re.IGNORECASE,
    )
    return match.group(1) if match else None


def _parameter_example(parameter: dict[str, Any], route: str) -> Any:
    if parameter.get("example") is not None:
        return parameter["example"]
    described = _description_example(str(parameter.get("description") or ""))
    if described is not None:
        return described
    if parameter.get("default") is not None:
        return parameter["default"]
    enum = parameter.get("enum")
    if isinstance(enum, list) and enum:
        return enum[0]
    name = str(parameter.get("name") or "")
    if name == "ts_code":
        if "/hk/" in route:
            return "00700.HK"
        if "/etf/" in route or "/fund/" in route:
            return "510300.SH"
        return "600519.SH"
    if name.endswith("_id"):
        return 1
    if name in {"params", "params_json"}:
        return "{}"
    return _PARAM_EXAMPLES.get(name, "示例值")


def _example_call(route: str, parameters: list[dict[str, Any]]) -> dict[str, Any]:
    example_path = route
    params: dict[str, Any] = {}
    optional_added = 0
    for parameter in parameters:
        name = str(parameter.get("name") or "")
        value = _parameter_example(parameter, route)
        if parameter.get("in") == "path" or f"{{{name}}}" in example_path:
            example_path = example_path.replace(f"{{{name}}}", str(value))
            continue
        if parameter.get("in") != "query":
            continue
        is_key_optional = name in {
            "ts_code",
            "code",
            "symbol",
            "trade_date",
            "start_date",
            "end_date",
            "limit",
        }
        overrides = {
            **(PARAM_CONSTRAINT_OVERRIDES.get(route) or {}),
            **(
                PARAM_CONSTRAINT_PATCHES.get(route) or {}
                if not route.startswith(FINDATA_API_PREFIX + "/rate/")
                else {}
            ),
        }
        is_preferred_constraint = name in overrides and not any(
            key in params for key in overrides
        )
        if (
            parameter.get("required")
            or is_preferred_constraint
            or (is_key_optional and optional_added < 3)
        ):
            params[name] = value
            if not parameter.get("required") and not is_preferred_constraint:
                optional_added += 1
        if len(params) >= 5:
            break
    return {"path": example_path, "params": params}


def _semantic_metadata(
    route: str,
    *,
    title: str,
    category: str,
    record: dict[str, Any],
) -> dict[str, Any]:
    parameters = [
        dict(value)
        for value in record.get("parameters") or []
        if isinstance(value, dict)
    ][:16]
    overrides = PARAM_CONSTRAINT_OVERRIDES.get(route) or {}
    if overrides:
        updated: list[dict[str, Any]] = []
        for item in parameters:
            param = dict(item)
            extra = overrides.get(str(param.get("name") or ""))
            if extra:
                desc = str(param.get("description") or "").strip()
                merged_desc = f"{desc} {extra}".strip() if desc else extra
                param["description"] = re.sub(r"\s+", " ", merged_desc)[:360]
            updated.append(param)
        parameters = updated
    parameters = apply_param_constraint_patches(route, parameters)
    purpose, source = _semantic_purpose(route, title, category, record)
    source_tags = [str(value) for value in record.get("tags") or []]
    returns = record.get("response")
    if not isinstance(returns, dict) or not returns.get("description"):
        returns = {
            "shape": "json",
            "fields": [],
            "description": (
                "OpenAPI 未声明具体响应字段；返回 fin-data 端点的 JSON 对象或数组，"
                "字段以运行时响应为准。"
            ),
            "source": "fin-data OpenAPI（通用回退）",
        }
    return {
        "name": title,
        "purpose": purpose,
        "use_cases": _semantic_tags(
            route,
            title=title,
            purpose=purpose,
            category=category,
            source_tags=source_tags,
        ),
        "key_parameters": parameters,
        "returns": dict(returns),
        "example": _example_call(route, parameters),
        "semantic_source": source,
    }


def _capability_gaps(
    stripped: list[dict[str, Any]], remaining: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Report important use_cases now covered only by stripped deprecated routes."""
    remaining_cases: set[str] = set()
    for item in remaining:
        remaining_cases.update(str(value) for value in item.get("use_cases") or [])
    gaps: list[dict[str, Any]] = []
    for item in stripped:
        unique = [
            str(value)
            for value in item.get("use_cases") or []
            if str(value) not in remaining_cases
            and str(value) not in _GENERIC_USE_CASES
        ]
        if unique:
            gaps.append(
                {
                    "path": item["path"],
                    "title": item.get("title") or item["path"],
                    "use_cases": unique,
                }
            )
    return gaps


def _open_workflow_reads() -> list[str]:
    """画布已经改走开放库的路径。顺序与 ``data_api`` 能力登记一致。"""
    from app.open_same_name import ROUTES
    from app.workflow.open_reads import DAILY_PATH, REALTIME_PATH

    paths = [DAILY_PATH, REALTIME_PATH]
    paths.extend(f"/v1/datasets/{route.dataset_id}/rows" for route in ROUTES.values())
    seen: set[str] = set()
    unique: list[str] = []
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        unique.append(path)
    return unique


def build_catalog(
    entries: list[dict[str, Any]],
    verified: str,
    code_paths: dict[str, dict[str, Any]],
    baseline_paths: dict[str, dict[str, Any]],
    *,
    generated_at: str,
    manifest_source: str = "scripts/fin_data_manifest.md",
    openapi_source: str = "scripts/fin_data_openapi_baseline.json",
    deprecated_paths: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    manifest_paths = {
        endpoint["path"] for entry in entries for endpoint in entry["endpoints"]
    }
    if not manifest_paths.issubset(code_paths):
        missing = sorted(manifest_paths - set(code_paths))
        raise ValueError(f"manifest paths absent from code-side routes: {missing[:8]}")
    diagnostic_paths = sorted(set(code_paths) - manifest_paths)
    if (
        len(manifest_paths) != 247
        or len(code_paths) != 250
        or len(diagnostic_paths) != 3
    ):
        raise ValueError(
            "Tushare path coverage mismatch: "
            f"business={len(manifest_paths)} code={len(code_paths)} diagnostics={len(diagnostic_paths)}"
        )

    by_path: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        for endpoint in entry["endpoints"]:
            by_path.setdefault(endpoint["path"], []).append(entry)

    merged = {route: dict(record) for route, record in baseline_paths.items()}
    for route, record in code_paths.items():
        # Code scanning is authoritative for method membership, while the frozen
        # OpenAPI snapshot remains the semantic source for descriptions/params.
        merged[route] = {**merged.get(route, {}), **record}
    ast_deprecated = (
        deprecated_paths
        if deprecated_paths is not None
        else scan_deprecated_routes(FIN_DATA_DIR)
    )
    for route, record in list(merged.items()):
        ast_hit = ast_deprecated.get(route)
        if ast_hit or record.get("deprecated"):
            record["deprecated"] = True
            if ast_hit:
                record["deprecated_source"] = ast_hit.get("source", "ast")
            elif not record.get("deprecated_source"):
                record["deprecated_source"] = "openapi"
    path_records: dict[str, dict[str, Any]] = {}
    query_endpoints: list[dict[str, Any]] = []
    excluded = Counter()
    stripped_deprecated: list[dict[str, Any]] = []
    deprecated_would_query: list[dict[str, Any]] = []
    for route, record in sorted(merged.items()):
        if record.get("deprecated"):
            probe = dict(record)
            probe["deprecated"] = False
            would_query = query_exclusion_reason(route, probe) is None
            linked = by_path.get(route, [])
            titles = [entry["title"] for entry in linked]
            category, _category_root = _query_category(
                linked,
                automation_groups_for(
                    route,
                    call_name=" ".join(entry["call_name"] for entry in linked),
                    title=" ".join(titles),
                    category=" ".join(entry["category"] for entry in linked),
                )
                if would_query
                else ["market_quotes"],
            )
            title = " / ".join(titles) or str(record.get("summary") or route)
            semantics = (
                _semantic_metadata(route, title=title, category=category, record=record)
                if would_query
                else {}
            )
            stripped_deprecated.append(
                {
                    "path": route,
                    "methods": sorted(set(record.get("methods") or [])),
                    "source": str(
                        record.get("deprecated_source")
                        or (ast_deprecated.get(route) or {}).get("source")
                        or "ast"
                    ),
                    "title": title,
                    "stripped_from_query": would_query,
                }
            )
            if would_query:
                deprecated_would_query.append(
                    {
                        "path": route,
                        "title": title,
                        "use_cases": semantics.get("use_cases") or [],
                    }
                )
        exclusion = query_exclusion_reason(route, record)
        if exclusion:
            excluded[exclusion] += 1
            continue
        linked = by_path.get(route, [])
        call_names = [entry["call_name"] for entry in linked]
        categories = sorted({entry["category"] for entry in linked})
        titles = [entry["title"] for entry in linked]
        groups = automation_groups_for(
            route,
            call_name=" ".join(call_names),
            title=" ".join(titles),
            category=" ".join(categories),
        )
        if not groups or not set(groups).issubset(QUERY_AUTOMATION_GROUPS):
            raise ValueError(f"query path lacks explicit data classification: {route}")
        source_methods = sorted(set(record.get("methods") or []))
        category, category_root = _query_category(linked, groups)
        title = " / ".join(titles) or str(record.get("summary") or route)
        semantics = _semantic_metadata(
            route,
            title=title,
            category=category,
            record=record,
        )
        path_records[route] = {
            "methods": ["get"],
            "source_methods": source_methods,
            "automation_groups": groups,
            "call_names": call_names,
            "categories": categories,
            "title": title,
            "is_tushare": is_branded_fin_path(route),
            "is_raw": is_raw_fin_path(route),
            "is_template": "{" in route,
        }
        query_endpoints.append(
            {
                "path": route,
                "method": "get",
                "title": title,
                "category": category,
                "category_root": category_root,
                "call_names": call_names,
                "automation_groups": groups,
                "is_tushare": is_branded_fin_path(route),
                "is_raw": is_raw_fin_path(route),
                "is_template": "{" in route,
                **semantics,
            }
        )

    seen_deprecated = {item["path"] for item in stripped_deprecated}
    for route, record in sorted(ast_deprecated.items()):
        if route in seen_deprecated:
            continue
        stripped_deprecated.append(
            {
                "path": route,
                "methods": sorted(set(record.get("methods") or [])),
                "source": str(record.get("source") or "ast"),
                "title": route,
                "stripped_from_query": False,
            }
        )
    stripped_deprecated.sort(key=lambda item: item["path"])
    capability_gaps = _capability_gaps(deprecated_would_query, query_endpoints)

    normalized = json.dumps(
        {
            "entries": entries,
            "query_endpoints": query_endpoints,
            "deprecated_endpoints": stripped_deprecated,
            "paths": path_records,
            "runtime_paths": {
                route: {
                    "methods": sorted(set(record.get("methods") or [])),
                    "summary": str(record.get("summary") or ""),
                    "tags": sorted(set(record.get("tags") or [])),
                }
                for route, record in sorted(baseline_paths.items())
            },
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    version_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]
    categories = Counter(entry["category_root"] for entry in entries)
    samples: dict[str, list[str]] = {}
    for entry in entries:
        samples.setdefault(entry["category_root"], [])
        if len(samples[entry["category_root"]]) < 3:
            samples[entry["category_root"]].append(entry["call_name"])

    runtime_tushare = sum(is_branded_fin_path(route) for route in baseline_paths)
    runtime_raw = sum(is_raw_fin_path(route) for route in baseline_paths)
    raw_paths = [route for route in code_paths if is_raw_fin_path(route)]
    raw_get = sum("get" in code_paths[route]["methods"] for route in raw_paths)
    raw_post = sum("post" in code_paths[route]["methods"] for route in raw_paths)
    return {
        "schema_version": 3,
        "generated_at": generated_at,
        "inventory_verified_at": verified,
        "inventory_hash": version_hash,
        "open_workflow_reads": _open_workflow_reads(),
        "render_policy": {
            "catalog_response_max_bytes": CATALOG_RESPONSE_MAX_BYTES,
            "data_index_search_max_items": DATA_INDEX_SEARCH_MAX_ITEMS,
        },
        "sources": {
            "manifest": manifest_source,
            "code_routes": "services/fin_data/routes/tushare_*_routes.py",
            "openapi_baseline": openapi_source,
        },
        "counts": {
            "tushare_calls": len(entries),
            "tushare_business_paths": len(manifest_paths),
            "tushare_diagnostic_paths": len(diagnostic_paths),
            "tushare_paths": len(code_paths),
            "raw_paths": len(raw_paths),
            "raw_get_paths": raw_get,
            "raw_post_paths": raw_post,
            "runtime_tushare_paths": runtime_tushare,
            "runtime_raw_paths": runtime_raw,
            "query_validation_paths": len(path_records),
            "query_source_paths": len(merged),
            "queryable_get_paths": len(path_records),
            "queryable_template_paths": sum(
                bool(item["is_template"]) for item in query_endpoints
            ),
            "semantic_paths": len(query_endpoints),
            "semantic_generic_paths": sum(
                "通用回退" in str(item["semantic_source"]) for item in query_endpoints
            ),
            "query_excluded_paths": sum(excluded.values()),
            "query_excluded_non_v1": excluded["non_v1"],
            "query_excluded_non_get": excluded["non_get"],
            "query_excluded_operational": excluded["operational"],
            "query_excluded_deprecated": excluded["deprecated"],
        },
        "diagnostic_paths": diagnostic_paths,
        "deprecated_endpoints": stripped_deprecated,
        "deprecated_capability_gaps": capability_gaps,
        "categories": [
            {"name": name, "count": count, "samples": samples[name]}
            for name, count in categories.most_common()
        ],
        "endpoints": entries,
        "query_endpoints": query_endpoints,
        "paths": path_records,
    }


_CAPABILITIES = {
    "股票数据": "A股基础、行情、财务、资金、特色数据",
    "ETF专题": "ETF基础、行情、份额、篮子与实时数据",
    "公募基金": "基金列表、净值、持仓、经理与规模",
    "指数专题": "指数行情、权重、行业分类与成分",
    "宏观经济": "国内外宏观、景气、价格与货币指标",
    "债券专题": "可转债、回购、收益率与债券交易",
    "期货数据": "合约、行情、持仓、结算与仓单",
    "期权数据": "合约、日线与分钟行情",
    "港股数据": "港股行情、财务与港股通",
    "美股数据": "美股基础、行情与财务",
    "现货数据": "上海黄金基础与日行情",
    "外汇数据": "外汇基础与日行情",
    "大模型语料": "公告、研报、新闻与政策语料",
    "量化因子库": "因子目录与因子值",
    "自选组合": "组合只读查询（写操作禁用）",
    "现有补充": "资金通道、基金与港股通补充",
}


def render_deprecated_section(catalog: dict[str, Any]) -> str:
    items = list(catalog.get("deprecated_endpoints") or [])
    gaps = list(catalog.get("deprecated_capability_gaps") or [])
    if not items:
        return ""
    rows = "\n".join(
        f"| `{item['path']}` | {item.get('source') or 'ast'} |" for item in items
    )
    if gaps:
        gap_lines = "\n".join(
            f"- `{item['path']}`（{item.get('title') or item['path']}）仅覆盖："
            + "、".join(item.get("use_cases") or [])
            for item in gaps
        )
        gap_block = (
            "能力缺口检查：以下重要 use_case 目前只出现在被剔除的 deprecated 端点上"
            "（未改查询逻辑，仅提示）：\n\n"
            f"{gap_lines}\n"
        )
    else:
        gap_block = (
            "能力缺口检查：未发现仅由被剔除端点覆盖的重要 use_case；"
            "日线 / 财务 / 龙虎榜 / 情绪等仍由现行 Tushare 或 composite 成员覆盖。\n"
        )
    return f"""## 已剔除的 deprecated 端点

agent 可见 catalog 已剔除以下 {len(items)} 个 `deprecated=True` 端点（管理可见，勿对普通对话推荐）：

| 路径 | 来源 |
|---|---|
{rows}

{gap_block}
"""


def render_index(catalog: dict[str, Any]) -> str:
    counts = catalog["counts"]
    runtime_matches_code = (
        counts["runtime_tushare_paths"] == counts["tushare_paths"]
        and counts["runtime_raw_paths"] == counts["raw_paths"]
    )
    if runtime_matches_code:
        runtime_status = (
            f"- 当前 OpenAPI 快照：{counts['runtime_tushare_paths']} 条 Tushare 路径"
            f"（raw={counts['runtime_raw_paths']}），已与代码侧一致。"
        )
        deployment_status = (
            "- 部署状态：fin-data 已加载完整 Tushare 路由，无待部署端点。"
        )
    else:
        runtime_status = (
            f"- 当前 OpenAPI 快照：{counts['runtime_tushare_paths']} 条 Tushare 路径"
            f"（raw={counts['runtime_raw_paths']}），尚未与代码侧一致。"
        )
        deployment_status = (
            "- 升级指引：在维护窗口部署当前 fin-data 代码并重启后刷新 OpenAPI "
            "快照，再运行本生成器核对当前路径及 raw 覆盖。"
        )
    category_rows = "\n".join(
        f"| {item['name']} | {item['count']} | {_CAPABILITIES.get(item['name'], '结构化金融数据')} |"
        for item in catalog["categories"]
    )
    return f"""# myfund harness 金融数据轻量索引（自动生成）

> 请勿手改；版本 `{catalog["inventory_hash"]}`，生成时间 {catalog["generated_at"]}（Asia/Shanghai）。
> 数据源：仓库内 OpenAPI 基线 + fin-data 当前代码路由 + 经核验的 243 调用名清单；只注入顶层能力，不注入全量 schema。
> 公共 HTTP 前缀是 `{FINDATA_API_PREFIX}`；`{TUSHARE_API_PREFIX}` 是同一 handler 的过渡别名。

## 使用规则

1. 高频场景优先用专用工具：`quote_*`、`kline_*`、`web_quote`、`stock_dossier`、`moneyflow`、`fina_*`、`research`、`news`、`fund_*`、`ifund_*`。
2. 不确定能力时先调用 `data_index_search` 做语义检索；它按用途、标签、参数和路径返回少量候选，不挂载全量 schema。
3. 需要浏览分类时调用 `fin_data_catalog`：无参数看分类；`group` 或 `keyword` 展开，单次返回不超过 2KB。
4. 索引给出路径后才用 `fin_data_query`；它只允许本地索引中的 GET，并做 OpenAPI 成员校验。404/禁写/自动化开关拒绝均为结构化错误，禁止反复猜路径。
5. 所有内部路径仅用于工具参数，不得在面向用户的答案中展示；不得调用 admin/任务触发/写入端点。

## 工作流画布已改走开放库的读取

画布里已经逐列核对过的只读条目，路径是 `GET /v1/datasets/{{id}}/rows`，A 股实时是 `GET /v1/realtime/rt_k`。小数保持上游原类型。不带代码的全量列表、指数、港股、美股、周线月线、ETF、贵金属、组合写入、筛选、模拟盘、转融资、集合竞价、转债利率和转股结果、期权日线和分钟、期货周月线、带 exchange 的涨跌停列表、带 SSE 的转债基础查询、hk_ggt 仍用下面的 fin-data 路径。`fin_data_query` 的索引仍保留这些旧路径。

## Tushare 覆盖（{counts['tushare_calls']} 调用名 / {counts['tushare_paths']} 路径）

| 分类 | 调用名数 | 代表能力 |
|---|---:|---|
{category_rows}

口径：{counts['tushare_calls']} 个唯一调用名对应 {counts['tushare_business_paths']} 条清单业务路径，另有 {counts['tushare_diagnostic_paths']} 条补充路径（诊断与银行指标），共 {counts['tushare_paths']}；90 条 `raw` 为 88 GET + 2 POST。`p_save`/`p_delete` 是写操作，普通只读对话和自动化均不可调用。

## 通用查询安全口径

- `fin_data_query` 白名单共 {counts["queryable_get_paths"]} 个真实可查询 GET 成员，其中 {counts["queryable_template_paths"]} 个路径模板支持安全的具体值替换。
- 语义索引覆盖 {counts["semantic_paths"]} 个可查询成员；每项包含作用、关键参数、返回结构要点、示例调用和典型用途标签，OpenAPI 缺失项使用带来源标记的通用回退。
- 已排除 {counts["query_excluded_paths"]} 条：非 `/api/v1/` {counts["query_excluded_non_v1"]} 条、非 GET {counts["query_excluded_non_get"]} 条、admin/任务/执行/配置类 {counts["query_excluded_operational"]} 条、deprecated {counts["query_excluded_deprecated"]} 条。
- 每个成员均显式映射到 `market_quotes`、`financials`、`capital_flows`、`research_news`、`funds_etf`、`catalog_watchlist` 六类开关之一或多个；`general_data_web` 仅控制通用查询工具本身。

## iFund 与自动化

- iFund 只读 11 工具：`ifund_list`、`ifund_search`、`ifund_types`、`ifund_detail`、`ifund_nav`、`ifund_holdings`、`ifund_industry_map`、`ifund_trade_calendar`、`ifund_trade_dates_latest`、`ifund_linkage`、`ifund_health`；归入 `funds_etf` 开关。
- `ifund_ai_analyze` 会写 `fund_ai_analysis`：非只读、自动化不可用。
- 自动化 child 常驻 `data_index_search` + `fin_data_catalog` + `fin_data_query`，以固定小 schema 面获得全部已批准只读数据的动态发现与查询能力；写/交互工具仍不开放。
- 自动化 child 的 `fin_data_query` 除自身受 `general_data_web` 控制外，还按端点分类校验 `market_quotes`、`financials`、`capital_flows`、`research_news`、`funds_etf`、`catalog_watchlist`；普通 invest 对话不受自动化开关影响。

## 一致性状态

- 代码侧：{counts["tushare_paths"]} 条 Tushare 路径（含 raw={counts["raw_paths"]}），catalog 已完整覆盖全部 {counts["queryable_get_paths"]} 个可查询成员。
{runtime_status}
{deployment_status}

{render_deprecated_section(catalog)}
生成命令：`cd services/invstbot && .venv/bin/python scripts/generate_fin_data_index.py`
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--openapi", type=Path, default=DEFAULT_OPENAPI)
    parser.add_argument("--catalog-output", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--index-output", type=Path, default=DEFAULT_INDEX)
    parser.add_argument(
        "--freeze-manifest",
        type=Path,
        help="将 --manifest 净化为仓库内稳定 Markdown 输入",
    )
    parser.add_argument(
        "--freeze-openapi",
        type=Path,
        help="将 --openapi 净化为仓库内稳定 JSON 输入",
    )
    parser.add_argument(
        "--generated-at",
        default="",
        help="覆盖产物时间；默认由核验日期/基线时间确定，以保证可复现",
    )
    return parser.parse_args()


def _source_label(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return path.name


def _stable_generated_at(verified: str, captured_at: str) -> str:
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", verified):
        return f"{verified}T00:00:00+08:00"
    if captured_at:
        return captured_at
    raise ValueError("manifest/openapi baseline lacks a stable inventory timestamp")


def main() -> int:
    args = parse_args()
    entries, verified = parse_manifest(args.manifest)
    code_paths = scan_tushare_routes(FIN_DATA_DIR)
    deprecated_paths = scan_deprecated_routes(FIN_DATA_DIR)
    baseline_paths, captured_at = load_openapi_baseline(args.openapi)
    generated_at = args.generated_at.strip() or _stable_generated_at(
        verified, captured_at
    )
    if args.freeze_manifest:
        write_manifest_baseline(args.freeze_manifest, entries, verified)
    if args.freeze_openapi:
        write_openapi_baseline(
            args.freeze_openapi,
            baseline_paths,
            captured_at or generated_at,
        )
    catalog = build_catalog(
        entries,
        verified,
        code_paths,
        baseline_paths,
        generated_at=generated_at,
        manifest_source=_source_label(args.manifest),
        openapi_source=_source_label(args.openapi),
        deprecated_paths=deprecated_paths,
    )
    args.catalog_output.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    args.index_output.write_text(render_index(catalog), encoding="utf-8")
    counts = catalog["counts"]
    print(
        "generated "
        f"calls={counts['tushare_calls']} paths={counts['tushare_paths']} "
        f"raw={counts['raw_paths']} hash={catalog['inventory_hash']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
