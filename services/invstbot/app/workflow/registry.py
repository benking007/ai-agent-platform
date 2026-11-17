"""节点注册表：契约里的每种节点类型实例化为一个 ``NodeSpec``。

Phase 1-A 承接「身份 + 端口 + 连线合法性」。Phase 1-C 的校验 / 编译 / 取数钩子在
``app.workflow.nodes`` 的 ``NodeHandler`` 上，不往 ``NodeSpec`` 堆行为——注册表保持
纯数据，执行器按类型问 ``HANDLERS[type]``。
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from .contract import CONTRACT, NODE_TYPES


@dataclass(frozen=True, slots=True)
class NodeSpec:
    type: str
    category: str
    singleton: bool
    palette: bool
    input_ports: tuple[str, ...]
    output_ports: tuple[str, ...]
    accepts_from: frozenset[str]

    def accepts(self, upstream_type: str) -> bool:
        return upstream_type in self.accepts_from


def _build_registry() -> MappingProxyType[str, NodeSpec]:
    specs: dict[str, NodeSpec] = {}
    for name in NODE_TYPES:
        raw = CONTRACT["node_types"][name]
        specs[name] = NodeSpec(
            type=name,
            category=raw["category"],
            singleton=raw["singleton"],
            palette=raw["palette"],
            input_ports=tuple(raw["ports"]["inputs"]),
            output_ports=tuple(raw["ports"]["outputs"]),
            accepts_from=frozenset(raw["accepts_from"]),
        )
    return MappingProxyType(specs)


REGISTRY: MappingProxyType[str, NodeSpec] = _build_registry()
ALLOWED_EDGES: frozenset[tuple[str, str]] = frozenset(
    (upstream, spec.type)
    for spec in REGISTRY.values()
    for upstream in spec.accepts_from
)


def node_spec(node_type: str) -> NodeSpec | None:
    return REGISTRY.get(node_type)


def edge_allowed(source_type: str, target_type: str) -> bool:
    """连线合法性的唯一判定点：目标节点是否声明接受该上游类型。"""
    spec = REGISTRY.get(target_type)
    return spec is not None and spec.accepts(source_type)


def port_compatible(source_type: str, target_type: str) -> bool:
    """前端画布的端口兼容规则（同一契约的另一种投影），供一致性测试与文档使用。"""
    src, dst = REGISTRY.get(source_type), REGISTRY.get(target_type)
    if src is None or dst is None:
        return False
    return any(port in dst.input_ports for port in src.output_ports)


def singleton_types() -> frozenset[str]:
    return frozenset(spec.type for spec in REGISTRY.values() if spec.singleton)


def palette_types() -> tuple[str, ...]:
    return tuple(spec.type for spec in REGISTRY.values() if spec.palette)
