"""拓扑波次调度（Phase 3）：就绪集按契约 category 优先级拆波。

v1 图（材料不作为哨兵上游）塌缩后的波次顺序等于既有四段：
sentinel → material(data_factor 再 data_api) → harness → sink。
材料→gate 的新图会把材料波插到依赖它的哨兵之前。
branch 的契约 category 是 harness（不进 sentinel.types），材料→branch
只是材料波之后接成稿波，不会拆出第二波哨兵。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .nodes import HANDLERS, material_types
from .plan import NodePlan, WorkflowPlan

CATEGORY_PRIORITY = {
    "sentinel": 0,
    "material": 1,
    "harness": 2,
    "sink": 3,
}


@dataclass(frozen=True)
class Wave:
    category: str
    nodes: tuple[NodePlan, ...]

    @property
    def types(self) -> tuple[str, ...]:
        seen: list[str] = []
        for node in self.nodes:
            if node.type not in seen:
                seen.append(node.type)
        return tuple(seen)


@dataclass(frozen=True)
class RunnerStage:
    kind: str
    stage_name: str
    node_type: str | None = None
    active: bool = True


def schedule_waves(plan: WorkflowPlan) -> tuple[Wave, ...]:
    """就绪节点里先取最高优先级（最小 category 序）的一整波。"""
    remaining = {node.node_id: node for node in plan.nodes}
    predecessors: dict[str, set[str]] = {node_id: set() for node_id in remaining}
    for source, dests in plan.graph.adjacency.items():
        for dest in dests:
            if dest in predecessors and source in remaining:
                predecessors[dest].add(source)
    waves: list[Wave] = []
    while remaining:
        ready = [
            node
            for node_id, node in remaining.items()
            if not (predecessors[node_id] & remaining.keys())
        ]
        if not ready:
            # 防御：拓扑序已在编译期拒绝环，这里不应发生。
            ready = list(remaining.values())
        min_pri = min(CATEGORY_PRIORITY.get(node.category, 99) for node in ready)
        chosen = [node for node in ready if CATEGORY_PRIORITY.get(node.category, 99) == min_pri]
        order = {node.node_id: index for index, node in enumerate(plan.nodes)}
        chosen.sort(key=lambda node: order[node.node_id])
        waves.append(Wave(category=chosen[0].category, nodes=tuple(chosen)))
        for node in chosen:
            remaining.pop(node.node_id, None)
    return _collapse_consecutive(waves)


def _collapse_consecutive(waves: Iterable[Wave]) -> tuple[Wave, ...]:
    collapsed: list[Wave] = []
    for wave in waves:
        if collapsed and collapsed[-1].category == wave.category:
            collapsed[-1] = Wave(
                category=wave.category, nodes=collapsed[-1].nodes + wave.nodes
            )
        else:
            collapsed.append(wave)
    return tuple(collapsed)


def classic_stage_names(plan: WorkflowPlan) -> tuple[str, ...]:
    """给测试用：塌缩后的 runner stage 名序列。"""
    return tuple(stage.stage_name for stage in iter_runner_stages(plan, trigger="manual"))


def is_classic_v1_pipeline(plan: WorkflowPlan) -> bool:
    """材料节点都不被哨兵当成上游时，波次即四段管线。"""
    sentinel_ids = {node.node_id for node in plan.of_category("sentinel")}
    material_ids = {node.node_id for node in plan.of_category("material")}
    for source, dests in plan.graph.adjacency.items():
        if source in material_ids and any(dest in sentinel_ids for dest in dests):
            return False
    return True


def iter_runner_stages(
    plan: WorkflowPlan, *, trigger: str, watch_active_materials: bool = False
) -> tuple[RunnerStage, ...]:
    from .kernel import material_stage_name

    material_active = trigger != "watch" or watch_active_materials
    stages: list[RunnerStage] = []
    for wave in schedule_waves(plan):
        if wave.category == "sentinel":
            stages.append(RunnerStage(kind="sentinels", stage_name="sentinel"))
        elif wave.category == "material":
            present = {node.type for node in wave.nodes}
            for node_type in material_types():
                if node_type in present:
                    stages.append(
                        RunnerStage(
                            kind="material",
                            stage_name=material_stage_name(node_type),
                            node_type=node_type,
                            active=material_active,
                        )
                    )
        elif wave.category == "harness":
            stages.append(RunnerStage(kind="render", stage_name="render"))
        elif wave.category == "sink" and (
            any(node.type == "notify" for node in wave.nodes)
            or any(HANDLERS[node.type].type == "notify" for node in wave.nodes)
        ):
            stages.append(RunnerStage(kind="notify", stage_name="notify"))
    return _keep_last_sentinel_stage(tuple(stages))


def _keep_last_sentinel_stage(stages: tuple[RunnerStage, ...]) -> tuple[RunnerStage, ...]:
    """evaluate_sentinels 仍是一次全量调用：只保留最后一波哨兵阶段。

    材料→gate 会把材料波插进哨兵之间；若每波都跑哨兵，脚本会被执行两次且
    第一次 gate 还读不到材料。v1 图只有一波哨兵，本函数是空操作。
    """
    last = max(
        (index for index, stage in enumerate(stages) if stage.kind == "sentinels"),
        default=None,
    )
    if last is None:
        return stages
    return tuple(
        stage
        for index, stage in enumerate(stages)
        if stage.kind != "sentinels" or index == last
    )


def v1_equivalent_stage_sequence() -> tuple[str, ...]:
    """无材料→哨兵边的 v1 图应得到的 stage 名（有因子与数据接口时）。"""
    return ("sentinel", "factor", "data_api", "render", "notify")
