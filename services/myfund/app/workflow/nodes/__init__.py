"""按契约 ``node_types`` 自动发现节点模块并登记 ``HANDLER``。

新增节点类型的步骤：契约 JSON 加类型 → 建 ``nodes/<type>.py`` 并定义 ``HANDLER``
（``NodeHandler`` 子类实例，``type`` 与文件名一致）。缺模块 / ``type`` 不匹配在导入期
即报错，``tests/test_workflow_nodes_registry.py`` 与契约测试共同守护。
"""

from __future__ import annotations

from importlib import import_module
from types import MappingProxyType

from ..contract import EXECUTABLE_NODE_TYPES as NODE_TYPES
from ..contract import LOWERED_NODE_TYPES
from .base import MaterialOutcome, NodeHandler, join_material_lines

__all__ = [
    "HANDLERS",
    "MaterialOutcome",
    "NodeHandler",
    "handler",
    "join_material_lines",
    "material_types",
]


def _discover() -> MappingProxyType[str, NodeHandler]:
    found: dict[str, NodeHandler] = {}
    for name in NODE_TYPES:
        try:
            module = import_module(f"{__name__}.{name}")
        except ModuleNotFoundError as exc:
            if exc.name != f"{__name__}.{name}":
                raise
            raise RuntimeError(
                f"契约节点类型 {name!r} 缺少实现模块 app/workflow/nodes/{name}.py"
            ) from exc
        candidate = getattr(module, "HANDLER", None)
        if not isinstance(candidate, NodeHandler) or candidate.type != name:
            raise RuntimeError(
                f"app/workflow/nodes/{name}.py 必须定义 HANDLER（NodeHandler 子类实例，type={name!r}）"
            )
        found[name] = candidate
    return MappingProxyType(found)


HANDLERS: MappingProxyType[str, NodeHandler] = _discover()


def handler(node_type: str) -> NodeHandler:
    try:
        return HANDLERS[node_type]
    except KeyError:
        raise KeyError(f"未知节点类型 {node_type!r}") from None


def material_types() -> tuple[str, ...]:
    """契约 ``category == material`` 的类型，按 ``NodeHandler.material_order``（再按契约键序）。

    取数与注入提示词都按这个顺序：因子材料先于数据接口材料是既有产品行为。
    """
    from ..registry import REGISTRY

    ordered = [
        spec.type
        for spec in REGISTRY.values()
        if spec.category == "material" and spec.type not in LOWERED_NODE_TYPES
    ]
    return tuple(
        sorted(
            ordered,
            key=lambda name: (HANDLERS[name].material_order, ordered.index(name)),
        )
    )
