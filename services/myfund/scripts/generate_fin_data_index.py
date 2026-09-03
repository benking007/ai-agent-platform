#!/usr/bin/env python3
"""Generate myfund's compact fin-data prompt index and runtime catalogue.

The Tushare call inventory comes from the reviewed 243-row manifest.  Route
membership comes from the current fin-data Python sources, while the cached
OpenAPI document contributes the existing non-Tushare surface.  This lets the
generated catalogue describe code that has not yet been loaded by the process
on port 8000 without treating that old process as authoritative.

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
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

SERVICE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
FIN_DATA_DIR = REPO_ROOT / "services" / "fin_data"
DEFAULT_OPENAPI = SERVICE_DIR / "scripts" / "fin_data_openapi_baseline.json"
DEFAULT_CATALOG = SERVICE_DIR / "FIN_DATA_CATALOG.json"
DEFAULT_INDEX = SERVICE_DIR / "FIN_DATA_INDEX.md"
DEFAULT_MANIFEST = SERVICE_DIR / "scripts" / "fin_data_manifest.md"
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

_ROW_RE = re.compile(r"^\|\s*(\d+)\s*\|")
_CALL_RE = re.compile(r"`pro\.([A-Za-z0-9_]+)")
_PATH_RE = re.compile(r"`?(GET|POST)\s+(/api/v1/[^`<\s]+)", re.IGNORECASE)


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
            {"method": method.lower(), "path": route}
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
                "is_raw": any("/tushare/raw/" in item["path"] for item in endpoints),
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
                if not full.startswith("/api/v1/tushare/"):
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
        route = f"/api/v1/tushare/raw/{call_name}"
        paths[route] = {
            "methods": [method],
            "tags": ["Tushare 全量透传"],
            "source": str(extended.relative_to(REPO_ROOT)),
        }
    for record in paths.values():
        record["methods"].sort()
    return dict(sorted(paths.items()))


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
            paths[route] = {
                "methods": methods,
                "summary": summary,
                "tags": tags,
                "source": "openapi-baseline",
            }
    return dict(sorted(paths.items())), captured_at


def write_openapi_baseline(
    path: Path, records: dict[str, dict[str, Any]], captured_at: str
) -> None:
    """Write only stable route metadata needed by the generator/runtime index."""
    payload = {
        "schema_version": 1,
        "captured_at": captured_at,
        "paths": {
            route: {
                "methods": sorted(set(record.get("methods") or [])),
                "summary": str(record.get("summary") or ""),
                "tags": sorted(set(record.get("tags") or [])),
            }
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
    if route.startswith("/api/v1/composite/stock-dossier"):
        return ["market_quotes", "financials", "capital_flows"]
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


def build_catalog(
    entries: list[dict[str, Any]],
    verified: str,
    code_paths: dict[str, dict[str, Any]],
    baseline_paths: dict[str, dict[str, Any]],
    *,
    generated_at: str,
    manifest_source: str = "scripts/fin_data_manifest.md",
    openapi_source: str = "scripts/fin_data_openapi_baseline.json",
) -> dict[str, Any]:
    manifest_paths = {
        endpoint["path"] for entry in entries for endpoint in entry["endpoints"]
    }
    if not manifest_paths.issubset(code_paths):
        missing = sorted(manifest_paths - set(code_paths))
        raise ValueError(f"manifest paths absent from code-side routes: {missing[:8]}")
    diagnostic_paths = sorted(set(code_paths) - manifest_paths)
    if (
        len(manifest_paths) != 245
        or len(code_paths) != 247
        or len(diagnostic_paths) != 2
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
        merged[route] = dict(record)
    path_records: dict[str, dict[str, Any]] = {}
    query_endpoints: list[dict[str, Any]] = []
    excluded = Counter()
    for route, record in sorted(merged.items()):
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
        path_records[route] = {
            "methods": ["get"],
            "source_methods": source_methods,
            "automation_groups": groups,
            "call_names": call_names,
            "categories": categories,
            "title": title,
            "is_tushare": route.startswith("/api/v1/tushare/"),
            "is_raw": "/api/v1/tushare/raw/" in route,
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
                "is_tushare": route.startswith("/api/v1/tushare/"),
                "is_raw": "/api/v1/tushare/raw/" in route,
                "is_template": "{" in route,
            }
        )

    normalized = json.dumps(
        {
            "entries": entries,
            "query_endpoints": query_endpoints,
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

    runtime_tushare = sum(
        route.startswith("/api/v1/tushare/") for route in baseline_paths
    )
    runtime_raw = sum("/api/v1/tushare/raw/" in route for route in baseline_paths)
    raw_paths = [route for route in code_paths if "/api/v1/tushare/raw/" in route]
    raw_get = sum("get" in code_paths[route]["methods"] for route in raw_paths)
    raw_post = sum("post" in code_paths[route]["methods"] for route in raw_paths)
    return {
        "schema_version": 2,
        "generated_at": generated_at,
        "inventory_verified_at": verified,
        "inventory_hash": version_hash,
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
            "query_excluded_paths": sum(excluded.values()),
            "query_excluded_non_v1": excluded["non_v1"],
            "query_excluded_non_get": excluded["non_get"],
            "query_excluded_operational": excluded["operational"],
        },
        "diagnostic_paths": diagnostic_paths,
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
            "快照，再运行本生成器核对 247/90。"
        )
    category_rows = "\n".join(
        f"| {item['name']} | {item['count']} | {_CAPABILITIES.get(item['name'], '结构化金融数据')} |"
        for item in catalog["categories"]
    )
    return f"""# myfund harness 金融数据轻量索引（自动生成）

> 请勿手改；版本 `{catalog["inventory_hash"]}`，生成时间 {catalog["generated_at"]}（Asia/Shanghai）。
> 数据源：仓库内 OpenAPI 基线 + fin-data 当前代码路由 + 经核验的 243 调用名清单；只注入顶层能力，不注入全量 schema。

## 使用规则

1. 高频场景优先用专用工具：`quote_*`、`kline_*`、`web_quote`、`stock_dossier`、`moneyflow`、`fina_*`、`research`、`news`、`fund_*`、`ifund_*`。
2. 不确定能力时调用 `fin_data_catalog`：无参数看分类；`group` 或 `keyword` 展开，单次返回不超过 2KB。
3. catalog 给出路径后才用 `fin_data_query`；它只允许本地索引中的 GET，并做 OpenAPI 成员校验。404/禁写/自动化开关拒绝均为结构化错误，禁止反复猜路径。
4. 所有内部路径仅用于工具参数，不得在面向用户的答案中展示；不得调用 admin/任务触发/写入端点。

## Tushare 覆盖（243 调用名 / 247 路径）

| 分类 | 调用名数 | 代表能力 |
|---|---:|---|
{category_rows}

口径：243 个唯一调用名对应 245 条业务路径，另有 2 条诊断路径，共 247；90 条 `raw` 为 88 GET + 2 POST。`p_save`/`p_delete` 是写操作，普通只读对话和自动化均不可调用。

## 通用查询安全口径

- `fin_data_query` 白名单共 {counts["queryable_get_paths"]} 个真实可查询 GET 成员，其中 {counts["queryable_template_paths"]} 个路径模板支持安全的具体值替换。
- 已排除 {counts["query_excluded_paths"]} 条：非 `/api/v1/` {counts["query_excluded_non_v1"]} 条、非 GET {counts["query_excluded_non_get"]} 条、admin/任务/执行/配置类 {counts["query_excluded_operational"]} 条。
- 每个成员均显式映射到 `market_quotes`、`financials`、`capital_flows`、`research_news`、`funds_etf`、`catalog_watchlist` 六类开关之一或多个；`general_data_web` 仅控制通用查询工具本身。

## iFund 与自动化

- iFund 只读 11 工具：`ifund_list`、`ifund_search`、`ifund_types`、`ifund_detail`、`ifund_nav`、`ifund_holdings`、`ifund_industry_map`、`ifund_trade_calendar`、`ifund_trade_dates_latest`、`ifund_linkage`、`ifund_health`；归入 `funds_etf` 开关。
- `ifund_ai_analyze` 会写 `fund_ai_analysis`：非只读、自动化不可用。
- 自动化 child 的 `fin_data_query` 除自身受 `general_data_web` 控制外，还按端点分类校验 `market_quotes`、`financials`、`capital_flows`、`research_news`、`funds_etf`、`catalog_watchlist`；普通 invest 对话不受这些自动化开关影响。

## 一致性状态

- 代码侧：{counts["tushare_paths"]} 条 Tushare 路径（含 raw={counts["raw_paths"]}），catalog 已完整覆盖全部 {counts["queryable_get_paths"]} 个可查询成员。
{runtime_status}
{deployment_status}

生成命令：`cd services/myfund && .venv/bin/python scripts/generate_fin_data_index.py`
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
    baseline_paths, captured_at = load_openapi_baseline(args.openapi)
    if args.freeze_manifest:
        write_manifest_baseline(args.freeze_manifest, entries, verified)
    if args.freeze_openapi:
        write_openapi_baseline(args.freeze_openapi, baseline_paths, captured_at)
    generated_at = args.generated_at.strip() or _stable_generated_at(
        verified, captured_at
    )
    catalog = build_catalog(
        entries,
        verified,
        code_paths,
        baseline_paths,
        generated_at=generated_at,
        manifest_source=_source_label(args.manifest),
        openapi_source=_source_label(args.openapi),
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
