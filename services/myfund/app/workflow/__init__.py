"""工作流内核（Phase 1 起逐步承接 workflow_runner / workflow_sentinels 的节点知识）。

- ``contract``：加载跨端契约 ``contracts/workflow-node-contract.json``，导出冻结常量。
- ``registry``：把契约实例化为 ``NodeSpec`` 注册表，连线合法性只问注册表。
"""
