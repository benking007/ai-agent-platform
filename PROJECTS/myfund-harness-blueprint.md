# myfund Agent Harness 蓝图

日期：2026-08-29
状态：**H1-H4 全部完成（2026-08-29）**
前提：myfund 已完成 agim 解耦（自建 llm/agent_runtime/agent_tools/jobs），当前形态是「LLM + function-calling 循环」，用户要求补齐为完整的金融分析 harness。

## 一、差距盘点（agim harness vs myfund 现状）

| 能力域 | agim harness | myfund 现状 | 差距评级 |
|---|---|---|---|
| 会话上下文 | 多轮历史 + 上下文压缩 + 会话状态 | chat_message 表存了历史但 run_agent 从不注入，每轮只发当前消息 | **P0 用户已点名** |
| 跨会话记忆 | MEMORY.md + memo 5W1H + 记忆蒸馏 | 无（user 相关偏好/持仓/关注标的跨会话丢失） | **P0** |
| 子代理编排 | call_agent/call_agents 并行 + 独立 evaluator | 无。深度分析流程（主代理+2-3 子代理并行）无法执行 | **P0**（分析质量关键） |
| Skill 方法论 | read_skill/list_skills + 139 skill（80 fin-data） | 只有 5 份分析指南；80 个 fin-data skill 未被消费 | P1（资产在 /root/workspace/skills，可移植） |
| 通用数据透传 | mcp_fin_data_query（path+params 任意端点） | 无，只有 30 个封装工具 | P1（skill 体系运转的前提） |
| Web 搜索 | agim_web_search/fetch | 占位 NotImplemented | P1 |
| 思考与计划 | thinking/step-reflect + todo 面板 + 计划模式 | 有 thinking 事件；无 todo/计划 | P2 |
| 澄清问询 | ask_user 结构化点选 | prompt 有 ask_user JSON 约定，待验证前端渲染 | P2 |
| 安全 | 输入门禁+工具黑白名单+破坏操作审批 | 门禁+白名单有；工具全只读暂无需审批 | 已够 |
| 执行可观测 | bgjob/jobs + 事件流 + 计费 | jobs + 事件流 + 计费齐 | 已够 |
| Loop/Focus 长期目标 | 有 | 无 | 不做（myfund 轻量定位，可后续评估） |

## 二、目标架构

```
myfund harness
├── 会话层  session context: 多轮历史注入 + token 预算截断 + 旧轮压缩
├── 记忆层  user_memory 表 + memory_save/memory_search 工具 + 会话结束摘要蒸馏
├── 编排层  run_agent 主代理 + gather 子代理（flash 并行研究）+ 独立校验器
├── 方法层  skills/ 目录（fin-data 80 skill）+ read_skill/list_skills 工具
│           + fin_data_query 通用透传 + load_analysis_guide 五指南
├── 工具层  30 金融工具 + web_search/web_fetch 真实实现
├── 体验层  todo 面板事件 + ask_user 澄清 + thinking 流
└── 安全层  门禁 + 白名单（已有）
```

## 三、分期实施

### H1 会话与记忆（最高优先，用户点名）
1. run_agent 增加 history 参数：注入 chat_message 最近 N 轮（user/assistant 配对），token 预算内裁剪（约 24k chars，超限丢最老轮）
2. chat.py 组装 history 传入
3. 新建 user_memory 表（user_id/what/when/kind/body + FTS 或 LIKE）
4. agent_tools 新增 memory_search（语义检索用户记忆）与 memory_save（会话中值得记住的事实，agent 主动调用）
5. job 完成后异步蒸馏：flash 后端读本轮对话，产出 ≤3 条事实写 user_memory
6. 验收：两轮追问「我上次问的 600570 市盈率多少」答对；偏好类事实跨会话可召回

### H2 子代理编排与校验
1. app/agent_orchestrator.py：deep_research 模式——主代理拆解任务后 gather 2-4 个 flash 子代理（公告/研报/资金/一致预期），各自 run_agent(role=executor)，主代理汇总
2. 触发规则写进 AGENTS.invest.md：深度分析（「全面分析 XX」）走编排模式；简单问价不编排
3. 独立校验：汇总后用 flash judge 核对数字（复用 JUDGE prompt 契约），不一致标注
4. 验收：「全面分析港股 00700」产出含子代理分项、数字经校验、耗时可接受（<3min）

### H3 方法论资产与数据通路
1. skills/ 目录：把 /root/workspace/skills 下 fin-data 80 skill 复制（或软链）到 myfund/skills/，加 read_skill/list_skills 工具（本地文件读取）
2. agent_tools 新增 fin_data_query：path+params 透传 fin-data :8000（复用 proxy._proxy_get），返回压缩 JSON——skill 文档中的端点由此可触达
3. web_search/web_fetch 真实实现（数据源：DuckDuckGo 免 key，限速可控；或秘塔，需确认可用性）
4. AGENTS.invest.md 恢复 skill 路由纪律：「看看 X / 今天有什么机会」先 read_skill(fin-data-dossier) 等
5. 验收：按 skill 路由的问法命中 skill；fin_data_query 能调 skill 文档中任意端点

### H4 体验层
1. todo 面板：run_agent 计划段产出 todo 事件，前端渲染进度
2. ask_user 澄清：invest prompt 的 ask_user JSON → 前端点选渲染（查现有前端是否已有）
3. thinking 流式展示优化
4. 验收：复杂请求展示计划-执行-结论三段；澄清可点选

## 四、关键决策点（需用户拍板）
1. H1-H4 是否按序全部做？还是先 H1+H2（会话+编排），skill 体系视需要再上？
2. skills/ 移植方式：复制进 myfund（独立稳定）vs 软链（跟随 fin-data 更新，但跨仓库耦合）
3. web_search 数据源：DuckDuckGo（免 key 限速）/ 秘塔（中文好，需 key）
4. 用户记忆的隐私范围：仅存投资相关事实（偏好/持仓/关注标的），敏感信息不入库

## 五、验收总纲
- 多轮会话上下文贯通；跨会话记得用户偏好与关注标的
- 深度分析走主代理+子代理+校验，输出质量对齐原 agim 链路
- fin-data 80 skill 方法论可被路由消费
- 全程不依赖 agim 任何组件
