"""节点模块的公共底座（Phase 1-C 第二刀）。

每种契约节点类型对应 ``app/workflow/nodes/<type>.py``，模块内定义一个 ``NodeHandler``
子类实例 ``HANDLER``。``nodes/__init__.py`` 按契约 ``node_types`` 自动导入并登记；
``app.workflow.plan.compile_workflow`` 与 ``app.workflow.kernel`` 只通过下面这组钩子
与节点打交道，不再对类型写 if-ladder：

- ``validate_node(node)``            保存期、连线前：节点自身字段/取值（哨兵字段、路径穿越）。
- ``validate_linked(node, graph)``   保存期、连线后：节点在图里的位置约束（gate 需上游脚本或材料、
                                     提示词必须连输出、材料必须进提示词……）。
- ``compile(node, graph)``           保存期：节点配置 → 运行期 spec（纯数据 dict）。
- ``collect(specs, ...)``            运行期（材料类）：批量取数 → ``MaterialOutcome`` 列表。

产品文案全部留在各节点模块内；这里只放跨类型共享的小工具与数据结构。
"""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

_A_SHARE_CODE_RE = re.compile(r"(?<!\d)(\d{6})(?:\.(SH|SZ))?(?!\d)", re.IGNORECASE)
MATERIAL_LIMIT = 2000
CANCELLED_MESSAGE = "工作流执行已取消"


def as_text(value: Any) -> str:
    """字符串去首尾空白；非字符串一律视为空。"""
    return value.strip() if isinstance(value, str) else ""


def extract_ts_code(text: str) -> str:
    """从提示词正文里取第一个 A 股代码（新轨专用）。"""
    match = _A_SHARE_CODE_RE.search(text or "")
    if not match:
        return ""
    digits, exchange = match.groups()
    if exchange:
        return f"{digits}.{exchange.upper()}"
    return digits


def truncate_material(text: str, limit: int = MATERIAL_LIMIT) -> str:
    compact = str(text or "").strip()
    return compact if len(compact) <= limit else compact[:limit]


def run_coro(coro: Any) -> Any:
    """在同步阶段里跑一个协程；已有事件循环时退到独立线程，避免嵌套 run。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: list[Any] = []

    def worker() -> None:
        try:
            box.append(asyncio.run(coro))
        except BaseException as exc:  # noqa: BLE001 - surface worker failure
            box.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    if box and isinstance(box[0], BaseException):
        raise box[0]
    return box[0]


def raise_if_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise asyncio.CancelledError(CANCELLED_MESSAGE)


@dataclass
class MaterialOutcome:
    """一个材料节点在本次 run 的产出。

    ``line`` 是注入提示词的文本投影（与旧实现逐字一致）；``line is None`` 表示该节点
    的材料并入了另一节点的同一行（全市场筛选把多个因子节点合成一次请求），此时
    ``merged_into`` 指向承载行的下标。``payload`` 是结构化原始返回，只进 node_results。
    """

    spec: dict[str, Any]
    line: str | None
    ok: bool
    reason: str = ""
    payload: Any = None
    as_of: str | None = None
    inferred: dict[str, Any] = field(default_factory=dict)
    merged_into: int | None = None
    duration_ms: float = 0.0
    path: str | None = None


def join_material_lines(
    outcomes: list[MaterialOutcome], all_failed_header: str
) -> str | None:
    """把 outcome 拼回旧实现的材料文本：无行 → None；全失败 → 加统一表头。"""
    carried = [outcome for outcome in outcomes if outcome.line is not None]
    if not carried:
        return None
    lines = [str(outcome.line) for outcome in carried]
    failures = sum(1 for outcome in carried if not outcome.ok)
    if failures == len(lines):
        return all_failed_header + "\n" + "\n".join(lines)
    return "\n".join(lines)


class NodeHandler:
    """节点类型的行为载体；默认钩子均为 no-op，子类按需覆盖。"""

    type: str = ""
    # 材料节点注入提示词时的表头与系统提示补充（非材料类为空）。
    material_prefix: str = ""
    material_system_extra: str = ""
    # 材料阶段的取数与注入顺序（小者先）；新材料类型默认排在既有类型之后。
    material_order: int = 100

    def validate_node(self, node: Mapping[str, Any]) -> None:
        return None

    def validate_linked(self, node: Mapping[str, Any], graph: Any) -> None:
        return None

    def compile(self, node: Mapping[str, Any], graph: Any) -> dict[str, Any]:
        return {"id": str(node.get("id") or "")}

    def collect(
        self,
        specs: list[dict[str, Any]],
        objective: str,
        *,
        cancel_event: threading.Event | None,
        deadline: float,
        tool_timeout_sec: float,
    ) -> list[MaterialOutcome]:
        raise NotImplementedError(f"{self.type} 不是材料节点")

    def join(self, outcomes: list[MaterialOutcome]) -> str | None:
        raise NotImplementedError(f"{self.type} 不是材料节点")
