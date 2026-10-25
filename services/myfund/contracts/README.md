# myfund contracts

机器可读契约与产品调用面。实现说明、ADR、运维仍在 [`../docs/`](../docs/)。

| 文件 | 状态 | 用途 |
|---|---|---|
| [workflow-node-contract.json](workflow-node-contract.json) | 现行（运行时加载） | 工作流节点 SPI：类型 / 端口 / 连线 / `data_api` |
| [mybot_expert_call.v1.md](mybot_expert_call.v1.md) | 目标稿 + v1 runtime slice | L1 mybot-runtime → L2 myfund 专家调用（请求 / 响应 / 错误 / 计费 / 幂等）；L1 日常分流见 §11 |
