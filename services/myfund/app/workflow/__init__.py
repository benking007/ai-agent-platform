"""工作流内核包（Phase 1 起逐步承接 ``workflow_runner`` / ``workflow_sentinels``）。

分层：

- ``contract``：加载跨端契约 ``contracts/workflow-node-contract.json``，导出冻结常量。
- ``registry``：把契约实例化为 ``NodeSpec``（身份/端口/上游），连线合法性只问注册表。
- ``graph``：信封 / 节点形状 / 连线 / 邻接 / 拓扑序（产品规则不在此层）；读取处 ``migrate_graph``。
- ``nodes/<type>.py``：按契约自动发现的 ``NodeHandler``（校验、编译 spec、材料收集）。
- ``plan``：定义 → ``WorkflowPlan``；``parse_workflow`` 是 5 元组投影。
- ``schedule``：就绪集按 category 拆波；v1 图塌缩为既有四段。
- ``kernel``：按波次执行 + ``NodeResult`` + 能力 stamp。
- ``capabilities``：脚本 / 因子 / 数据接口统一 ``Capability``。
- ``binding``：HarnessBinding 模板与材料预算。
- ``harness`` / ``fin_policy`` / ``fin_client`` / ``activation``：成稿、请求策略、HTTP、激活集合。

编排壳 ``app.workflow_runner.run_workflow_task`` 只负责 DB run 行、工作区、计费、旧轨通知。
"""
