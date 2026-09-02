# 数据质量监控面板现状盘点与升级方案

评审日期：2026-09-02

评审范围：

- dashboard：/root/workspace/ai-agent-platform/apps/dashboard
- fin-data：/root/workspace/ai-agent-platform/services/fin_data
- iFund：/root/workspace/ifund
- myfund：/root/workspace/ai-agent-platform/services/myfund

## 结论摘要

当前所谓“数据质量监控面板”实际上由三条相互独立的链路组成：

1. “数据大盘”按库表的最新日期和少量任务信息展示离线数据完整性。
2. “任务监控”中的质量巡检展示 fin-data 自身的 coverage、freshness、completeness、consistency、interruption 五个最近结果。
3. dashboard 全局 alerts 只检查 OpenCode cron 失败和 memory 碎片，SSE 只有心跳，不负责推送数据质量事件。

数据大盘每 60 秒轮询，但 fin-data 的数据大盘接口默认缓存 15 分钟；因此页面上的轮询并不等于数据检查每分钟执行。iFund 的全库自检目前是只读 CLI，iFund API 只有健康状态和汇总统计，没有统一的自检结果上报接口。面板暂时能发现“某表最新日期缺失或滞后”，但不能统一发现字段格式异常、重复/孤儿数据、调度断更、失败队列积压和跨域依赖失败。

myfund 中列出的四类生产脚本均不是公募基金 NAV/持仓的主数据同步。它们取得的是 A 股、港股、美股、上市 ETF 的行情、证券目录、市值或 K 线快照，主数据能力应归 fin-data；按用户自选股刷新和本地文件/缓存写入仍可保留在 myfund，作为消费层适配器。公募基金 NAV、明细、持仓等同步则继续由 iFund 负责。

## 一、数据质量面板现状盘点

### 1.1 实际入口与请求链路

实际页面入口在 static/findata/new_index.html：

- page-data-board 页面标题为“数据大盘”，包含刷新按钮和数据大盘挂载节点。
- page-jobs 是“任务监控”，其中嵌入“质量巡检概览”。
- page-system 是系统、ASPD 上游、API 使用量、Data Mirror、cron 等运维信息。
- new_index.html 静态加载 new_app.js、page_jobs.js、page_data_board.js、page_system.js 等脚本；new_app.js 也会为深链 #data-board 动态保障数据大盘脚本加载。

当前主要链路如下：

~~~text
浏览器 :8001
  ├─ #data-board
  │   └─ page_data_board.js
  │       └─ FD.api("composite/data-board/overview")
  │           └─ /api/findata/api/v1/composite/data-board/overview
  │               └─ fin-data :8000
  │                   ├─ MySQL 离线表与 cron_tasks/cron_logs
  │                   ├─ logs/probe_stats_latest.json
  │                   └─ iFund :8003/api/stats
  ├─ #jobs
  │   └─ page_jobs.js
  │       ├─ /api/findata/api/v1/quality/report
  │       ├─ /api/findata/api/v1/quality/run
  │       └─ /api/findata/api/v1/jobs/*
  ├─ #system
  │   └─ /health、/aspd/health、/aspd/sources、admin/stats/usage 等
  └─ 全局 app.js
      └─ dashboard /api/alerts/check、/api/alerts/list
~~~

new_app.js 的 FD.api 将相对路径统一转成 /api/findata/...，由 dashboard 反向代理到 FIN_DATA_URL（默认 http://localhost:8000）。dashboard 另有 /ifund/{path} 代理到 IFUND_URL（默认 8003），但数据大盘当前由 fin-data 直接请求 iFund 的 /api/stats，并不是浏览器直接跨域请求。

服务入口方面，system-dashboard.service 当前运行在 8001，fin-data.service 运行在 8000，ifund.service 运行在 8003。dashboard 还配置了 RESONANCE_URL（默认 8002），但它不是当前数据大盘主要数据源。

### 1.2 各页面目前监控的内容

| 页面/实现 | 当前监控内容 | 数据来源 | 当前刷新/触发方式 | 主要限制 |
|---|---|---|---|---|
| 数据大盘 page_data_board.js | 离线表数量、各表最新日期、missing/stale/empty/unknown 状态；fin-data 任务最后状态；静态权限缺口；ASPD 探测汇总；iFund 基金/NAV/持仓等统计 | fin-data composite/data-board/overview；fin-data MySQL；probe_stats_latest.json；iFund /api/stats | 前端每 60 秒轮询；后端成功结果默认缓存 15 分钟；页面刷新按钮仍取同一缓存 | 主要是“最新日期”检查；不检查通用字段格式、空值、重复、参照完整性、失败队列深度；页面轮询不能缩短后端缓存 |
| 质量巡检 page_jobs.js | coverage、freshness、completeness、consistency、interruption 五张卡，显示最新分数和 pass/warn/fail/n/a | fin-data quality/report，结果表为 ops_quality_results；告警表为 ops_quality_alerts | 页面每 15 秒轮询；可 POST quality/run 手动巡检；fin-data scheduler 默认每日 23:30 执行 | 只覆盖 fin-data 当前定义的 A 股日线/ops.jobs 检查；报告只有最新结果，没有趋势、检查运行状态、失败队列和 iFund 结果 |
| 系统页 page_system.js | fin-data API/DB 健康、ASPD 各来源最近实际调用、来源能力清单、API 用量、镜像/cron 等 | /health、/aspd/health、/aspd/sources、管理 API | 初始加载后约 30 秒刷新；ASPD 健康是被动记录最近一次真实调用 | 服务健康不等于数据质量；ASPD 不是主动探测；数据大盘没有复用完整的 /health/dashboard |
| 全局 alerts api/alerts.py + static/app.js | OpenCode cron 最近失败、memory 自动文件过多 | dashboard 进程内 _alerts、OpenCode cron JSONL、memory 目录 | 全局前端约 120 秒调用 /api/alerts/check；也可手动检查 | 内存存储、最多保留 100 条、去重窗口 60 分钟；没有调用数据大盘、quality runner 或 iFund 自检 |
| SSE api/sse.py | 客户端连接数和心跳 | dashboard 进程内 SSE client 集合 | 连接后立即心跳，之后约 30 秒一次 | 没有事件队列和广播，不能推送质量变更或恢复事件 |

### 1.3 数据大盘实现细节

实现文件为 fin-data composite_routes/data_board.py，前端为 dashboard static/findata/page_data_board.js。

当前汇总字段和逻辑：

- 通过 SHOW TABLES 与 information_schema 自动发现表，跳过 *_bak 以及 cron_tasks、cron_logs；按业务域分组。时间列通过配置/候选列推断，通常只取 MAX(time_col)，不执行全表 COUNT。
- 表状态为 ok、stale、missing、empty、unknown。日表默认按约 7 个交易日窗口判断，月/季数据有更宽窗口，主数据/行业表主要判断是否存在。
- rows 是 information_schema 的估算值，不是实际行数；没有对字段级空值、类型、取值范围、编码、重复键和跨表关系做通用检查。
- 任务区读取 cron_tasks 及每个任务最近的 cron_logs，目前只呈现启用/暂停、cron 表达式和最后一次状态，不计算连续失败、错过调度、运行时长、心跳、pending/running/failed 队列。
- health 读取 logs/probe_stats_latest.json，展示探测总数、200/4xx/5xx/timeout、成功率等；没有把文件的生成时间是否过期纳入状态。
- ifund 由 fin-data 用约 2.5 秒超时直接 GET iFund /api/stats，展示基金数量、最新净值日、持仓/快照/修复队列等汇总。
- 前端 KPI 是数据表数、异常数（missing+stale）、端点可用率、5xx 数、iFund 基金数、iFund 净值日；域卡片显示表数及每张表的最新日期和状态灯。
- 后端整体缓存成功结果 15 分钟、失败结果 5 分钟的意图没有完全生效：缓存 TTL 判断使用 payload["ifund"]，即使 iFund 返回 {"error": ...} 仍是非空字典，失败结果也可能按成功 TTL 缓存。
- 所有域使用 mirror_a_daily 的单一 benchmark date 作为参考之一；没有统一使用交易日历，也没有根据每个源的 SLA、频率和时区计算 data_as_of。

### 1.4 fin-data 质量巡检与自检能力

fin-data 已经有比数据大盘更完整的 quality runner：

- 默认检查包括 daily_kline coverage、freshness、completeness、consistency 和 ops.jobs interruption。
- coverage 会找覆盖率、尾部缺口和窗口内断点；freshness 比较日线最大交易日和交易日历；completeness 检查 close/vol 空值或零值；consistency 检查代码后缀、无日线标的、孤儿日线等；interruption 检查运行中的任务 heartbeat。
- 结果写入 ops_quality_results，告警写入 ops_quality_alerts，可按环境变量配置邮件；build_report 只返回每个检查类型的最新结果和待处理告警数。
- scheduler 默认每日 23:30 调用 run_daily_check()。runner 在发现问题时还会创建/追加 daily_kline 回补任务，因此手动 quality/run 不是纯读取动作，具有写结果、写告警和可能触发回补的副作用。
- health/dashboard 能按若干固定数据源、cron 最近状态和 ASPD 最近失败给出 warnings，但数据大盘和系统页没有把它作为统一质量报告来源。

因此，现有能力不是“没有质量检查”，而是“检查已经分散在数据大盘、quality runner、health dashboard、ASPD 状态和 iFund CLI 中，缺少一个可聚合的结果协议和持续告警层”。

### 1.5 iFund 自检现状

/root/workspace/ifund/backend/scripts/data_selfcheck.py 是只读 immutable SQLite 快照自检，覆盖：

- fund：基金数、重复 code、空名称/类型；
- fund_details：覆盖率、7 日陈旧、最新抓取、关键字段空值和范围；
- fund_holdings：覆盖率、股票代码格式、持仓比例范围、最新季度合计；
- fund_nav：最新净值、累计收益、异常净值/累计净值、日收益异常、复权净值覆盖；
- trade_dates、stock_industry、fetch_tasks 残留、nav_repair_queue、快照和 AI 分析覆盖。

但它目前仍是脚本输出 JSON/文本的单次工具，未持久化 run/check 结果，未提供 API，未上报 dashboard，也没有统一的 run_id、结束时间、检查耗时、告警状态和恢复事件。脚本中净值窗口还存在硬编码日期 2026-07-15，应改为基于运行日期或交易日历动态计算。

iFund /api/health 当前只返回固定 status: ok，不验证数据库、任务 worker 或数据时效；/api/stats 是给数据大盘消费的汇总统计，不是完整质量报告。/api/stats 和自检均采用 immutable 快照，SQLite WAL 中尚未 checkpoint 的变化可能不会被读到，返回值应带上 snapshot_at/读取模式并明确其时效。

### 1.6 当前预警机制结论

当前实际可以看到的“预警”分为三种，但互不相通：

1. 数据大盘的 missing/stale 状态灯：只展示，不生成 dashboard alert，也没有确认、负责人、持续时间和恢复事件。
2. fin-data quality runner 的 ops_quality_alerts 及可选邮件：有结果和告警落库，但 page_data_board.js、dashboard api/alerts.py、SSE 都没有消费它。
3. dashboard api/alerts.py 的 cron/memory 告警：只检查 dashboard 运行环境，不代表业务数据已新鲜或完整。

结论是：当前系统能在人工打开页面后“看见”部分问题，不能保证在页面未打开时及时发现、统一归因、告警、升级和闭环。

## 二、面板升级方案

### 2.1 先统一质量结果协议

建议由 ifund、fin-data 各自负责本域检查，由 dashboard 负责聚合、展示和跨域告警；dashboard 不直接查询两个域的业务表。两域都提供版本化的只读报告接口，dashboard 只依赖协议字段，不依赖内部表名。

建议的最小结果信封：

| 字段 | 说明 |
|---|---|
| schema_version | 协议版本，避免后端升级导致面板静默误读 |
| service/domain/source/check_id | 服务、业务域、数据源和检查项的稳定标识 |
| run_id、started_at、finished_at、duration_ms | 一次检查的可追踪身份和耗时 |
| checked_at、data_as_of、expected_by | 检查时间、数据实际截至时间、按 SLA 应到时间 |
| status、severity | ok / warn / critical / unknown；后者表示检查失败或证据过期，不得当成正常 |
| metric、value、unit、threshold | 指标、数值、单位和阈值，避免百分比/金额/日期混用 |
| sample_size、window、calendar | 样本数、观察窗口、交易日历/自然日规则 |
| error_code、error_message、evidence | 失败原因、摘要和可跳转的日志/任务/样本证据 |
| owner、labels | 责任域、市场、表、任务、源等过滤标签 |

### 2.2 统一指标口径

建议至少统一以下七个维度。每个维度既返回数值，也返回阈值、窗口和证据。

| 维度 | 统一定义 | 典型指标 |
|---|---|---|
| 覆盖/缺失 coverage | 在指定期望集合内，实际存在且可用的对象/日期/记录比例 | 证券覆盖率、基金净值覆盖率、缺失交易日数、缺失标的数 |
| 新鲜度/延迟 freshness | 当前时间或最近应到时间与 data_as_of 的差，按源频率和交易日历计算 | lag_minutes、lag_trade_days、超过 SLA 的源数 |
| 完整性 completeness | 必填字段、关键值和关键记录是否存在且满足非空规则 | null_rate、zero_rate、关键字段缺失数 |
| 有效性/格式 validity | 类型、编码、代码、日期、数值范围、枚举和精度是否正确 | invalid_code_count、bad_date_count、out_of_range_count |
| 一致性 consistency | 主从、跨表、跨市场、聚合值和业务约束是否相符 | 重复键、孤儿记录、持仓合计超限、NAV/累计 NAV 不一致 |
| 连续性/断更 continuity | 预期调度是否按时执行、时间序列是否出现中断或异常空洞 | missed_run、gap_count、last_success_at、failure_streak |
| 运行与队列 ingestion/queue | 采集任务、重试、失败、死信和回补是否积压 | pending/running/failed 数、最老失败年龄、重试次数、队列吞吐 |

状态规则建议：

- missing 只表示“按该数据源的日历和 SLA 应该存在，但没有”；合法的空表、尚未到期的月/季数据不能误报 missing。
- stale 表示数据存在但超过该源的 freshness threshold；threshold 必须随日/周/月/季频率配置。
- invalid/format_error 表示记录存在但不满足字段或业务规则；不能只用表级 latest date 掩盖。
- unknown 表示检查本身失败、报告过期、源不可达或快照不完整；总览应单独计数。
- 域状态采用最严重状态归并：任意 critical 则域为 critical；无 critical 但有 warn 则为 warn；没有有效证据则为 unknown。评分可作为辅助排序，不能用平均分冲掉一个 critical。
- 任何总分都不把 unknown 当 0 分或 100 分；应同时展示状态、分数和证据覆盖率。

面板总览至少应有：

critical_count、warning_count、unknown_count、domain_ok_ratio、coverage_pct、max_freshness_lag、format_error_count、continuity_break_count、failed_queue_depth、oldest_failed_age、last_success_at、last_report_age。

### 2.3 及时发现机制

建议把“检查执行”和“页面刷新”彻底解耦：

1. 每个域按数据 SLA 运行检查：高频行情/任务心跳按分钟级，日线/基金 NAV 按数据落库窗口，月度/季度数据按相应截止时间。没有新数据也要产生 heartbeat/report，避免“没有报告”被误当成没有问题。
2. 检查结束即写入结构化结果并发送质量事件；dashboard 后端维护短周期聚合快照。轮询作为兜底，建议 30～60 秒；聚合快照 TTL 建议不超过 1～2 分钟，高频源按需缩短。
3. 扩展现有 SSE：从“只发心跳”改为带队列的 quality.changed、quality.alert、quality.recovered 事件。页面未打开时，dashboard 后台检查/聚合仍应运行；SSE 只是在线用户的低延迟展示通道。
4. 质量告警做持久化、指纹去重、首次/最近发现时间、连续失败次数、确认人、负责人、升级级别和恢复事件。告警指纹至少由 domain、source、check_id、scope、错误类型组成。
5. 设置滞回规则：短暂抖动先 warn，连续多次或超过硬 SLA 才 critical；恢复时发 recovered。告警通道可先接 dashboard + 邮件，再按需要接企业 IM/webhook。
6. 对检查源自身建立“报告过期”告警：例如 probe_stats_latest.json 超过允许年龄、iFund 自检连续没有 run、quality runner 没有 heartbeat，都要报 unknown/critical，而不是继续展示上一次绿色结果。
7. 数据大盘后端当前的 15 分钟缓存应改为短 TTL，并支持明确的 max_age/force_refresh 语义；修复失败结果按成功 TTL 缓存的问题。即使保留缓存，也必须返回 generated_at、cache_age、source_report_age 和 is_stale。

建议的发现时限目标：

- 任务断更、服务不可达、失败队列突然增长：1～2 个检查周期内进入面板，5 分钟内产生告警。
- 日线/NAV 等批处理数据：超过 source SLA 后一个检查周期内告警。
- 告警恢复：下一次成功检查或明确补数完成后立即更新，不等待页面手工刷新。

### 2.4 面板展示层升级

建议把当前“数据大盘”和“质量巡检”合并成一个质量中心，保留任务操作入口但不再分散质量状态。

页面结构建议：

1. 顶部状态栏：总体状态、最后聚合时间、最老报告年龄、缓存是否过期、报告覆盖率；如果聚合源失败，显示“数据不可用/unknown”而不是沿用绿色。
2. 核心指标卡：critical、warning、unknown、正常域比例、最大延迟、缺失记录/日期、格式异常、失败队列、最老失败任务。
3. 业务域矩阵：iFund、fin-data A 股、港美、基金/ETF、宏观、债券、贵金属、策略、运维等按状态排序；每域显示覆盖率、最新截至日、SLA、检查时间和负责人。
4. 异常列表：按严重级别、首次发现、持续时间排序。列出 source/table/task、实际 data_as_of、expected_by、lag、缺失/异常数量、连续失败、队列深度、错误摘要、证据链接和处理状态。
5. 趋势区：24 小时/7 天 coverage、freshness lag、格式异常数、队列深度、失败率及告警数量；不要只显示一个当前分数。
6. 任务/依赖视图：计划时间、最近成功/失败、耗时、heartbeat、重试、失败队列、上下游依赖，区分“任务失败”和“任务成功但数据为空/滞后”。
7. 详情抽屉：展示检查规则、阈值、窗口、样本、原始错误、run_id、日志/任务链接；可跳转到 fin-data/iFund 的任务详情。修复动作应明确授权并与只读诊断分开。
8. 筛选和可读性：按域、市场、严重级别、责任人、数据截至日、状态过滤；状态灯旁必须有文字和时间，不依赖颜色；显示 source report age 和快照模式。

### 2.5 ifund/fin-data 接口对接设计

#### iFund

- 将 data_selfcheck.py 的检查函数提取为可复用的 selfcheck service/library，保留 immutable 快照的低干扰特性，但把运行日期、窗口和交易日历参数化，删除硬编码日期。
- 增加只读接口，例如 GET /api/v1/quality/report、GET /api/v1/quality/runs/{run_id} 和 GET /api/v1/quality/alerts。接口返回统一协议；/api/stats 保持兼容，作为摘要适配层，不再作为质量唯一来源。
- 增加自检 runner 的 run 元数据和结果留存：run_id、started/finished、snapshot_at、snapshot_mode、各 check 结果、issue 数、错误信息。可落 iFund 专用结果表或结构化结果文件，但必须可被 API 稳定读取。
- /api/health 应改为实际检查应用、数据库连接、任务 worker/队列和最近成功数据；数据过期应返回 degraded，而不是固定 ok。
- immutable SQLite 读取要暴露 snapshot_at/WAL 可见性；如需要强一致的最新统计，应提供受控只读连接/副本，不能让面板误以为快照已包含所有写入。

#### fin-data

- 以统一协议包装现有 data-board、quality runner、health/dashboard、ASPD health 和 health probe；保留旧接口兼容，新增按 domain/source/check 聚合的版本化接口。
- 质量 runner 增加表级与字段级结果、报告年龄、队列/失败连续性和证据引用；data-board 的 MAX 日期检查作为 freshness/continuity 的一个检查，而不是完整质量结论。
- quality/report 保持纯读；quality/run 应明确鉴权、异步运行和副作用。写结果/发告警/自动回补建议拆成显式的 remediation 操作，避免一个“巡检”请求隐式创建回补任务。
- 将 health probe 的探测时间、tier、endpoint 版本和结果年龄纳入统一结果；探测被停用时要直接显示 unknown/disabled，而不是继续使用旧的 probe_stats_latest.json。
- 修复数据大盘错误 TTL，并让 benchmark 使用源级交易日历/SLA；实际行数、字段规则、重复/孤儿关系可按高价值表逐步增加，不必一开始全库全字段扫描。

#### dashboard

- dashboard 增加跨域聚合层（建议 GET /api/quality/overview），并行读取 fin-data/iFund 的只读质量报告，做协议校验、超时、版本兼容和状态归并。任一域不可达时只将该域标为 unknown，并保留其他域结果。
- 聚合层保存当前快照和告警状态，或调用一个独立的质量告警 worker；不要依赖浏览器打开页面才执行检查。
- 使用 FIN_DATA_URL、IFUND_URL 等现有配置，统一记录 upstream、请求耗时、HTTP 状态和 report age。对 /api/findata 的反代错误要映射为 source unavailable，而不是普通空数据。
- 现有 api/alerts.py 可作为展示/确认入口的兼容层，但告警记录应迁移到持久化质量告警存储；现有 SSE 需要真正的事件队列。

建议目标请求面：

| 用途 | 建议接口 | 语义 |
|---|---|---|
| 域报告 | fin-data /api/v1/quality/report、iFund /api/v1/quality/report | 单域最新聚合报告，纯读 |
| 历史与趋势 | 两域 /api/v1/quality/runs | 按时间、域、check 查询，纯读 |
| dashboard 总览 | dashboard /api/quality/overview | 并行聚合、归一化、返回 snapshot_age |
| 实时事件 | dashboard /api/sse/events 的质量事件 | changed/alert/recovered，带 event_id |
| 告警处置 | dashboard /api/quality/alerts/* | 确认、关闭、升级，需鉴权和审计 |
| 主动执行 | 两域显式 run endpoint 或 ops job | 异步、可追踪、明确副作用和权限 |

### 2.6 分阶段落地

| 阶段 | 目标 | 关键产物 |
|---|---|---|
| P0 基线修正 | 先让现有数据可信 | 统一状态/SLA/交易日定义；补 generated_at/report age；修复失败缓存 TTL；iFund 去硬编码日期；标记 probe 停用/旧快照 |
| P1 域适配 | 两域都能输出统一报告 | iFund selfcheck API/留痕；fin-data 包装 quality/data-board/health；统一字段、错误码、run_id、证据 |
| P2 质量中心 | 面板统一展示 | /api/quality/overview、指标卡、异常列表、趋势、域详情、unknown 和缓存过期提示 |
| P3 及时告警 | 页面外也能发现 | 后台调度、SSE 事件、持久化告警、去重/滞回/恢复、邮件或 IM |
| P4 闭环治理 | 从发现到修复可追踪 | 负责人/owner、任务依赖、回补结果、审计、SLO 报表；修复动作与只读巡检分离 |

验收标准建议：

- 两域每个纳入范围的数据源都有最新 report 或明确 unknown，且能追溯到 run_id 和证据。
- 页面未打开时，断更、源不可达、失败队列积压仍能产生事件和告警。
- 报告超过允许年龄、探测器停用、iFund 快照不可见时不会保持绿色。
- 面板能分别回答“缺什么、晚多久、格式哪里错、断了几次、失败队列多大、谁负责”。
- 聚合失败不会覆盖其他域结果；所有时刻都展示数据截至时间和报告年龄。
- 诊断接口纯读；任何写结果、发告警、回补和处置动作均有明确权限、run_id 和审计。

## 三、myfund 散落同步/抓取归并判定

### 3.1 判定原则

按“数据主权”而不是“谁当前写了缓存”归类：

- 公募基金的 NAV、基金详情、持仓、基金交易日历、修复队列和抓取任务属于 iFund。
- A 股、港股、美股、上市 ETF 的证券目录、行情、K 线、市值和市场数据接口属于 fin-data。
- myfund 的用户自选股、任务上下文、按用户生成的快照文件和本地展示缓存属于 myfund；这些是消费层状态，不改变上游数据域归属。
- 上市 ETF 同时具备基金属性和交易标的属性：基金 NAV/详情/持仓走 iFund，上市交易行情、证券目录、份额/市值等市场字段走 fin-data。本清单中的脚本均属于后者。

### 3.2 生产脚本归并清单

| 脚本/当前调度 | 类别 | 归并目标域 | 理由 | 迁移难点与依赖 |
|---|---|---|---|---|
| scripts/refresh_quotes.py；每 15 分钟 | 自选列表实时行情与 52 周高低价刷新，写 myfund quote_cache | **fin-data（取数与标准化）**；myfund 保留自选列表驱动和本地缓存适配器 | 实时批量行情调用 fin-data /api/v1/realtime/quotes；52 周数据调用 fin-data 的 XTick K 线、web history 或 ETF 日线；覆盖 A/HK/US/上市 ETF，不是公募基金 NAV | 依赖 myfund watchlist_item、quote_cache、app.quotes 和 symbol/market 映射；保留 3 秒行情 TTL、52 周 TTL、批量/限流和用户范围；需明确 change_pct、币种、交易所时区和旧值保留规则。若整脚本搬到 fin-data，会把用户状态错误带入数据域，建议只迁取数/编排核心，保留 myfund write-back |
| scripts/refresh_market_cap.py；每天 02:20 | A/HK/US/上市 ETF 市值或份额规模刷新，写 myfund quote_cache | **fin-data（主）**；myfund 保留面向自选标的的缓存写入 | A 股从 fin-data tushare/stock/daily-basic 取 total_mv；港美从 fin-data web/quote 取 market cap；上市 ETF 从 fin-data tushare/etf/share-size 取规模；.OF OTC 基金明确跳过 | 依赖标的筛选、fin-data 权限/限流、total_mv/total_size“万元→元”单位换算、HK/US 代码映射和最近交易日；需要统一 currency/as_of/unit/provenance，防止上游空值覆盖旧值；本地 quote_cache 不应成为 fin-data 的 canonical storage |
| scripts/sync_security_catalog.py；每天 02:10 | A/HK/US/上市 ETF 证券主目录同步，重建 myfund security_catalog | **fin-data（canonical master）**；myfund 改为读取版本化目录 | 调用 fin-data stock/basic、hk/basic、us/basic、etf/basic；范围是市场交易标的，不含 OTC 公募基金；证券目录和交易属性属于 fin-data | 当前 _upsert_many 先 DELETE 再 bulk replace，迁移前必须改成版本化快照/原子切换或增量 diff，防止上游空结果清空本地目录；处理 5000 条上限、代码前缀分页、交易所/市场/ETF 类型归一化、停牌/退市标记、字段向后兼容；myfund 搜索、自选校验和 API 消费者要切到 fin-data 目录版本 |
| scripts/fetch_snapshot.py；按任务/按需，无固定 root cron | A/HK K 线预取和任务快照文件，优先本地 XTick，回退 fin-data Tushare/market 接口 | **fin-data（数据源能力）+ myfund（任务编排/快照存储）** | 调用 fin-data xtick/kline-local、tushare/stock/quote/daily 等，属于非公募市场时间序列；输出是 myfund 按 task/run 组织的文件快照，不是 iFund 基金库同步 | 依赖 myfund task_id/run_id、app.snapshot 的目录和原子写入、period/market 参数、A/HK fallback 顺序；迁移应先定义统一 K 线 schema、as_of、source、fallback、错误和快照版本，避免 fin-data 与 myfund 双写同一文件；用户任务/提示词消费仍应留在 myfund |

### 3.3 不应误归并的脚本

以下脚本不应作为生产数据同步迁到两个数据域：

- iFund 的 daily_nav_sync.py、quarterly_holdings_sync.sh、基金 detail fetch 等公募基金同步继续留在 iFund；它们承担基金 NAV/详情/持仓主数据和 fetch_tasks 语义。
- myfund fin_data_mcp.mjs、ifund_mcp.mjs 是只读 REST/MCP bridge，不是同步任务；应随消费端保留，改为调用新版本化接口。
- fund_watchlist_smoke.py、各类 *_smoke.py、verify.sh 是验证/冒烟脚本，不应纳入生产调度。
- migrate_*.py 是一次性 schema/数据迁移，不是持续同步；需单独做迁移审计，不应和 fin-data/iFund 的日常抓取合并。

### 3.4 推荐迁移顺序与边界

1. 先在 fin-data 固化证券、行情、市值、K 线的 schema、单位、交易所/市场编码、data_as_of 和来源字段，保证接口可重放、可限流、可追踪。
2. 将 myfund 四个脚本拆成“fin-data 取数/标准化”和“myfund 用户范围/本地消费”两层；先切换读取，保留旧脚本只读对比输出，禁止双写产生两个不一致主库。
3. 证券目录先做版本化原子发布，再迁移行情和市值；目录是 symbol 映射、自选列表和所有刷新任务的共同依赖。
4. K 线快照最后迁移取数实现，先验证本地优先、远端回退、时间周期和文件协议；myfund 的 task/run artifact 继续由 myfund 管理。
5. 待数据质量中心能监控上游成功率、延迟、格式、断更和队列后，再停用旧 cron。当前确认的 root cron 为 sync_security_catalog.py 02:10、refresh_market_cap.py 02:20、refresh_quotes.py 每 15 分钟；fetch_snapshot.py 没有固定 root cron，应按调用方逐一盘点。

最终域边界可以简化为：

~~~text
iFund
  └─ 公募基金 NAV / 详情 / 持仓 / 基金抓取与修复任务

fin-data
  └─ A股 / 港股 / 美股 / 上市ETF 的目录、行情、K线、市值与市场数据质量

myfund
  └─ 用户自选范围、任务编排、展示缓存、按任务生成的快照 artifact
~~~

