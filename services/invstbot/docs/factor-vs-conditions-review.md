# 因子与条件选股整体盘点、架构分析及 CR

审查日期：2026-09-10（Asia/Shanghai）。代码基线：`515f072e26a65fc0cc4e03f407a4b585df5d8bdf`。

**结论先行：两套能力的数据执行边界较清楚，但自然语言路由、能力目录、错误与时间语义的耦合较高。当前优先级应是保证条件完整与数据可信，再优化吞吐。** 已复现复合条件丢失、上游故障被展示为零命中、开放日期查询缓存长期有效等问题；未发现本次证据足以定为 P0 的问题。详见 CR-01～CR-15，均给出代码证据和验证范围。

证据记法：
- **M** = `/root/workspace/ai-agent-platform/services/invstbot`。
- **F** = `/root/workspace/ai-agent-platform/services/fin_data`。
- 例如 `M/app/factor_catalog.py:138`、`F/factors/service.py:791`，均为对应文件行号。
- **R** 为本报告记录的线上只读 GET 实测；**V** 为原代码函数在独立进程中的内存复现。静态推导不冒充线上故障或性能实测。

本轮只读源文件、目录、Git 状态与允许的 GET；未启动应用、未运行建库型测试、未重启、未 commit/push。内存复现使用 `python3 -B`，加载纯模块或提取原 AST 函数，HTTP/遥测依赖以进程内替身隔离，不写字节码、数据库或测试文件。唯一新增文件为本报告。

## 1. 盘点及总体架构

### 1.1 已核实的能力范围

| 项目 | 实际范围 | 证据与边界 |
|---|---|---|
| myfund 用户因子目录 | 101 条：tushare 35、local 6、pro 36、event 24；usage_plain 101 条 | JSON 只读计数；M/data/factors/factor_catalog.json:1、M/data/factors/usage_plain.json:1。两个 key 集合相同，101 个 key 均存在于 fin-data 合并目录 |
| fin-data 因子目录 | **四份**：官方 232 + local 6 + pro 78 + event 24 = **340 个唯一 key** | F/factors/service.py:791；四份 `*_catalog.json:1`；R1 返回 count=340。原线索“三套合计 340”不准确 |
| 因子计算 | 官方 factor_value 直取；local 6 个计算器；pro 78 个 stk_factor_pro 字段映射；event 24 个计算器 | F/factors/service.py:1040；F/factors/local_factors.py:552；F/factors/pro_tech_factors.py:16、98；F/factors/event_factors.py:1240 |
| factor_insight | 个股 1～6 因子，当前值、市场分位、最多 10 期序列；并非 101 个因子均具备专属解释规则 | M/app/agent_tools.py:2628；M/app/factor_insight.py:655、875、913、376。本地兜底是 myfund 另一套解释/计算逻辑，不等同 fin-data 的 Local 因子 |
| factor_screen | 全市场**单因子**排序，默认展示 30、最多 100；仅按显式参数做分位过滤与方向排序 | M/app/factor_screen_tool.py:103、219、326、365、418、445；存在运行时目录校验，可用显式 key 访问 101 条之外的因子（:159），所以 101 不等于服务能力上限 |
| stock_screen / conditions | myfund 默认 50、最多 100；fin-data 默认 200、声明最多 500；预设字典实际 **39** 个 | M/app/agent_tools.py:2207、3013；F/routes/realtime_routes.py:131；F/services/realtime_conditions.py:160。R5～R7 表明服务端 limit 目前没有形成硬上限 |
| ScreenSpec / 策略平台 | 强类型编译、字段/单位/窗口登记、策略定义/版本/执行快照；**不是 stock_screen 的执行前置关卡** | M/app/screen_spec.py:1、98、718；M/app/templates.py:56；M/app/strategy_contract.py:234、366；M/app/strategy_platform.py:457；stock_screen 直接调用见 M/app/agent_tools.py:2212 |

101 与 340 是用户映射子集和服务全目录的区别，本身不是缺陷；风险在于没有统一版本与跨来源校验，不能用“数量相等”作为同步验收标准。

### 1.2 一张总体架构图

实线为调用/读取依赖；虚线为目录生成、管理投影或人工治理关系。图中“待闭环”表示当前缺口，不表示已实现自动反馈。

```mermaid
flowchart TD
    U["用户 / chat / 自动化"] --> R["myfund 路由与解析<br/>factor_catalog：提取、消歧、提示注入"]
    MC["用户目录 101 + usage_plain 101<br/>mtime 缓存"] --> R
    R --> FI["factor_insight<br/>个股 1-6 因子"]
    R --> FS["factor_screen<br/>全市场单因子排序"]
    R --> SS["stock_screen<br/>自然语言条件"]
    U -. "策略定义与模板管理" .-> SP["strategy_contract / strategy_platform<br/>定义、版本、执行快照"]
    SP -. "投影 / 校验；不是 stock_screen 前置关卡" .-> SPEC["ScreenSpecV1<br/>字段、窗口、单位、谓词"]
    FI --> PX["myfund HTTP 代理<br/>错误转换与工具预算"]
    FS --> PX
    SS --> PX
    PX --> FL["GET /api/v1/tushare/factor/list"]
    PX --> FV["GET /api/v1/tushare/factor/value"]
    PX --> RC["GET /api/v1/realtime/conditions"]
    FC["fin-data 四份目录<br/>232 + 6 + 78 + 24 = 340"] --> FL
    FC --> FV
    TS["Tushare"] -. "factor_list / sync_tushare_factors.py" .-> FC
    FC -. "人工映射与校验；未见统一发布版本" .-> MC
    FV --> CACHE["持久缓存优先<br/>factor_cache + factor_cache_requests<br/>MySQL / SQLite 双后端"]
    CACHE --> OFF["未命中：官方 factor_value"]
    CACHE --> LOCAL["未命中：local 6"]
    CACHE --> PRO["未命中：pro 78"]
    CACHE --> EVT["未命中：event 24"]
    PRO --> MEM["pro 原始数据集内存缓存<br/>TTL 30min / 容量 8"]
    MEM --> POOL["Tushare 客户端池<br/>pro TTL 30min / 限频"]
    OFF --> POOL
    LOCAL --> POOL
    EVT --> POOL
    POOL --> TS
    FI -. "主路径失败后的原子数据兜底" .-> QUOTE["原子行情/每日指标接口<br/>data_mirror 行情缓存，按端点启用"]
    QUOTE --> TS
    RC --> NL["39 预设 + 关键词配置 + htsc_nl"]
    NL --> HT["海通 mall.95579 条件查询<br/>复用 Session；无本地结果缓存"]
    SS -. "异常 / 空结果" .-> BC["screen_badcase<br/>上下文、原查询、上游响应"]
    PX -. "upstream_io 遥测" .-> BC
    BC --> ADMIN["管理员列表 / reviewed + review_note"]
    ADMIN -. "人工复盘；修复与回归关联待闭环" .-> R
    ADMIN -. "人工维护映射 / 回归样例" .-> NL
```

架构边证据：chat 注入见 M/app/chat.py:1909；三工具调用见 M/app/agent_tools.py:981、2212、2309；目录/计算分发见 F/factors/service.py:791、1033、1040；pro 两层内存缓存见 F/factors/pro_tech_factors.py:221 与 F/clients/tushare_client_pool.py:185；行情镜像兜底见 M/app/factor_insight.py:492 和 F/routes/tushare_stock_aux_routes.py:74；conditions 直达海通见 F/services/realtime_conditions.py:533；遥测管理见 M/app/screen_badcase_admin.py:22、44。

**不能把海通画成 Tushare 的下游，也不能画出 conditions 命中因子缓存/行情镜像的边。** 当前 conditions 本地函数直接请求海通；实时报价 /realtime/quotes 又是腾讯独立链路（F/services/realtime_quotes.py:4），并非此处筛选的前置查询。

## 2. 系统边界表

| 层 | 职责 | 对外接口 | 数据所有权 | 变更影响面（不超过 3 个短句） |
|---|---|---|---|---|---|
| myfund 意图/目录层 | 因子名称映射、标签识别、路由提示 | extract_factor_mentions / is_explicit_factor_lookup / inject_factor_tool_hint | 中文名、别名、用法与路由偏好 | 影响 chat 选工具。影响可发现因子。证据：M/app/factor_catalog.py:138、322、349 |
| myfund 工具层 | 个股压缩解读、单因子排序、条件结果展示 | factor_insight / factor_screen / stock_screen | 派生解释、展示参数；不拥有原始行情 | 影响模型证据与候选集。上游形状变化会破坏解析。证据：M/app/agent_tools.py:2628、3011、3039 |
| myfund 策略契约层 | 结构化条件编译、策略版本绑定、执行快照 | compile_screen_spec、strategy definition/snapshot、策略 API | 用户策略、任务条件、版本与执行定义 | 影响模板及自动化复现。不会自动约束自由文本工具。证据：M/app/templates.py:56；M/app/strategy_contract.py:366；M/app/strategy_platform.py:457 |
| fin-data 接口/因子服务 | 参数校验、白名单、统一长表、分位、分发、缓存 | /api/v1/tushare/factor/list、/value | 服务能力目录与标准化因子值 | 影响全部因子消费者。协议需独立版本。证据：F/routes/tushare_factor_routes.py:14、55；F/factors/service.py:974 |
| fin-data 计算/存储层 | local/pro/event 计算、官方取值、缓存完整性 | compute_*、FactorCacheStore、_pool.call | 计算口径、持久值及覆盖标记、进程缓存 | 影响数值、新鲜度和成本。公式变化需联动失效。证据：F/factors/service.py:528、1033；F/factors/pro_tech_factors.py:98 |
| fin-data 实时适配层 | 预设/方言翻译、海通请求、返回项标准化 | /api/v1/realtime/conditions | 翻译配置与抓取时间；无本地结果持久化 | 影响条件完整性与实时可用性。上游协议变化直接影响候选。证据：F/services/realtime_conditions.py:3、350、533 |
| myfund 遥测/治理层 | 故障与空结果记录、管理员审核 | insert_screen_badcase、GET 管理列表、POST review | 用户查询、trace、失败阶段、审核备注 | 影响可观测性与复盘质量。当前审核不代表修复验证完成。证据：M/app/screen_badcase_store.py:65、212 |

## 3. 耦合度分析

| 类别 | 评级 | 代码/实测证据 | 风险与判断 |
|---|---|---|---|
| 接口：myfund ↔ 因子服务 | 中 | M/app/factor_insight.py:22、638；M/app/factor_screen_tool.py:360；F/routes/tushare_factor_routes.py:55 | 固定 path 与 items/factor_value/pct_rank/as_of 字段构成稳定但无版本的协议；调用方传 limit，服务并未声明该参数，不能依赖它节省全市场传输 |
| 接口：conditions ↔ 海通 | 高 | F/services/realtime_conditions.py:29、117、135、533；R5～R7 | 依赖固定地址、中文字段名、预设与第三方解释行为。HTTP 200 不保证所有条件均已执行；limit=5 实际返回 50 |
| 数据：双轨目录与用法 | 高（治理），当前 key 一致 | M/app/factor_catalog.py:149；M/app/factors_files.py:21、47；F/factors/service.py:791；F/scripts/sync_tushare_factors.py:38 | 官方同步仅刷新 fin-data 官方目录；myfund 另维护中文映射/用法。现有跨库校验只检查 source=tushare，未覆盖 local/pro/event 的 enabled、单位及能力 |
| 数据：缓存与计算公式 | 高 | F/factors/service.py:518、593、638、965；F/factors/pro_tech_factors.py:175 | key 无计算/源版本；覆盖标记按行数判断，不能证明同一次快照。对公式升级、前复权历史修订、同日补数缺少整体失效机制 |
| 隐式：错误码与重试语义 | 高 | F/routes/tushare_factor_routes.py:14；M/app/proxy.py:68；M/app/factor_screen_tool.py:370；V2、V4 | 原始 400/404 被代理统一转为 502 字符串；工具仅特殊识别三个 Local 错误，Event 不支持会变成“稍后重试” |
| 隐式：路由提示/工具描述 | 高 | M/app/factor_catalog.py:335、359；M/app/agent_tools.py:3013、3042、3109；M/app/agent_tool_registry.py:63、106；V3 | 混合筛选被提示为单因子排序；39/42 文案并存；通用工具动态描述重建会丢掉 :3109 的 strategy 约束提醒 |
| 隐式：日更 vs 实时 | 高 | F/factors/service.py:1083、1106；M/app/agent_tools.py:2270、3041、3062；V5 | “T+1”是工具概括，不是所有因子的统一可用日期保证；pro 无通用当日回退，event 各自回溯；抓取时间又被截成日期 |
| 执行实现：两个计算后端之间 | 低 | F/factors/service.py:1040；F/services/realtime_conditions.py:533 | 因子服务与海通筛选无直接相互调用。主要共享 myfund 代理和提示治理；不能据此把语义耦合也评为低 |
| ScreenSpec 与自由文本 stock_screen | 低（执行接入），存在契约缺口 | M/app/screen_spec.py:728；M/app/templates.py:56；M/app/agent_tools.py:2212 | ScreenSpec 已有字段/窗口/单位约束，但不能将其校验结论外推到 stock_screen 自由文本的完整执行 |

## 4. 执行效率与只读实测

### 4.1 端到端关键路径

| 链路 | 关键路径与调用规模 | 主要耗时来源 |
|---|---|---|
| factor_insight | chat 路由 → 工具 → 每因子“全市场快照 + 单股 80 天历史”并发 → 必要时按历史最新日期补请求快照 → 必要时本地原子接口兜底 → 规则解读 | k≤6 时基础 2k 次 HTTP 可并发，部分因子再补一次快照；全市场载荷跨服务传输。见 M/app/factor_insight.py:637、655、664、788、875。总时间约为最慢因子的并发请求、后续回退与解释时间之和，不能简单用单次 factor/value 延迟代替 |
| factor_screen | 本地识别；未命中且出现单个显式 key 时先 /factor/list → /factor/value 全市场 → 分位过滤 → 排序 → 截取候选 | fin-data 分位计算及 myfund 排序均需处理全截面。:363 的 limit 不被 factor/value 接口消费，因此传输仍是 N 行。见 M/app/factor_screen_tool.py:159、360、418、445；F/factors/service.py:736、1118 |
| conditions | myfund _fin_get → fin-data 独立线程池 → 关键词/方言 → 复用 Session 的海通请求 → JSON 标准化 → myfund 截取/展示 → 故障时同步记录 badcase | 网络往返、上游查询与线程排队主导；无本地结果 TTL。见 F/routes/realtime_routes.py:24、38；F/services/realtime_conditions.py:60、533；M/app/agent_tools.py:2269 |
| local/event 冷查询 | 持久缓存未命中 → 对应计算器 → 逐代码或逐日期/季度拉取源数据 → 汇总 → 落库 | 因子间成本差异大；event daily 最多逐日回溯 10 次，港股持股辅助最多 4 季度×2 市场。见 F/factors/event_factors.py:335、792。不能用 pro 的延迟代表这些因子 |

### 4.2 缓存核实：不是所有因子都有三层缓存

| 层 | 适用范围与命中顺序 | TTL / 一致性 | 证据 |
|---|---|---|---|
| 持久长表 + 请求覆盖标记 | 因子查询首先 load；有效命中即跳过计算 | 双后端 MySQL/SQLite；不是统一 30min TTL。日期等于 as_of 或无 trade_date 时直接有效 | F/factors/service.py:528、593、965、1033 |
| pro 原始宽表数据集 | 持久未命中后进入 pro；同代码/日期请求跨因子复用宽表 | 30min，LRU 容量 8；key 不含因子名，有利于同数据集复用 | F/factors/pro_tech_factors.py:98、101、175、221 |
| Tushare pool | pro 数据集未命中才继续进入 _pool.call | service 仅对 stk_factor_pro 显式设 30min；其他调用默认 ttl=0，绕过池缓存 | F/factors/service.py:246、835；F/clients/tushare_client_pool.py:185 |
| myfund 请求内兜底缓存 | 仅去重一次 factor_insight 内相同原子 GET 的 task | 请求生命周期；不合并主路径不同因子的全市场请求 | M/app/factor_insight.py:379、644 |
| 原子行情镜像 | myfund 某些降级查询按端点走 data_mirror | 按端点条件启用，读穿未命中可能写镜像；本次未调用 | M/app/factor_insight.py:492；F/routes/tushare_stock_aux_routes.py:74 |

### 4.3 本机 GET 实测记录

时间为 **2026-09-10 20:06:53～20:06:55 +08:00**。使用 Python 标准库发起 GET、单调时钟记录完整读取耗时；顺序低频执行，无压测和缓存清理。`/factor/list` 调用前已确认官方 JSON mtime 为 2026-09-07，处于七天新鲜窗口，返回 cached=true；因子参数错误在访问持久缓存前返回。

| ID | GET / 参数 | HTTP / 上游 | 耗时 | 观察 |
|---|---|---|---:|---|
| R1 | :8000 /api/v1/tushare/factor/list?brief=1 | 200 | 0.0427s | count=340；cached=true；24,343 字节 |
| R2 | :8000 /api/v1/tushare/factor/value，无参数 | 400 | 0.0019s | invalid_parameters；未执行有效因子取值 |
| R3 | :8000 /api/v1/realtime/conditions，无参数 | 400 | 0.0019s | query_is_empty，strategy/q 至少一个 |
| R4 | conditions?strategy=nonexistent_review_key&q=量比大于2 | 400 | 0.0016s | unknown_strategy；**存在 q 也不回退** |
| R5 | conditions?strategy=volume_ratio_range&limit=5 | 200 / 200 | 1.4222s | query=量比1.5-3；items=50；21,153 字节 |
| R6 | 重复 R5 | 200 / 200 | 0.4599s | items=50；fetched_at 更新；21,153 字节 |
| R7 | conditions?q=量比大于2&limit=5 | 200 / 200 | 0.8899s | strategy=null；query 原样；items=50；21,034 字节 |
| R8 | :8010 /openapi.json | 200 | 0.0077s | myfund API；165 条 paths，仅验证服务可达 |

R5～R7 的样本中位数 0.8899s、范围 0.4599～1.4222s。**不把 R5 称为冷缓存、不把 R6 称为热结果缓存**：只有 Session 复用的代码证据，无法从两次时间差分离 TCP/TLS、海通内部缓存和网络抖动。这些是 fin-data GET 耗时，不包含 chat 模型推理、myfund 工具展示及数据库遥测，也不能推算 P95 或盘中延迟；当前实测发生于盘后。

**“pro 全市场冷约 1.5s / 热约 0.1s”本轮未证实，不能写成实测结论。** 有效 factor/value GET 在未命中时必经 cache.store（F/factors/service.py:1099），SQLite 首次读取还可能执行 DDL（:536）。清缓存、造冷请求或启动应用都违背本轮边界；因此只核实缓存结构和无副作用的错误响应，未冒险测合法取值。本轮也未创建 chat 消息或调用工具业务入口，因为它们会持久化会话/遥测。

### 4.4 按预期收益排序的优化项（仅建议）

| 顺序 | 优化 | 预期收益与依据 | 应如何验收 |
|---|---|---|---|
| 1 | 先拦截丢条件/上游错误，避免无效候选进入后续解读 | 减少语义错误带来的重复查询和后续分析；CR-01、02、05 已复现，收益是正确性与整体工作量 | 原始谓词全部有执行证据，或明确拒绝/标注未执行；错误不再归为空集 |
| 2 | pro 数据集按 key 合并并发加载；让多因子请求共用截面和历史宽表 | 同时请求多个 pro 因子时，目前读缓存与远程调用之间无按 key 在途互斥；可避免重复宽表拉取与限频 | 同代码/日期 k 个并发因子首次请求只发一次 stk_factor_pro；记录上游调用数，不只测单次延迟 |
| 3 | fin-data 提供有明确语义的批量因子、服务端筛选/Top-K 与目标股票分位查询 | 当前一只股票也下载全截面，factor_screen limit 只在 myfund 截取；能降低跨服务字节和重复排序 | 保持全市场分位分母、缺失值及并列排序一致；对比返回字节、CPU 和关键路径 |
| 4 | 统一持久缓存数据版本/计算版本/新鲜度；按发布时间补数 | 当前无限期有效、公式无版本会造成“快但旧”；三层失效需一致 | 覆盖无日期、同日补数、历史复权修订、19:00 前后及同请求覆盖集变化 |
| 5 | 统一 conditions 超时预算与线程限流；必要时短 TTL 且展示年龄 | 独立池只有 8 worker，wait_for 默认 10s，上游 timeout 15s；超时后的同步线程仍可能运行 | 用隔离假上游验证取消与槽位占用；区分排队、连接、读取耗时，避免线上压测 |
| 6 | 精简 conditions 重复原始载荷、落实服务端 limit；异步化遥测 | 每次约 21KB 且 limit=5 返回 50；上游 raw 与 item.raw 重复，故障路径同步 DB 增加尾延迟 | 输出 items 硬上限；保留可复盘摘要/引用；用错误注入测遥测失败不影响主响应 |

上述优先级是基于代码和现有样本的收益判断，不承诺未经压测的百分比提升。

## 5. 复盘与 CR

### 5.1 可保留的设计

| 已有设计 | 价值 | 证据 |
|---|---|---|
| 全市场表在程序内压缩，因子个数/序列长度受限 | 控制模型输入与错误扩散 | M/app/factor_insight.py:913；M/app/factor_screen_tool.py:445 |
| 因子覆盖标记与长表分离 | 已防止“单股缓存冒充全市场快照”的一类问题，但行数不等于快照版本 | F/factors/service.py:593；F/tests/test_tushare_factor_routes.py:162 |
| realtime 独立线程池、明确参数错误 | 降低阻塞 IO 对其他同步端点的影响；空条件和未知策略可纠正 | F/routes/realtime_routes.py:24、144；R3、R4 |
| ScreenSpec 强类型与不可变策略执行快照 | 为确定性执行、跨版本复盘提供基础 | M/app/screen_spec.py:98、728；M/app/strategy_contract.py:373、405 |
| 遥测失败不打断主链，管理员可筛选和标记 | 具备收集与人工审核基础 | M/app/screen_badcase_store.py:105、163、212；M/app/screen_badcase_admin.py:22 |

复盘判断：当前测试部分以“命中预设并返回候选”作为成功标准，已把条件丢失固定成契约（F/tests/test_realtime_conditions.py:159、171、181）。后续验收应从“有结果”改为“每项用户约束有证据，不能执行的约束有明确状态”；ScreenSpec 可作为约束表示基础，但目前未接入 stock_screen 前置执行。

### 5.2 按 P0 / P1 / P2 的问题清单

P0：**本轮未发现有证据支持的 P0**。以下 P1 为可直接影响筛选或解释正确性的缺陷；P2 为可维护性、可观测性及性能风险。没有把未执行的生产压力测试推断为线上事故。

| ID / 级别 | 现象与影响 | 证据（文件:行号 / 复现） | 建议 |
|---|---|---|---|
| CR-01 / **P1** | 复合条件命中任一预设后丢掉剩余约束；“储能且量比大于2”只发“储能”。低估值分位也可降级为低 PE/PB。返回有效 query 不足以保证用户知道约束未执行 | F/services/realtime_conditions.py:306、376；F/services/htsc_nl.py:66、87；F/tests/test_realtime_conditions.py:159、171；V1 | 对每个谓词记录执行状态；不能完整执行则拒绝或显式说明，禁止静默删除。改变固定丢条件行为的测试 |
| CR-02 / **P1** | 海通 HTTP 503/业务错误不被抛出，封装为 items=[]；myfund 显示“未找到符合条件的股票”，遥测为 empty_result | F/services/realtime_conditions.py:542、545、551、557；M/app/agent_tools.py:2256、2280；V2 | 校验 HTTP、errorNo、JSON 结构；返回结构化 upstream_error。把有效空集与技术失败分离 |
| CR-03 / **P1** | 持久缓存无 trade_date 一律有效，同日有值也一律有效；fetched_at 未用于新鲜度；公式/复权变更不在 key 中 | F/factors/service.py:518、600、638、965；V5 | 明确开放日期查询 TTL、完整发布状态、公式/复权版本；统一内存与 DB 失效。覆盖标记应绑定快照版本而非只比行数 |
| CR-04 / **P1** | factor_screen 默认请求今天，描述承诺回退最近交易日；服务通用回退排除了 pro，且仅当日 19:00 前触发。盘中 pro/非交易日官方查询可能空结果而非最近有效截面 | M/app/factor_screen_tool.py:245；M/app/agent_tools.py:3062；F/factors/service.py:1083；F/factors/pro_tech_factors.py:249 | 先按来源解析最近已发布交易日，或显式要求日期；回传 requested_date/data_date/freshness，不用统一 T+1 代替来源规则 |
| CR-05 / **P1** | 混合“因子 + 实时条件”被提示调用单因子工具；factor_screen 只识别因子，残余条件未校验。“现金流增速高且量比大于2”最终只按 yoy_ocf 排序 | M/app/factor_catalog.py:335、359；M/app/factor_screen_tool.py:103、360、418；V3 | 解析剩余谓词；仅单因子排序进入此工具，混合请求用有完整证据的组合执行，暂不支持则拒绝 |
| CR-06 / **P1** | 原始 400/404 被代理转为 502 文本；特殊错误只覆盖 Local，event_factor_market_unsupported 被转成可稍后重试的 factor_data_unavailable。嵌套 detail 解析条件本身也失效 | M/app/proxy.py:68；M/app/factor_insight.py:25、105；M/app/factor_screen_tool.py:370；F/factors/event_factors.py:893；V4 | 标准 error_code/upstream_status/retryable/detail；先解包 Mapping 再字符串化；覆盖 Event/Pro/权限/限频等错误 |
| CR-07 / **P1** | 目录可用不等于存在解读规则；pro_rsi_6=90 进入默认分支“中性、未触发极端阈值”，会把未配置规则伪装为完成判断 | M/data/factors/factor_catalog.json:920；M/app/factor_insight.py:311、376；V6 | 无规则时输出“仅提供数值，未配置解释”；按 canonical metric 复用规则并注明周期，分别验收取值覆盖率和解释覆盖率 |
| CR-08 / **P2** | 双轨目录/usage 依赖人工治理；校验只看 tushare key，未覆盖 pro/event/local 和能力、单位、enabled；usage 无效时静默空字典 | M/app/factor_catalog.py:149；M/app/factors_files.py:21；M/tests/test_factors_files.py:101；F/scripts/sync_tushare_factors.py:38 | 服务维护机器能力清单，myfund 维护语言覆写；发布时校验所有来源与能力差异，保存版本/hash。不要强求 101=340 |
| CR-09 / **P2** | stock_screen 说明 39、factor_screen 说明 42；conditions 参数说明声称未知 strategy 可回退 q，但实现拒绝。:3109 的提醒被动态描述替换 | M/app/agent_tools.py:3013、3042、3109；M/app/agent_tool_registry.py:63、106；F/routes/realtime_routes.py:129；F/services/realtime_conditions.py:367；R4 | 从同一能力对象生成描述和 schema，保留专属限制；校验模型实际拿到的 tools 描述，而非只搜注册源码 |
| CR-10 / **P2** | 多因子并发时 pro 数据集缓存和 pool 都只保护读写，不合并在途调用；相同宽表冷请求可重复拉取并耗费限频额度 | M/app/factor_insight.py:875；F/factors/pro_tech_factors.py:221；F/clients/tushare_client_pool.py:192、213 | 实现按 key 的在途请求合并；共享失败与取消结果；并发测试验证上游调用次数。该项为静态并发风险，未线上施压 |
| CR-11 / **P2** | realtime 外层默认 10s，海通请求默认 15s；取消等待不等于终止正在执行的同步 HTTP，8 个共享 worker 可能继续被占用 | F/routes/realtime_routes.py:24、38、138；F/services/realtime_conditions.py:355、540 | 上游连接/读取预算小于总 deadline，增加队列/在途限额与分段延迟指标；用隔离阻塞源验证 |
| CR-12 / **P2** | 实时 fetched_at 被截为日期；没有源行情时间/陈旧度，盘后抓取也仍标“实时”。ScreenSpec 注释称本地日期，默认却是 UTC 日期 | M/app/agent_tools.py:2270；F/services/realtime_conditions.py:550；M/app/screen_spec.py:731、753 | 分离 fetched_at、data_time、trading_session；保留时区和精确时间。默认 as_of 统一中国交易日，凌晨边界加断言 |
| CR-13 / **P2** | badcase 已有记录和 reviewed，但未形成修复/回归验证闭环；同失败可能在 _fin_get 与 handler 记录两次；初始 query/limit 校验提前返回，正结果中的丢条件不记录 | M/app/agent_tools.py:437、497、2205、2228；M/app/screen_badcase_store.py:128、212；M/app/screen_badcase_admin.py:44 | trace+调用 ID 关联同一事件；明确 validation/translation/upstream/semantic_mismatch；增加负责人、修复版本、回归样例和 verified 状态；人工审核不等于解决 |
| CR-14 / **P2** | conditions limit 仅转给海通，未在适配层裁剪；R5～R7 limit=5 均返回 50，且 upstream_raw 与 item.raw 重复传输；myfund 再次切片才控制展示 | F/services/realtime_conditions.py:153、535、565；M/app/agent_tools.py:2269；R5～R7 | 服务端执行硬 limit，区分 returned_count 与 total_matched；原始载荷转为可选调试字段，避免把返回页数称为全市场命中数 |
| CR-15 / **P2** | 上游数值缺失/非法被转换为 0.0，myfund 随后展示 0.00 和 +0.00%；“未知”会被误读为真实零值 | F/services/realtime_conditions.py:95、143；M/app/agent_tools.py:2156、2303；V7 | 返回 null 并带缺失原因；校验 finite，显示“缺失”并保留原始字段摘要 |

### 5.3 内存复现记录

| ID | 方法 / 输入 | 实际观察 | 适用范围 |
|---|---|---|---|
| V1 | 原 conditions 解析/构造函数，替换 HTTP Session；“储能且量比大于2”“老鸭头且振幅小于10”“MACD金叉且市值小于100亿” | 发出的 query 分别为“储能”“老鸭头”“MACD日线MACD金叉” | 原预设路径复现；翻译分支用替身隔离，本组均命中预设，不依赖替身返回值。与原测试的丢条件断言一致 |
| V2 | Session 返回 status=503、errorNo=99、无 results；再用原 _h_stock_screen 函数消费对应载荷，遥测替换为内存列表 | 服务返回 items=[]；工具显示“未找到符合条件的股票”；fail_code=empty_result | 分两段验证适配器与 handler；未向真实上游注入故障，未写 badcase |
| V3 | 纯 factor_catalog/factor_screen_tool；“筛选现金流增速高且量比大于2的股票” | 提示调用 factor_screen；解析为 yoy_ocf，matches=[]；余下量比条件未被纳入工具过滤参数 | 原函数输出；没有执行真实因子取值 |
| V4 | _payload_error_fields 接收 detail={error:local_factor_pct_unsupported,message:原始说明} | code 为空，message 是 dict 字符串 | 该私有函数的嵌套错误提取失败；外层字符串扫描可能恢复特定 Local code，不能据此宣称所有 Local 错误均丢失 |
| V5 | 提取原 _can_use_cache；now=2026-09-10 20:00，无 trade_date/as_of=20260901；另测 trade_date=as_of=20260910 | 两者均 True；当日 as_of=None 在 19:00 后为 False | 证明开放查询/同日完整性缺少年龄约束，同时确认已有“当日空值晚间重查”保护仍存在 |
| V6 | interpret_signal('pro_rsi_6',90,None,source='tushare') | “中性”；“当前值未触发该因子的极端阈值。” | 未配置规则的默认分支，不是 RSI 策略收益评价 |
| V7 | 原 _parse_items_from_upstream，只给 股票代码=600519.SH，不给价格/涨跌幅 | last=0.0、change_percent=0.0 | 纯解析复现，未查询该股行情 |

### 5.4 后续回归应覆盖的真实性质

建议后续代码修复时验证以下性质，本次不新增测试文件、不执行落库测试：

1. **语义守恒**：复合条件、历史分位、排除 ST 等不得静默消失；不支持不等于零命中。
2. **错误守恒**：上游 HTTP/业务/解析错误保留机器码与 retryable，且不会返回正常成功文案。
3. **时间守恒**：requested_date、data_date、fetched_at 独立；交易日/凌晨/更新窗口有来源特定行为。
4. **缓存一致性**：开放区间、同日补数、复权修订、公式版本、部分截面及并发读写可验证。
5. **目录契约**：覆盖所有来源的能力映射、模型最终工具描述和解释规则覆盖；不能仅检查 key 数量。
6. **复盘闭环**：每个缺陷有代表性 badcase、修复版本与可重放验证结果，审核状态不替代修复验收。

## 6. 交付与限制

- 报告路径：`/root/workspace/ai-agent-platform/services/invstbot/docs/factor-vs-conditions-review.md`。
- 已完成源码调用链核实、四目录/用法计数与 key 差集、低频 GET 行为/延迟记录、7 组内存复现、边界/耦合/效率/CR 整理。
- 没有合法因子查询的生产冷/热性能结果；没有完整 chat 耗时、盘中 P95、并发压力或已部署进程与 HEAD 完全一致的证明。线上响应与源码核查分别标注，不能混为一谈。
- 只读边界优先于性能造冷；未调用已知会写缓存的有效 factor/value、原子镜像或业务消息接口。目录 GET 仅在确认文件新鲜后调用，响应 cached=true。
