# 架构决策记录（ADR）

> 范围：myfund 自动化工作流及其能力层（脚本 / 因子 / 数据接口 / Harness）。其它域可复用本目录约定。
> 为什么需要：工作流的契约（节点类型、端口、操作符、字段角色、图版本）散在前后端多处，历史上靠口头与提交说明对齐，已出现漂移（见 [架构评估](../workflow-architecture-review-2026-09-18.md) §4.1/§4.2）。ADR 让「为什么这么定」可追溯，配合契约守护测试让「定了就不漂」可检验。

## 何时必须写 ADR

- 新增 / 删除 / 重命名节点类型；修改端口类型集合或连线规则；
- 修改脚本元数据契约（`paramsSchema`/`outputs`/`role`/`exposure`…）、因子目录必填字段、数据接口目录字段；
- 修改图版本（`params.workflow.version`）或引入迁移器；
- 修改 `automation-architecture.md` §14 冻结契约清单中的任一条；
- 引入或退役一条执行轨道（如旧任务包轨）。

不需要写 ADR：新增一个脚本/因子/接口实例、修 bug、调预算常量。

## 流程

1. 复制 [0000-template.md](0000-template.md) 为 `NNNN-短横线标题.md`（四位递增编号）。
2. 状态从「提议」开始；评审通过改「采纳」；被新 ADR 替代时改「被替代（→ NNNN）」，不删除文件。
3. 采纳的 ADR 必须写明**验收**（对应哪个测试/命令）与**回退**方式；实现 PR 引用 ADR 编号。
4. 同步：`automation-architecture.md`（现状事实）、`workflow-docs-index.md`（若新增文档/术语）、评估文档 §5/§7（若改变成熟度或阶段状态）。

## 目录

| 编号 | 标题 | 状态 | 日期 |
|---|---|---|---|
| [0001](0001-workflow-node-contract-single-source.md) | 工作流节点契约以单一事实源表述并由测试守护 | 采纳（已完整落地） | 2026-09-18 |
| [0002](0002-workflow-data-api-visible-face-equals-runnable-face.md) | 数据接口可见面 = 策略可运行面；策略参数入契约；模板路径按节点参数绑定 | 采纳（已落地） | 2026-09-18 |
| [0003](0003-workflow-node-results-in-manifest.md) | 节点级结果先落 manifest / trace，不新增 DB 表 | 采纳（已落地；表仍推迟） | 2026-09-18 |
| [0004](0004-workflow-capability-registry.md) | 脚本 / 因子 / 数据接口统一为 Capability，run 快照记录 stamp | 采纳（已落地） | 2026-09-18 |
| [0005](0005-workflow-graph-v2-branch-binding.md) | GraphSchema v2 迁移、branch 节点、HarnessBinding 与拓扑波次 | 采纳（已落地） | 2026-09-18 |
| [0006](0006-workflow-notify-mybot-channel.md) | 工作流通知渠道增加 mybot，命中摘要进入 bot 会话 | 采纳 | 2026-10-28 |
| [0007](0007-price-alert-notify-only.md) | 纯到价提醒编译为 notify_only，并在 ExpertCall 之前本地编译 | 采纳 | 2026-10-28 |
