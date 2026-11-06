"""请求 query 参数兼容中间件：值归一 + 按端点的参数名归一。

只改 query，不改 body；中间件异常时原样放行。改写发生时写
``X-Param-Compat`` 响应头并打一行结构化日志，不改业务响应体。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode

from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.types import ASGIApp

from app.tushare_brand import branded_path_aliases

_log = logging.getLogger("fin-data.param_compat")

PARAM_COMPAT_HEADER = "X-Param-Compat"

EXEMPT_PATHS = frozenset(
    {
        "/api/v1/composite/stock-signals",
        *branded_path_aliases("/api/v1/tushare/flow/hsgt/hold"),
        *branded_path_aliases("/api/v1/tushare/fund/portfolio"),
    }
)

ENUM_PARAM_NAMES = frozenset(
    {
        "direction",
        "exchange",
        "factor",
        "factors",
        "level",
        "market",
        "market_type",
        "preset",
        "source",
        "sources",
        "strategy",
        "strategies",
        "type",
        "types",
    }
)
CODE_PARAM_NAMES = frozenset(
    {
        "code",
        "codes",
        "hk_code",
        "info_code",
        "infocode",
        "symbol",
        "symbols",
        "ts_code",
        "tscode",
    }
)
DATE_PARAM_NAMES = frozenset(
    {
        "date",
        "end_date",
        "period",
        "start_date",
        "trade_date",
    }
)

_CODE_SUFFIX_RE = re.compile(
    r"^(?P<body>.+)(?P<dot>\.)(?P<sfx>SH|SZ|BJ|HK)$",
    re.IGNORECASE,
)
_DATE_EQ_RE = re.compile(r"^(\d{4})[-/](\d{2})[-/](\d{2})$")
_DATE_DESC_RE = re.compile(
    r"YYYYMMDD|YYYY-MM-DD|YYYY/MM/DD|交易日|公告日|上市日|发布日|报告期|季度末日",
    re.IGNORECASE,
)
_ALIAS_TARGET_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*的(?:旧版)?(?:兼容)?别名")
_ALIAS_HINT_RE = re.compile(r"兼容别名|别名|\balias\b", re.IGNORECASE)
_COMPACT_RE = re.compile(r"[^a-z0-9]")
_MULTI_US_RE = re.compile(r"_+")


def _norm_path(path: str) -> str:
    if not path:
        return "/"
    stripped = path.rstrip("/")
    return stripped or "/"


def is_open_data_path(path: str) -> bool:
    """严格开放接口按现有大小写规则匹配，不参与旧参数兼容。"""
    path = _norm_path(path)
    return path == "/api/open-data" or path.startswith("/api/open-data/")


def _compact_name(name: str) -> str:
    return _COMPACT_RE.sub("", name.lower())


_DATE_COMPACT_NAMES = frozenset(_compact_name(n) for n in DATE_PARAM_NAMES)


def _is_code_family(name: str) -> bool:
    return _compact_name(name) in CODE_PARAM_NAMES


def _is_date_param(name: str, description: str | None = None) -> bool:
    """日期类：集合名 / 后缀 _date / camelCase Date / 声明里的日期语义。"""
    key = name.lower()
    compact = _compact_name(name)
    if key in DATE_PARAM_NAMES or compact in _DATE_COMPACT_NAMES:
        return True
    if key.endswith("_date"):
        return True
    if len(name) >= 4 and name.endswith("Date"):
        return True
    if description and _DATE_DESC_RE.search(description):
        return not (key in CODE_PARAM_NAMES or compact in CODE_PARAM_NAMES)
    return False


def classify_param(name: str, description: str | None = None) -> str:
    """按参数名语义分类：enum / code / date / other。"""
    key = name.lower()
    compact = _compact_name(name)
    if _is_date_param(name, description):
        return "date"
    if key in CODE_PARAM_NAMES or compact in CODE_PARAM_NAMES:
        return "code"
    if key in ENUM_PARAM_NAMES or compact in ENUM_PARAM_NAMES:
        return "enum"
    return "other"


def normalize_enum_value(value: str) -> str:
    """名称型枚举：strip + NFKC；逗号分段；空格不改下划线；含数字不改连字符；小写。"""
    text = unicodedata.normalize("NFKC", value.strip())
    if "," in text:
        return ",".join(normalize_enum_value(part) for part in text.split(","))
    return _normalize_one_enum(text)


def _normalize_one_enum(text: str) -> str:
    text = text.strip()
    if any(ch.isdigit() for ch in text):
        return text.lower()
    text = text.replace("-", "_")
    text = _MULTI_US_RE.sub("_", text)
    return text.lower()


def normalize_code_value(value: str) -> str:
    """代码类：不得整体小写；仅把 .sh/.sz/.bj/.hk 后缀统一为大写。"""
    if "," not in value:
        return _normalize_one_code(value)
    parts = value.split(",")
    return ",".join(_normalize_one_code(part) for part in parts)


def _normalize_one_code(raw: str) -> str:
    text = raw.strip()
    if not text:
        return raw if raw == "" else text
    match = _CODE_SUFFIX_RE.match(text)
    if match:
        return f"{match.group('body')}.{match.group('sfx').upper()}"
    return text


def normalize_date_value(value: str) -> str:
    """只归一明显等价日期：去空白后 YYYY-MM-DD / YYYY/MM/DD → YYYYMMDD。"""
    stripped = value.strip()
    match = _DATE_EQ_RE.fullmatch(stripped)
    if match:
        return f"{match.group(1)}{match.group(2)}{match.group(3)}"
    return value


def normalize_value(
    name: str, value: str, description: str | None = None
) -> tuple[str, str | None]:
    """返回 (新值, 规则标记)。值未变时规则为 None。"""
    kind = classify_param(name, description)
    if kind == "enum":
        rewritten = normalize_enum_value(value)
        return rewritten, "lower" if rewritten != value else None
    if kind == "code":
        rewritten = normalize_code_value(value)
        return rewritten, "suffix" if rewritten != value else None
    if kind == "date":
        rewritten = normalize_date_value(value)
        return rewritten, "ymd" if rewritten != value else None
    return value, None


@dataclass
class RouteSpec:
    path: str
    method: str
    names: set[str] = field(default_factory=set)
    descriptions: dict[str, str] = field(default_factory=dict)
    exempt: bool = False


@dataclass
class OpenAPIIndex:
    exact: dict[tuple[str, str], RouteSpec] = field(default_factory=dict)
    templates: list[tuple[re.Pattern[str], str, RouteSpec]] = field(
        default_factory=list
    )

    def lookup(self, path: str, method: str) -> RouteSpec | None:
        key_path = _norm_path(path)
        method_l = method.lower()
        hit = self.exact.get((key_path, method_l))
        if hit is not None:
            return hit
        for regex, meth, spec in self.templates:
            if meth == method_l and regex.match(key_path):
                return spec
        return None


class CompatState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.index: OpenAPIIndex | None = None

    def ensure_loaded(self, app: FastAPI) -> OpenAPIIndex:
        if self.index is not None:
            return self.index
        with self._lock:
            if self.index is None:
                self.index = build_openapi_index(app)
            return self.index


def _deref(node: dict, schema: dict) -> dict:
    if not isinstance(node, dict):
        return {}
    ref = node.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return dict(node)
    cursor: object = schema
    for part in ref[2:].split("/"):
        if not isinstance(cursor, dict) or part not in cursor:
            return dict(node)
        cursor = cursor[part]
    if not isinstance(cursor, dict):
        return dict(node)
    merged = dict(cursor)
    merged.update({key: val for key, val in node.items() if key != "$ref"})
    return merged


def _iter_query_params(
    path_item: dict, operation: dict, schema: dict
) -> Iterable[dict]:
    raw: list[dict] = []
    for item in path_item.get("parameters") or []:
        if isinstance(item, dict):
            raw.append(_deref(item, schema))
    for item in operation.get("parameters") or []:
        if isinstance(item, dict):
            raw.append(_deref(item, schema))
    for param in raw:
        if param.get("in") == "query" and param.get("name"):
            yield param


def _path_regex(path: str) -> re.Pattern[str]:
    pieces = []
    for segment in _norm_path(path).split("/"):
        if segment.startswith("{") and segment.endswith("}") and len(segment) > 2:
            pieces.append(r"[^/]+")
        else:
            pieces.append(re.escape(segment))
    return re.compile("^" + "/".join(pieces) + "$")


def _alias_target(description: str) -> str | None:
    match = _ALIAS_TARGET_RE.search(description or "")
    if match:
        return match.group(1)
    return None


def _is_alias_description(description: str) -> bool:
    return bool(_ALIAS_HINT_RE.search(description or ""))


def build_openapi_index(app: FastAPI) -> OpenAPIIndex:
    schema = app.openapi()
    index = OpenAPIIndex()
    for path, path_item in (schema.get("paths") or {}).items():
        if not isinstance(path_item, dict):
            continue
        norm = _norm_path(path)
        exempt = norm in EXEMPT_PATHS
        for method, operation in path_item.items():
            if method.startswith("x-") or method == "parameters":
                continue
            if not isinstance(operation, dict):
                continue
            names: set[str] = set()
            descriptions: dict[str, str] = {}
            for param in _iter_query_params(path_item, operation, schema):
                name = str(param["name"])
                names.add(name)
                desc = param.get("description")
                if isinstance(desc, str):
                    descriptions[name] = desc
            spec = RouteSpec(
                path=norm,
                method=method.lower(),
                names=names,
                descriptions=descriptions,
                exempt=exempt,
            )
            if "{" in path:
                index.templates.append((_path_regex(path), method.lower(), spec))
            else:
                index.exact[(norm, method.lower())] = spec
    return index


def _singular_plural_peer(name: str, declared: set[str]) -> str | None:
    lower = {item.lower(): item for item in declared}
    if name.lower() in lower:
        return None
    if not name.endswith("s"):
        hit = lower.get(name.lower() + "s")
        return hit
    if name.endswith("ss") or len(name) <= 1:
        return None
    return lower.get(name[:-1].lower())


def _both_singular_plural_declared(name: str, declared: set[str]) -> bool:
    lowers = {item.lower() for item in declared}
    stem = name.lower().removesuffix("s")
    return stem in lowers and (stem + "s") in lowers


def _declared_aliases(spec: RouteSpec) -> dict[str, str]:
    """声明名 → 描述指向的规范名（仅当目标也已声明）。"""
    mapping: dict[str, str] = {}
    for name, desc in spec.descriptions.items():
        target = _alias_target(desc)
        if target and target in spec.names and target != name:
            mapping[name] = target
    return mapping


def _family_canonical(declared_family: list[str], spec: RouteSpec) -> str | None:
    aliases = _declared_aliases(spec)
    pointed = [aliases[name] for name in declared_family if name in aliases]
    if pointed:
        return Counter(pointed).most_common(1)[0][0]
    primaries = [
        name
        for name in declared_family
        if not _is_alias_description(spec.descriptions.get(name, ""))
    ]
    if len(primaries) == 1:
        return primaries[0]
    return None


def _family_has_conflict(declared_family: list[str], spec: RouteSpec) -> bool:
    if len(declared_family) <= 1:
        return False
    canonical = _family_canonical(declared_family, spec)
    if canonical is None:
        return True
    aliases = _declared_aliases(spec)
    for name in declared_family:
        if name == canonical:
            continue
        if aliases.get(name) != canonical:
            return True
    return False


def resolve_declared_name(
    name: str, incoming_names: set[str], spec: RouteSpec | None
) -> str:
    """把未声明写法改成该路径的声明名；不唯一则原样放行。"""
    if spec is None or name in spec.names:
        return name

    exempt_family = spec.exempt and _is_code_family(name)

    if not exempt_family and not _both_singular_plural_declared(name, spec.names):
        peer = _singular_plural_peer(name, spec.names)
        if peer is not None and peer not in incoming_names:
            return peer

    compact = _compact_name(name)
    fuzzy = [item for item in spec.names if _compact_name(item) == compact]
    if len(fuzzy) == 1 and fuzzy[0] not in incoming_names:
        return fuzzy[0]

    if not exempt_family and _is_code_family(name):
        family = [item for item in spec.names if _is_code_family(item)]
        if family and not _family_has_conflict(family, spec):
            canonical = _family_canonical(family, spec)
            if canonical and canonical not in incoming_names and canonical != name:
                return canonical

    return name


def apply_query_compat(
    path: str,
    method: str,
    pairs: list[tuple[str, str]],
    spec: RouteSpec | None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """对一组 query pair 做名归一 + 值归一，返回新 pair 与审计片段。"""
    incoming_names = {key for key, _ in pairs}
    notes: list[str] = []
    renamed: list[tuple[str, str]] = []
    for name, value in pairs:
        new_name = resolve_declared_name(name, incoming_names, spec)
        if new_name != name:
            notes.append(f"{name}->{new_name}")
        renamed.append((new_name, value))

    out: list[tuple[str, str]] = []
    for name, value in renamed:
        desc = spec.descriptions.get(name) if spec is not None else None
        new_value, rule = normalize_value(name, value, desc)
        if rule is not None:
            notes.append(f"{name}={rule}")
        out.append((name, new_value))
    return out, notes


def rewrite_query_string(
    path: str,
    method: str,
    query_string: bytes | str,
    index: OpenAPIIndex | None,
) -> tuple[bytes | None, list[str]]:
    if not query_string:
        return None, []
    raw = (
        query_string.decode("latin-1")
        if isinstance(query_string, (bytes, bytearray))
        else str(query_string)
    )
    pairs = parse_qsl(raw, keep_blank_values=True)
    if not pairs:
        return None, []
    spec = index.lookup(path, method) if index is not None else None
    new_pairs, notes = apply_query_compat(path, method, pairs, spec)
    if not notes:
        return None, []
    encoded = urlencode(new_pairs, doseq=False).encode("utf-8")
    return encoded, notes


def rewrite_scope_query(
    scope: dict, state: CompatState
) -> tuple[bytes | None, list[str]]:
    path = str(scope.get("path") or "")
    method = str(scope.get("method") or "GET")
    query_string = scope.get("query_string", b"") or b""
    app = scope.get("app")
    index = state.ensure_loaded(app) if app is not None else state.index
    return rewrite_query_string(path, method, query_string, index)


class ParamCompatMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, state: CompatState) -> None:
        super().__init__(app)
        self.state = state

    async def dispatch(self, request: Request, call_next):
        if is_open_data_path(request.scope.get("path") or ""):
            return await call_next(request)

        notes: list[str] = []
        try:
            if request.app is not None:
                self.state.ensure_loaded(request.app)
            new_qs, notes = rewrite_scope_query(request.scope, self.state)
            if new_qs is not None:
                request.scope["query_string"] = new_qs
        except Exception:  # noqa: BLE001 - fail open: never break the request
            _log.exception("param_compat rewrite failed; passthrough")
            notes = []

        response = await call_next(request)

        if notes:
            try:
                response.headers[PARAM_COMPAT_HEADER] = ";".join(notes)
                _log.info(
                    json.dumps(
                        {
                            "event": "param_compat",
                            "path": request.scope.get("path"),
                            "method": request.scope.get("method"),
                            "rewrites": notes,
                        },
                        ensure_ascii=False,
                    )
                )
            except Exception:  # noqa: BLE001 - audit must not fail the response
                _log.exception("param_compat audit failed")
        return response


def install_param_compat(app: FastAPI) -> CompatState:
    """按既有 ``app.add_middleware(...)`` 模式挂载，并启动时缓存 OpenAPI。"""
    state = CompatState()
    app.state.param_compat = state
    app.add_middleware(ParamCompatMiddleware, state=state)

    try:
        state.ensure_loaded(app)
    except Exception:  # noqa: BLE001 - cache miss just means later lazy load
        _log.exception("param_compat openapi cache warmup failed")
    return state
