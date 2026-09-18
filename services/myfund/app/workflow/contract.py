"""加载工作流节点契约（ADR-0001：单一事实源）。

契约文件是前后端共同的真相：后端在导入期读取并冻结为常量；前端由
``apps/myfund-web/scripts/sync-workflow-contract.mjs`` 生成同构副本并用测试比对。
这里只做结构自检，不做业务校验——业务规则仍在 ``parse_workflow`` / ``validate_node``。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import MappingProxyType
from typing import Any

CONTRACT_PATH = (
    Path(__file__).resolve().parent.parent.parent
    / "contracts"
    / "workflow-node-contract.json"
)
SUPPORTED_SCHEMA_VERSIONS = frozenset({1})
NODE_CATEGORIES = frozenset({"material", "sentinel", "harness", "sink"})


class ContractError(RuntimeError):
    """契约文件缺失、无法解析或结构不自洽。启动期即失败，避免带病运行。"""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ContractError(f"workflow-node-contract: {message}")


def _str_list(value: Any, where: str) -> tuple[str, ...]:
    _require(isinstance(value, list), f"{where} 必须是数组")
    _require(
        all(isinstance(item, str) and item for item in value),
        f"{where} 只能包含非空字符串",
    )
    _require(len(set(value)) == len(value), f"{where} 含重复项")
    return tuple(value)


def validate_contract(raw: dict[str, Any]) -> None:
    _require(isinstance(raw, dict), "顶层必须是对象")
    _require(
        raw.get("schema_version") in SUPPORTED_SCHEMA_VERSIONS,
        f"schema_version 仅支持 {sorted(SUPPORTED_SCHEMA_VERSIONS)}",
    )
    graph = raw.get("graph")
    _require(
        isinstance(graph, dict)
        and isinstance(graph.get("version"), int)
        and isinstance(graph.get("mode"), str),
        "graph.version / graph.mode 缺失",
    )
    port_types = set(_str_list(raw.get("port_types"), "port_types"))
    node_types = raw.get("node_types")
    _require(isinstance(node_types, dict) and node_types, "node_types 必须是非空对象")
    for name, spec in node_types.items():
        where = f"node_types.{name}"
        _require(isinstance(spec, dict), f"{where} 必须是对象")
        _require(spec.get("category") in NODE_CATEGORIES, f"{where}.category 非法")
        if "lowering" in spec:
            _require(
                spec["lowering"] == "tech_snapshot_chain", f"{where}.lowering 未知策略"
            )
            schema = spec.get("data_schema")
            _require(
                isinstance(schema, dict)
                and schema.get("type") == "object"
                and schema.get("additionalProperties") is False
                and isinstance(schema.get("properties"), dict),
                f"{where}.data_schema 缺失或无效",
            )
            required = _str_list(
                schema.get("required"), f"{where}.data_schema.required"
            )
            _require(
                set(required) <= set(schema["properties"]),
                f"{where}.required 引用了未知项",
            )

        _require(
            isinstance(spec.get("singleton"), bool), f"{where}.singleton 必须是布尔"
        )
        _require(isinstance(spec.get("palette"), bool), f"{where}.palette 必须是布尔")
        ports = spec.get("ports")
        _require(isinstance(ports, dict), f"{where}.ports 必须是对象")
        for side in ("inputs", "outputs"):
            values = set(_str_list(ports.get(side), f"{where}.ports.{side}"))
            _require(values <= port_types, f"{where}.ports.{side} 含未声明端口类型")
        accepts = _str_list(spec.get("accepts_from"), f"{where}.accepts_from")
        _require(
            set(accepts) <= set(node_types), f"{where}.accepts_from 引用了未知节点类型"
        )
        # 有上游的节点必须声明至少一个输入端口，否则前端无处落线。
        _require(
            not accepts or bool(ports.get("inputs")),
            f"{where} 声明了 accepts_from 却没有输入端口",
        )
    sentinel = raw.get("sentinel")
    _require(isinstance(sentinel, dict), "sentinel 必须是对象")
    sentinel_types = set(_str_list(sentinel.get("types"), "sentinel.types"))
    _require(sentinel_types <= set(node_types), "sentinel.types 引用了未知节点类型")
    listed_sentinels = {
        name for name, spec in node_types.items() if spec.get("category") == "sentinel"
    }
    _require(
        listed_sentinels == sentinel_types,
        "category=sentinel 必须与 sentinel.types 一致",
    )
    ops = set(_str_list(sentinel.get("ops"), "sentinel.ops"))
    _require(
        set(_str_list(sentinel.get("compare_field_ops"), "sentinel.compare_field_ops"))
        <= ops,
        "sentinel.compare_field_ops 必须是 ops 的子集",
    )
    by_type = sentinel.get("ops_by_value_type")
    _require(isinstance(by_type, dict) and by_type, "sentinel.ops_by_value_type 缺失")
    for value_type, items in by_type.items():
        _require(
            set(_str_list(items, f"sentinel.ops_by_value_type.{value_type}")) <= ops,
            f"sentinel.ops_by_value_type.{value_type} 超出 ops",
        )
    _str_list(sentinel.get("field_roles"), "sentinel.field_roles")
    _str_list(sentinel.get("watch_actions"), "sentinel.watch_actions")
    _require(
        isinstance(sentinel.get("gate_on_miss"), str), "sentinel.gate_on_miss 缺失"
    )
    watch = sentinel.get("watch")
    _require(isinstance(watch, dict), "sentinel.watch 必须是对象")
    for key in (
        "min_interval_sec",
        "default_interval_sec",
        "default_cooldown_sec",
        "daily_limit_max",
    ):
        _require(
            isinstance(watch.get(key), int) and watch[key] >= 0,
            f"sentinel.watch.{key} 必须是非负整数",
        )
    _require(
        watch["default_interval_sec"] >= watch["min_interval_sec"],
        "sentinel.watch.default_interval_sec 不能小于 min_interval_sec",
    )
    _require(
        watch.get("default_action") in set(sentinel["watch_actions"]),
        "sentinel.watch.default_action 必须是 watch_actions 之一",
    )
    _require(
        isinstance(sentinel.get("script_default_timeout_sec"), int)
        and sentinel["script_default_timeout_sec"] > 0,
        "sentinel.script_default_timeout_sec 必须是正整数",
    )
    _validate_data_api(raw.get("data_api"))
    _str_list(raw.get("notify_channels"), "notify_channels")
    _str_list(raw.get("output_formats"), "output_formats")


def _validate_data_api(section: Any) -> None:
    _require(isinstance(section, dict), "data_api 必须是对象")
    prefix = section.get("path_prefix")
    _require(
        isinstance(prefix, str) and prefix.startswith("/") and prefix.endswith("/"),
        "data_api.path_prefix 必须以 / 开头并以 / 结尾",
    )
    for key in ("path_segment_pattern", "path_param_pattern"):
        pattern = section.get(key)
        _require(isinstance(pattern, str) and pattern, f"data_api.{key} 缺失")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ContractError(
                f"workflow-node-contract: data_api.{key} 非法正则: {exc}"
            ) from exc
    _require(
        re.compile(section["path_param_pattern"]).groups == 1,
        "data_api.path_param_pattern 必须恰好捕获参数名一个分组",
    )
    segment_re = re.compile(section["path_segment_pattern"])
    for seg in _str_list(section.get("deny_segments"), "data_api.deny_segments"):
        _require(
            bool(segment_re.fullmatch(seg)),
            f"data_api.deny_segments.{seg} 不是合法路径段",
        )
    for key in ("post_allow_exact", "post_allow_prefixes"):
        for path in _str_list(section.get(key), f"data_api.{key}"):
            _require(
                path.startswith(prefix), f"data_api.{key} 条目必须位于 path_prefix 之下"
            )
            _require(
                "{" not in path and "}" not in path, f"data_api.{key} 条目不得含模板段"
            )
    _require(
        all(path.endswith("/") for path in section["post_allow_prefixes"]),
        "data_api.post_allow_prefixes 条目必须以 / 结尾",
    )
    inference = section.get("path_param_inference")
    _require(
        isinstance(inference, dict) and inference, "data_api.path_param_inference 缺失"
    )
    seen: set[str] = set()
    for kind, names in inference.items():
        _require(
            kind in {"security", "date"},
            f"data_api.path_param_inference.{kind} 未知推断类别",
        )
        items = set(_str_list(names, f"data_api.path_param_inference.{kind}"))
        _require(not (items & seen), "data_api.path_param_inference 参数名跨类别重复")
        seen |= items


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ContractError(f"契约文件缺失：{path}") from exc
    except ValueError as exc:
        raise ContractError(f"契约文件不是合法 JSON：{path}: {exc}") from exc
    validate_contract(raw)
    return raw


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    return value


CONTRACT = _freeze(load_contract())

GRAPH_VERSION: int = CONTRACT["graph"]["version"]
GRAPH_MODE: str = CONTRACT["graph"]["mode"]
PORT_TYPES: tuple[str, ...] = CONTRACT["port_types"]
# 顺序即前端面板顺序；集合形式供成员判断。
NODE_TYPES: tuple[str, ...] = tuple(CONTRACT["node_types"])
ALLOWED_NODE_TYPES = frozenset(NODE_TYPES)
LOWERED_NODE_TYPES = frozenset(
    name for name in NODE_TYPES if CONTRACT["node_types"][name].get("lowering")
)
EXECUTABLE_NODE_TYPES = tuple(
    name for name in NODE_TYPES if name not in LOWERED_NODE_TYPES
)
SENTINEL_TYPES = frozenset(CONTRACT["sentinel"]["types"])
OPS = frozenset(CONTRACT["sentinel"]["ops"])
COMPARE_FIELD_OPS = frozenset(CONTRACT["sentinel"]["compare_field_ops"])
FIELD_ROLES = frozenset(CONTRACT["sentinel"]["field_roles"])
WATCH_ACTIONS = frozenset(CONTRACT["sentinel"]["watch_actions"])
GATE_ON_MISS: str = CONTRACT["sentinel"]["gate_on_miss"]
WATCH_MIN_INTERVAL_SEC: int = CONTRACT["sentinel"]["watch"]["min_interval_sec"]
WATCH_DEFAULT_COOLDOWN_SEC: int = CONTRACT["sentinel"]["watch"]["default_cooldown_sec"]
WATCH_DAILY_LIMIT_MAX: int = CONTRACT["sentinel"]["watch"]["daily_limit_max"]
SCRIPT_DEFAULT_TIMEOUT_SEC: int = CONTRACT["sentinel"]["script_default_timeout_sec"]
FIN_PATH_PREFIX: str = CONTRACT["data_api"]["path_prefix"]
FIN_PATH_SEGMENT_PATTERN: str = CONTRACT["data_api"]["path_segment_pattern"]
FIN_PATH_PARAM_PATTERN: str = CONTRACT["data_api"]["path_param_pattern"]
FIN_DENY_SEGMENTS = frozenset(CONTRACT["data_api"]["deny_segments"])
FIN_POST_ALLOW_EXACT = frozenset(CONTRACT["data_api"]["post_allow_exact"])
FIN_POST_ALLOW_PREFIXES: tuple[str, ...] = CONTRACT["data_api"]["post_allow_prefixes"]
FIN_SECURITY_PARAM_NAMES = frozenset(
    CONTRACT["data_api"]["path_param_inference"]["security"]
)
FIN_DATE_PARAM_NAMES = frozenset(CONTRACT["data_api"]["path_param_inference"]["date"])
NOTIFY_CHANNELS = frozenset(CONTRACT["notify_channels"])
OUTPUT_FORMATS = frozenset(CONTRACT["output_formats"])
