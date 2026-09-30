# fin_data 非公募数据同步机制审查与重构方案

> ⚠️ 时效性说明（2026-09-30）
> 本文保留历史决策与规划原文；旧限频、US 日线只能逐证券及据此估算的调用量、耗时不再作为当前同步依据，其他历史内容不变。
> `hk_daily` 以 0.3s 间隔连续调用 6 次全部成功，旧“1 次/分钟～1 次/小时硬限频”假设不成立；按 `trade_date` 一次拉当天全市场，正常每日 cron 无该限频瓶颈。（2026-09-30 实测更新）
> `us_daily` 单页 8,000 行且支持 `offset`；实测 `2026-09-28` 数据 3 页拉全 17,913 只、约 4.5s。同步口径为按日分页 `per_trade_date_paged`，旧“最多 6,000 行、不能覆盖完整 universe、必须逐证券／per_symbol_full_universe”结论错误；一个交易日可需多次分页请求。（2026-09-30 实测更新）
> 本轮确认的 `jobs/rate_limit.py` 配置口径为 `us_daily` 60/min、1.2s，`hk_daily` 1/min、3600s；这是本地节流配置，不是上游硬限频，正常每日同步无实际约束。本文不据此推断历史回补的吞吐上限，亦不将日线实测外推至复权因子等接口。

审查日期：2026-09-02
审查范围：A 股、港股、美股及其行情、基础资料、资金流、文本、宏观、债券、贵金属等非公募数据同步链路。
目标：为后续实施提供统一的任务、数据源、增量、落库、重试、质量监控和目录命名方案。

## 0. 审查边界、方法与结论摘要

本次只做静态审查和只读运行态核对，检查了 services/fin_data 的入口、客户端、任务队列、质量模块、迁移脚本、文档、root 用户 crontab，以及 fin-data.service 的配置和状态。没有运行任何数据抓取、回填、迁移、apply、repair 或写库脚本，没有提交代码变更。

当前最重要的结论如下：

1. 生产调度存在三套事实来源：root crontab、应用进程内 APScheduler、cron/fin_data_crontab.txt。它们的任务、时间和环境变量并不完全一致；长期目标必须只保留一个持久化调度平面。
2. A 股已有 ops_incremental_daily 的 canonical 写入路径，但 HK/US 仍大量依赖 data_mirror 或脚本级回填。Google/Yahoo 入口主要写 mirror_us_daily，没有稳定地进入 market_daily_kline 的统一链路，数据域存在“有数据但不是主表”的分叉。
3. 关键失败路径会被记录为 warning 或直接返回 0。部分任务即使只成功一部分、没有数据、使用了旧数据，也可能被调度器视为成功。
4. MySQL 连接目前是线程本地长连接加若干直接 pymysql.connect 的混合模式，不是有边界的连接池；HTTP 会话、异步 Yahoo 会话和子进程的生命周期也不统一。
5. 增量游标多数是全局 MAX(trade_date) 或“最近若干工作日”，没有稳定的“数据集 × 市场 × 标的 × 数据源”水位；交易日历失败时还会退化为自然工作日。
6. 已有质量检查、任务日志和镜像状态，但主要覆盖 A 股 market_daily_kline 的覆盖率/新鲜度/完整性，尚不能回答 HK/US、源站、fallback、延迟、重试、空响应和 canonical/mirror 一致性问题。

建议将该域重构为一个以数据库任务状态为中心的同步引擎：调度器只负责发起任务，数据源适配器负责请求，标准化层负责校验，幂等 sink 负责事务落库，重试/DLQ 负责失败闭环，质量发射器负责输出统一指标；API 进程不再承担同步 worker 的核心职责。

## 1. 现状基线

### 1.1 运行态与配置事实来源

| 组件 | 当前事实 | 主要风险 |
|---|---|---|
| fin-data.service | User=root；启动 uvicorn app.main:app；同时启动应用内 cron 和 job worker；加载 .env 与 /etc/fin-data-prod.env | API 进程、调度器、任务 worker 生命周期耦合；root 权限过大 |
| root crontab | US Google 06:10、US Yahoo 每 30 分钟、A/HK kline stats 22:30/22:40，以及若干已注释任务 | 与应用内调度重复或漂移；US 两条 live 任务只显式加载项目 .env，没有显式加载 prod env |
| cron/fin_data_crontab.txt | 仍保留一组旧的高频 crawler 命令 | 不能作为生产事实来源，容易被误执行或误认为已上线 |
| 应用内 APScheduler | cron/scheduler.py 注册 ops incremental、quality；cron/cron_store.py 注册大量内建 crawler | 任务配置落在应用数据库/代码两处；服务重启会重写内建任务定义 |
| data_mirror 内部 cron | 21:00 做近几日 A/HK 等镜像刷新 | 有独立状态和限速逻辑，但不进入统一任务状态；明确排除 us_daily |

docs/ARCHITECTURE.md 已将 live crontab 标为权威，并记录了 2026-09-01 生产数据库凭据从项目 .env 移到 /etc/fin-data-prod.env 的变化；但现有脚本和 live crontab 并未全面收敛到这个约束。

### 1.2 当前架构分层

当前代码大致有以下四类入口：

- API 进程启动的 APScheduler：app/main.py 启动 cron scheduler、mirror cron 和 job worker。
- 旧式外部 shell/cron：root crontab 直接执行 scripts/*.py。
- 任务队列：ops_jobs 及 jobs/job_worker.py，核心 handler 主要是 A 股 daily kline。
- 单脚本 crawler：crawl/*.py，各自维护 HTTP、重试、数据库连接、文件状态和落库逻辑。

这四类入口没有共同的 run、attempt、watermark、source health 和质量事件模型。因此当前“任务运行成功”与“数据已按期、完整、进入正确主表”不是同一个语义。

## 2. 同步任务清单

下表按“一个可独立调度/监控的数据集”归并任务；只读 query_*、一次性 migration、DDL/apply、repair/cleanup 在表后单独分类。

| 编号 | 当前任务/入口 | 数据源与范围 | 当前调度/频率 | 主要落库表或文件 | 当前增量、限速与失败语义 | 现状判断 |
|---:|---|---|---|---|---|---|
| 1 | ops_incremental_daily；jobs/handlers.py | Tushare trade_cal、daily、daily_basic、adj_factor；A 股 | 应用内 15:10、16:40、22:10 工作日 | market_daily_kline、market_daily_basic、market_adj_factor | 通过 Tushare client pool 和 jobs.rate_limit；按任务窗口处理，核心水位依赖全局最大交易日；分块提交 | 当前最接近目标主链路，但仍需改为按标的/数据集水位，并完善失败闭环 |
| 2 | data_mirror_daily_refresh；data_mirror/_cron.py | Tushare A daily/basic/adj、HK daily、申万 sector | 应用内每日 21:00；A 近 2 个工作日、HK 近 1 个工作日 | mirror_a_daily、mirror_a_daily_basic、mirror_a_adj_factor、mirror_hk_daily、sector mirror | 每日按最近工作日拉取，单日/单源循环；独立 sleep/retry；不拉 US；汇总只写日志 | 适合作为受控缓存刷新，不应继续承担 canonical 主链路 |
| 3 | kline_stats；crawl/crawl_kline_stats.py | Eastmoney clist，失败时 Tencent；读取 A canonical/mirror | 应用内 15:30，root crontab 22:30，存在双调度 | market_kline_stats，兼容旧 kline_stats | 统计/重算窗口；源站 fallback；没有统一 run 去重 | 同一业务有两个调度面，且统计依赖上游是否已刷新 |
| 4 | hk_kline_stats；crawl/crawl_hk_kline_stats.py | mirror_hk_daily，名称映射用 Tushare/镜像 | root crontab 22:40 | market_hk_kline_stats，兼容旧 hk_kline_stats | 依赖镜像，按 lookback 计算；dual write/旧表兼容 | 依赖链隐式，镜像过期时仍可能生成“成功”统计 |
| 5 | hk_basic；crawl/crawl_hk_basic.py | Tushare hk_basic | 应用内每日 16:20 | hk_basic/instrument 相关表 | 全量或 list_status=L；分块 upsert | 可保留，但应归入 instrument master 同步并使用共享 calendar |
| 6 | backfill_hk_daily.py | Tushare hk_daily | root/manual；默认从 2026-07-28 开始，约 1 小时一次 | mirror_hk_daily | 只按自然工作日候选，读取已存在日期；默认 sleep 3600；没有持久游标 | 适合改为 durable backfill job；不应继续单独维护数据库连接和日历 fallback |
| 7 | backfill_us_daily_google.py | Google Finance 页面；约 130 个硬编码 US symbol | root crontab 06:10，周二至周六 | mirror_us_daily | 每个 symbol 每次请求 window=1Y；固定 UA、随机 sleep、requests retry；session 未关闭；部分失败仍返回 0 | 高风险 fallback/回填脚本，成本高、解析脆弱、没有 canonical 写入和严格失败状态 |
| 8 | retry_us_daily_yahoo.py | Yahoo probe + yfinance | root crontab 每 30 分钟 | mirror_us_daily | 15 个硬编码 symbol；每次 period=1y；AAPL 探测；marker；无任务锁，部分失败仍返回 0 | 应合并到 US adapter 的重试队列，不应以 cron 重复全量下载 |
| 9 | job handler 的 HK/US 分支 | Tushare，失败时 mirror/yfinance/Yahoo v8 | 当前只由显式 symbols 触发；默认 overseas 全市场跳过 | canonical/mirror 取决于 handler 路径 | fallback 链逐标的调用；Yahoo v8 固定取 range=1mo 再过滤 | 有复用潜力，但没有被纳入稳定的 HK/US 全市场调度 |
| 10 | fill_hk_us_basic.py | Tushare hk_basic/us_basic，失败时本地 HTTP | manual | core_instruments | 先网络抓取，再分块写；但连接在网络阶段已打开；HK/US 一方成功即可能返回 0 | 应改为 instrument master job，网络和 DB 事务解耦 |
| 11 | crawl_etf.py | Tushare ETF basic/daily | 应用内 16:35 工作日；支持近一年 backfill | ETF basic/daily 表 | 增量使用单一 MAX(trade_date)；每个交易日请求，分块提交 | 可复用统一 daily engine；需改为按 ETF/日期水位 |
| 12 | backfill_etf_only.py、backfill_etf_hk.sh | 内部 bond ETF HTTP、ETF/HK 组合脚本 | manual/one-off | bond ETF 或 ETF daily、HK basic | 直接 HTTP + PyMySQL；没有统一 checkpoint | 移到 backfills/，标明数据集和副作用，禁止伪装成日常同步 |
| 13 | crawl_ths_flash.py、scripts/sync_to_db.py | 同花顺/10jqka flash | 应用内约每 10 分钟；root 旧任务已注释；文件 replay 可手工执行 | JSON state、text_news_flash、旧 ths_flash | JSON 日状态、分页、固定指数退避；DB 错误只打印；replay 无 durable run | 需要 source adapter + 文本 sink；文件落盘和数据库状态应统一 |
| 14 | crawl_yp_topic.py | upchina/yp topic | 应用内约每 15 分钟 | flow_concept_topic、flow_topic_stocks、旧表 | 按日期/主题循环；请求失败按日期继续；最终可能返回 0 | 主题粒度 checkpoint 和空响应校验缺失 |
| 15 | crawl_xuangubao_pool.py | 选股宝 7 类 pool | 应用内约每 19 分钟 | JSON、flow_stock_pool、旧表 | 每 pool 最多 3 次尝试，固定 sleep；单 pool 失败可能只记错误列表 | 可纳入 flow dataset，需统一 response fingerprint/失败状态 |
| 16 | crawl_eastmoney_org_trade.py | Eastmoney 机构交易/龙虎榜 | 应用内约每 25 分钟，另有 EOD 17:00 | JSON、flow_dragon_tiger/snapshot | 直接 requests.get，无统一 retry；刷新快照 | 绕过 Eastmoney client policy，需收敛 |
| 17 | crawl_emo_mover_interpret.py、crawl_sentiment_popular.py | Eastmoney/情绪接口 | 应用内约 8 分钟、30 分钟 | text_opinion、flow_popularity、旧表 | emo 当前为骨架；popular 无数据也可能正常返回；请求均有局部 timeout | 数据有效性与“无数据/源不可用”状态必须分开 |
| 18 | ASPD 四类 crawler | CNInfo、同花顺、Eastmoney、mootdx | 应用内研究 18:30、公告 19:00、共识 19:30、F10 20:00 工作日 | text_research_report、text_announcement、fundamental_consensus_estimate、fundamental_f10_profile | 批量、cursor JSON、原子保存、source-specific interval/retry；历史/权限不足时有跳过路径 | 具备较好的 checkpoint 雏形，但尚未统一 run/quality/DLQ |
| 19 | crawl_xtick.py | XTick 历史采集链 | 2026-09-04 起 8 任务全部停用，代码硬停 + guard | 历史表保留、不再写入 | CLI 在 DB/客户端初始化前退出 | 已退役；消费方只读历史并标 stale，禁止恢复重试 |
| 20 | A 股市场阶段任务 crawl_a_share.py | 本地 A 股数据/计算链路 | 09:05 preview、16:30 close、20:35 evening | A-share snapshot、breadth、valuation、AI brief 等 | 多阶段、部分成功；使用 central get_connection | 应从 crawler 中拆成计算/同步步骤，纳入依赖和 SLA |
| 21 | bond/gold/macro/fund market | 内部 bond、GLD/SLV/DXY/CFTC/SHFE、FRED/Tushare、内部 fund API | 债券 08:40/08:55/09:30；黄金 08:40/08:50/09:30；宏观 08:45/08:55；基金 08:42 | bond_*、gold_*、macro_*、fund_market_snapshot | 各自脚本/客户端，部分 HTTP 或文件；失败语义和持久化指标不统一 | 先接入统一 engine 的 auxiliary dataset，不与 equity daily 共享错误策略 |
| 22 | fina event、HSGT、block trade、rate | Tushare dividend/repurchase/share_float、ggt、block trade、利率 | 应用内约 17:25、17:30、17:40、17:45 | fina_*、flow_hsgt_flow、flow_block_trade、rate_* | 文档标注 daily incremental/backfill/upsert；权限、日期和空数据策略分散 | 适合优先迁移到标准化 Tushare adapter |
| 23 | annual macro、mof fiscal、insurance assets、US temperature 等 | FRED、财政/保险/内部数据 | 年度任务集中在 1/2/3 月；US temperature 约 06:30 周二至周六；另有月度任务 | 年度 JSON/宏观和温度表 | 多为低频全量或文件生成，非行情增量 | 单独标记低频数据集，不能混入 daily watermark |
| 24 | backfill_bond_credit.py、backfill_bond_curve.py、backfill_cn_curve.py、backfill_gold_* | 债券曲线、信用、CN curve、贵金属 | manual/backfill | bond/rate/gold 表 | 一次性或回填脚本，可能直接写库 | 归档到显式 backfill 命名空间，增加 dry-run、checkpoint 和审批门槛 |
| 25 | backfill_daily_kline.py、merge_daily_kline_to_market.py | 旧 daily_kline 到 market | retired/one-off | 旧 daily_kline、market_daily_kline | 旧表回填、全量 union、无恢复点；merge 直接 PyMySQL | 只能保留为一次性 legacy migration，不得作为日常同步 |

### 2.1 不应列为“同步任务”的脚本类别

| 当前前缀/示例 | 实际性质 | 处置建议 |
|---|---|---|
| query_tushare_finance.py、query_xuangubao_pool.py、query_jin10.py、query_yp_topic.py | 只读查询 CLI | 移到 tools/query/ 或 cli/read/，名称保留 query，但明确无写入 |
| apply_*.py | DDL、部署、数据补齐或一次性开关 | 按效果改为 migrate_*、rebuild_*、seed_* 或 repair_*，禁止模糊 apply |
| migrate_*.py | 一次性 schema/数据迁移 | 移到 maintenance/migrations/，每个脚本必须有版本、前置条件、回滚/校验 |
| fix_*.py、cleanup_*.py | 修复或清理，可能有破坏性 | 移到 maintenance/repairs/，名称必须包含域/实体/动作，并要求 dry-run 和确认参数 |
| backfill_*.py | 历史回填，当前含有日常任务和 one-off | 仅用于历史窗口；日常补缺统一由 sync engine 的 repair queue 执行 |

## 3. 问题清单（按严重度）

严重度定义：P0 表示可能造成生产数据写错、丢失或不可观测；P1 表示会造成持续缺数、重复抓取、资源泄漏或调度失控；P2 表示可维护性、监控和迁移风险。

### P0

| 编号 | 问题与影响 | 文件:行号证据 |
|---|---|---|
| P0-1 | 生产环境变量注入不一致。db_config 默认 sqlite/root/空密码，并对生产 MySQL 有 hard gate；但 root crontab 的 US Google/Yahoo 任务只 source 项目 .env，两个脚本也没有显式加载 prod env。静态上存在“未写入生产库、写到本地 SQLite 或直接失败”的高风险路径；本次未运行脚本，需在切换前做隔离验证。 | core/db_config.py:53-61,78-94；root crontab:53-54；scripts/backfill_us_daily_google.py:23-27；scripts/retry_us_daily_yahoo.py:19-25 |
| P0-2 | US Google/Yahoo 和 HK manual 主要写 mirror，canonical market_daily_kline 没有统一、可验证的汇入链路。迁移脚本只是一次性将 legacy/mirror 合并，不能证明日常增量会持续同步主表。下游若只读 canonical，会看到缺失；若只读 mirror，又绕过统一数据质量。 | scripts/backfill_us_daily_google.py:1-12,128-159；scripts/retry_us_daily_yahoo.py:1-7,48-95；migrations/phase1_schema.sql:75-121；migrate_phase1.py:609-759 |
| P0-3 | 多个任务将部分失败、无数据、旧数据或源不可用当成成功。调度器因此无法触发可靠重试，质量面板也不能区分“零行是正常交易日无数据”与“爬虫失效”。 | jobs/handlers.py:971-1010；scripts/retry_us_daily_yahoo.py:91-95；crawl/crawl_sentiment_popular.py:85-91；crawl/crawl_yp_topic.py:233-272 |

### P1

| 编号 | 问题与影响 | 文件:行号证据 |
|---|---|---|
| P1-1 | MySQL 连接管理混杂。central wrapper 使用线程本地长连接；close() 对 pooled 连接只 rollback、不真正释放底层连接；同时多个脚本直接 pymysql.connect。线程数、任务数和服务生命周期增长时连接边界不清，连接泄漏和连接风暴难以定位。 | core/db_connection.py:188-210,243-275,363-421；scripts/merge_daily_kline_to_market.py:66-83；scripts/fill_hk_us_basic.py:88-112；crawl/crawl_xtick.py:124-142 |
| P1-2 | 增量水位不是按标的/数据集维护。daily handler 以全局最大交易日推断窗口，ETF 也使用单一最大日期；镜像只检查 min/max，不能发现中间缺口。某一标的停牌、晚上市或单标的失败会污染全市场判断。 | jobs/handlers.py:229-271；crawl/crawl_etf.py:278-329；data_mirror/_cache.py:1-23,178-244 |
| P1-3 | US Yahoo v8 每次固定请求最近一个月，再过滤较老窗口；Google/Yahoo 脚本每次按 symbol 下载一年，导致老窗口无法修复、每日重复成本高、易触发 429。 | jobs/handlers.py:577-613；scripts/backfill_us_daily_google.py:30-39,87-125；scripts/retry_us_daily_yahoo.py:48-90 |
| P1-4 | 请求超时不一定终止实际工作。handler 的 daemon thread 超时后仍可能在后台继续网络/数据库操作；cron subprocess 超时没有明确杀掉 process group；Google 每次运行创建 Session 却未关闭，Yahoo 按 event loop 创建的异步 session 也没有完整生命周期关闭。 | jobs/handlers.py:493-510；cron/cron_store.py:782-823；scripts/backfill_us_daily_google.py:128-159；clients/yahoo_finance_client.py:588-607 |
| P1-5 | 限速和重试是进程内、按客户端分散配置的。Tushare pool 有自己的 token bucket，job 有另一套 pace/backoff，mirror、Google、Yahoo、Eastmoney、XTick 又各自 sleep；多进程合计请求量不受一个 source budget 控制，部分重试没有 jitter。 | jobs/rate_limit.py:33-97；clients/tushare_client_pool.py:114-224；data_mirror/_cron.py:29-102；crawl/crawl_eastmoney_org_trade.py:35-65；clients/xtick_client.py:112-191 |
| P1-6 | 调度重复且可能重叠。应用内 kline stats 与 root crontab 同时调度；scheduler 未设置 max_instances=1/coalesce；US Yahoo 每 30 分钟没有任务锁；cron_store 每次服务启动还会重写内建任务定义，可能覆盖 UI 的修改。 | cron/scheduler.py:31-63,121-145；scripts/retry_us_daily_yahoo.py:91-95；cron/cron_store.py:521-545；root crontab:24-28 |
| P1-7 | GET 请求存在写入副作用。HK/US/其他行情查询在 cache miss 时触发 mirror refresh/上游 fallback，多个用户访问同一 symbol 会放大请求和数据库写入；源站异常时还可能返回 stale 数据而不显式标注。 | data_mirror/api.py:113-136；routes/tushare_hk_routes.py:214-255；routes/tushare_us_routes.py:87-127；data_mirror/_cache.py:178-244 |
| P1-8 | dual write 不是原子链路。旧表成功、新表失败时只记录日志；后续没有 outbox、重放和对账状态，长期会出现兼容表与 canonical 漂移。 | core/dual_write.py:1-7,30-45,168-182 |

### P2

| 编号 | 问题与影响 | 文件:行号证据 |
|---|---|---|
| P2-1 | 质量检查主要只覆盖 A 股 market_daily_kline 和 job interruption，缺少 HK/US、每标的覆盖、源延迟、fallback、尝试次数、HTTP 状态、canonical/mirror parity、stale age 等。最新结果按 check type 折叠，也无法直接支持数据质量 dashboard 的 run/step/source 视角。 | quality/quality_runner.py:146-245,248-389,603-702；quality/quality_store.py:1-52 |
| P2-2 | 交易日历失败时回退到自然工作日并继续执行，假期、半日市、时区/DST 和不同交易所日历会被错误处理；镜像 cron 也以最近 weekdays 代替交易所 calendar。 | jobs/handlers.py:157-191；data_mirror/_cron.py:59-67；scripts/backfill_hk_daily.py:64-96 |
| P2-3 | DDL/跨方言适配可能吞错。execute_schema 对部分 MySQL DDL 异常只 warning 并继续；这会把“schema 未达到目标状态”隐藏到后续写入阶段。 | core/db_connection.py:212-241,678-718 |
| P2-4 | 任务命名按历史演化而不是业务动作：backfill_* 同时表示日常修复/一次性导入，apply_* 不能表达副作用，query_* 与写文件/写库边界不够显式；旧表、mirror、canonical 三套词汇共存。 | scripts/ 目录清单；scripts/backfill_daily_kline.py:1-7；scripts/merge_daily_kline_to_market.py:1-10 |
| P2-5 | 文件 state、数据库 cron log、ops job log、XTick 内存 SyncStats 各自记录运行信息，缺少全局 run_id 和 schema 版本；数据库写入还大量按 chunk/log 单独 commit，远程 MySQL 往返成本高。 | crawl/crawl_ths_flash.py:82-123,186-240；jobs/job_manager.py:412-496；crawl/crawl_xtick.py:294-317 |
| P2-6 | 外部源的权限失败、429、空响应、格式变化和业务无数据没有统一分类。XTick 部分已通过退役硬停和结构化降级收口；Eastmoney 部分 crawler 仍直接 requests。 | cron/cron_store.py:147-163；crawl/crawl_xtick.py:1205-1303；clients/aspd_em_client.py；crawl/crawl_eastmoney_org_trade.py:35-65 |

## 4. 目标架构与重构原则

### 4.1 目标数据生命周期

建议明确三类数据层：

1. core_* 和 market_*：对 API、策略和 dashboard 提供稳定契约的 canonical 数据。A/HK/US 都按相同主键和质量规则进入这里。
2. ingest_*：保存批次、源站、请求窗口、响应 hash、原始 payload 摘要和解析版本，用于审计、重放和定位源站变更。原始大 payload 可按保留策略放对象存储或压缩文件。
3. mirror_*：明确标为低延迟缓存/源站 fallback，不再作为隐式 canonical。每条数据带 source、fetched_at、as_of、stale_age、quality_status；API 返回 mirror 数据时必须带 stale/source 元数据。

建议新增或规范化以下运维实体：

| 实体 | 最小字段 | 用途 |
|---|---|---|
| ops_sync_runs | run_id、dataset、market、schedule、planned_window、status、started_at、finished_at、config_version | 一个调度运行的总状态 |
| ops_sync_steps | run_id、step、source、attempt、status、counts、latency、error_class | 每个源/批次的可重试单元 |
| ops_sync_watermarks | dataset、market、instrument、source、last_complete_date、last_attempt_at、cursor、version | 按标的/源持久化断点 |
| ops_sync_events | run_id、event_type、payload、created_at | retry、fallback、rate limit、schema change、DLQ 事件 |
| ops_source_health | source、endpoint、window、success_rate、p95_latency、last_http_status、circuit_state | 源站健康和 dashboard |
| ops_quality_results | run_id、dataset、market、check、scope、status、expected、actual、details | 统一质量结果 |
| ops_sync_dlq | run_id、dataset、key、error_class、payload_ref、next_retry_at | 永久失败或超过重试上限的记录 |

所有写入应携带 run_id 和 ingest_batch_id，这样同一条行情可以回答“来自哪个任务、哪个源、哪次重试、何时被接受”。

### 4.2 同步引擎分层

目标调用链固定为：

调度/依赖检查 → source adapter → 原始响应/批次登记 → normalize/validate → watermark → 幂等 sink → retry/DLQ → quality emitter

各层职责如下：

1. **调度层**：只生成 run，解析 timezone、交易日历、依赖、SLA、并发键和重试策略，不直接写业务表。
2. **source adapter 层**：每个源一个适配器，统一认证、Session、分页、请求 ID、响应指纹、字段版本、限速、错误分类和关闭生命周期。调用方不能直接 requests.get 或 pymysql.connect。
3. **标准化层**：统一 symbol/exchange、时区、日期、数值精度、复权字段、空值和 source precedence；校验 high >= max(open, close, low)、日期在交易日历中、symbol 在 universe 中。
4. **批次层**：先登记 planned window 和 source response hash，再解析。空响应必须有 EMPTY_VALID 或 EMPTY_UNEXPECTED，不能只返回空列表。
5. **幂等落库层**：业务主键明确，例如 instrument_id、trade_date、interval；使用显式 upsert/版本比较，不使用会删除再插入的 REPLACE；每个批次在可控事务内提交，失败回滚并保留 step 状态。
6. **失败处理层**：按 auth/permission、429、5xx、timeout、malformed、empty、calendar、DB deadlock、duplicate、business-invalid 分类；仅可重试类别进入指数退避和 DLQ，永久错误不得无限重试。
7. **质量层**：同步完成不等于质量通过。每个 run 必须同时发出 row counts、coverage、freshness、gaps、rejections、source health 和 parity 指标。

### 4.3 连接管理

建议在实施第一阶段统一数据库访问：

- 使用真正有边界的 SQLAlchemy QueuePool，或实现等价的 bounded pool：pool_size、max_overflow、pool_timeout、pool_pre_ping、pool_recycle 均配置化；不要用无限增长的 thread-local connection cache。
- 业务代码只依赖 DatabaseSession/UnitOfWork，每次 sink 事务使用 with 获取连接，提交/回滚后归还；close() 的语义必须是归还池而不是只 rollback。
- 网络请求与数据库事务严格分离：先抓取和标准化，关闭/归还 HTTP 资源，再短事务写入；禁止持有 DB 连接等待外部源。
- 所有 crawler、migration、backfill 都禁止直接 pymysql.connect；为历史脚本提供统一 runner，runner 注入 DB URL、prod gate、run_id 和 dry-run。
- DDL 迁移不再使用“warning 后继续”。schema 版本、唯一键、索引和列类型不满足时 fail-fast，任务不能继续写入。
- 连接指标至少包括 active/idle、wait time、创建/销毁数、超时数、rollback 数和每个 run 的 DB latency。

### 4.4 A/HK/US 增量和断点

#### 共同规则

- watermark key 至少为 dataset × market × instrument × source；批次完成后才推进 last_complete_date，不能在请求开始时推进。
- 使用交易所 calendar，且保存 calendar_version；calendar 不可用时任务状态为 BLOCKED_CALENDAR，不能静默使用自然工作日作为成功结果。
- 每次日常运行读取最近已完成日之后的缺口，并额外回看 T-3 或配置的修正窗口，覆盖迟到、复权因子和公司行动修订。
- 同时做边界缺口和中间缺口扫描：expected trade dates - actual keys 形成 repair queue；停牌、未上市和无成交要有明确的 not_applicable/zero_valid 语义。
- 批次提交后以唯一键和计数对账；重复执行必须 written=0/unchanged=N 或等价可解释结果，不能产生重复行。

#### A 股

- 以 canonical market_daily_kline/basic/adj_factor 为主，按交易日批量拉取，按 ts_code/instrument_id 分批写入。
- daily、daily_basic、adj_factor 使用相同的 trade_date batch，但各自拥有独立 watermark 和质量检查，避免某一接口失败推进全部数据。
- 失败或迟到的标的进入 per-instrument repair queue；全市场 job 不能因为全局 MAX 已前进而跳过它们。

#### 港股

- 用港交所/数据源明确的 HK calendar；不可将周末/自然工作日作为有效交易日证明。
- universe 以 core_instruments 的有效标的和数据源权限为准；按 symbol/date 记录水位。
- 如果 Tushare HK quota 只能约一小时一次，调度器应将任务设置为单并发、明确速率和 SLA，按批次持久化 checkpoint，而不是另起一个脚本无限 sleep。
- mirror 可作为短时缓存，但成功条件必须包含 source freshness 和 canonical sink 状态。

#### 美股

- symbol、交易所、时区按 instrument master 固化；支持 Eastern Time、夏令时和 NYSE/Nasdaq/ETF 日历。
- 首次回填使用显式 bounded window；之后请求 last_complete + 1 到 now，失败只重试缺口，不再每次下载一年。
- Yahoo v8 使用 period1/period2 或等价的明确窗口；禁止取固定 range=1mo 后再过滤旧日期。
- Google 只作为经过批准的 fallback，需记录解析器版本、页面 fingerprint 和 fallback 原因；主任务仍写 canonical，mirror 只保留缓存副本。
- US 源不可用时状态应为 SOURCE_DEGRADED/UNKNOWN，而不是把昨日 stale 数据报告成 PASS。

### 4.5 反爬、限速和降级

建立 source policy 配置，至少包含 source、host/endpoint、token、并发上限、每秒/每分钟预算、超时、最大重试、退避上限、Retry-After 行为、允许 fallback、熔断阈值和数据 freshness SLA。

- 限速必须跨进程共享。优先使用数据库 advisory lock/租约或 Redis token bucket；单进程变量只能作为本地保护，不能代表全局预算。
- hostile source 默认并发 1；不同 endpoint 可以独立预算，但同一 host 必须共享 host budget。
- 重试使用 full jitter，优先遵守 Retry-After；429、403、权限不足、空结构、字段变更不应全部按网络错误重试。
- 复用有明确关闭生命周期的 HTTP Session/AsyncClient；任务结束、event loop 变化、服务 shutdown 都要 close。
- UA、请求头、代理和 proxy rotation 只能使用批准的合规配置；不通过无限换 IP 绕过源站限制。
- 降级顺序由数据集配置决定，例如 Tushare → 已批准的 Yahoo → Google；每次 fallback 写 ops_sync_events，并把结果标为 source degraded。不能将多个 fallback 的 stale 结果无标签覆盖 canonical。
- 健康探测不应反复请求固定 AAPL 等样例制造额外流量；使用最近真实请求的 source health，或低频、单独预算的 probe。

### 4.6 调度、锁与依赖

将调度定义迁移到 sync_definitions 或版本化 YAML 加数据库运行态，字段包括：

dataset、market、cron、timezone、calendar、dependencies、max_duration、concurrency_key、max_instances、coalesce、retry_policy、freshness_sla、enabled、config_version。

目标上只保留一个同步调度/worker 服务（例如独立 fin-data-sync.service），API 只读任务状态和质量结果。推荐的业务顺序如下，具体时间按数据源 quota 再压测：

| 时间窗口 | 任务 | 依赖 |
|---|---|---|
| 交易日收盘后 | A daily、HK daily、US daily 各自按市场 calendar 运行 | instrument/calendar |
| 16:20 | HK instrument basic | calendar/source health |
| 16:35 | ETF daily | instrument/calendar |
| 17:25–17:45 | fina event、HSGT、block trade、rate | source policy |
| 18:30–20:00 | ASPD research/announcement/consensus/F10 | instrument universe |
| 21:00 | canonical reconciliation、镜像刷新 | 上游 daily 完成或明确 degraded |
| 22:10 | A final repair/correction window | 当日 daily run |
| 22:30/22:40 | A/HK kline stats | 对应 canonical freshness |
| 06:10 | US correction/fallback window | US calendar；由 durable retry queue 驱动 |

每个 concurrency_key=dataset:market:window 使用分布式租约；调度器设置 max_instances=1、coalesce 和明确 misfire 语义。每 30 分钟的 US retry cron 改为“有 pending retry 才消费”，没有任务时不发请求。

### 4.7 监控、预警和 dashboard 数据契约

每个 run/step 发出结构化 JSON，最小字段如下：

run_id、dataset、market、instrument_scope、source、endpoint、schedule、window_start、window_end、expected_rows、fetched_rows、written_rows、upserted_rows、unchanged_rows、rejected_rows、duplicate_rows、gap_count、min_date、max_date、latency_ms、attempts、http_status、rate_limited、fallback_used、stale_age_sec、db_retry_count、status、error_class、config_version。

质量检查至少包含：

- **覆盖率**：有效 universe × 交易日的 expected/actual；按 A/HK/US、按标的和按数据源展示。
- **新鲜度**：source latest、canonical latest、mirror latest、API latest 与 SLA 的差值。
- **完整性**：主键重复、内部日期缺口、OHLC 关系、负成交量、异常价格/涨跌幅、复权因子缺失。
- **一致性**：instrument master 与行情标的、canonical 与 mirror、daily/basic/adj 同日关系。
- **运行质量**：请求次数、429/403/5xx/timeout、重试次数、fallback 次数、空响应、解析拒绝、DB 锁等待。
- **依赖质量**：统计任务只有在上游 freshness 达标时才 PASS；否则为 BLOCKED 或 UNKNOWN。

状态只允许 PASS、WARN、FAIL、BLOCKED、UNKNOWN。UNKNOWN 不能被 dashboard 颜色映射成绿色。告警按“数据缺失、源站退化、任务失败、DB 资源、schema 变化”分组；邮件只是通知渠道，不能作为唯一状态存储。

### 4.8 命名规范和目录结构

统一使用“动作_域_实体[_市场][_来源]”，动作要表达副作用：

| 现名 | 新名/归属 | 说明 |
|---|---|---|
| backfill_daily_kline.py | maintenance/migrations/migrate_legacy_daily_kline.py | 旧表迁移，不再叫日常同步 |
| merge_daily_kline_to_market.py | maintenance/migrations/migrate_legacy_daily_kline_to_market.py | 一次性迁移，必须可恢复 |
| backfill_hk_daily.py | maintenance/backfills/backfill_market_daily_hk.py | 历史窗口回填；日常补缺由 engine 处理 |
| backfill_us_daily_google.py、retry_us_daily_yahoo.py | sync/sync_market_daily_us.py 加 source policy；必要时 maintenance/backfills/backfill_market_daily_us.py | 不再为每个 fallback 单独复制一个全量 cron |
| backfill_mirror.py | maintenance/backfills/backfill_cache_mirror.py | 明确只是缓存回填 |
| backfill_etf_only.py | maintenance/backfills/backfill_market_etf_daily.py | 明确实体和副作用 |
| apply_a_share_market.py | maintenance/migrations/migrate_a_share_market_schema.py 或 repair_a_share_market_snapshot.py | 按实际效果拆分 |
| apply_* | migrate_*、rebuild_*、seed_*、repair_* | 禁止无语义的 apply |
| fix_*/cleanup_* | repair_<domain>_<entity>[_<reason>] | 名称必须声明对象和风险 |
| query_* | tools/query/query_<domain>_<entity>.py | 只读；若有写入则不得使用 query 前缀 |

推荐目录：

sync/ 放同步引擎、source adapter、normalize、sink、checkpoint、retry、quality emitter；
config/sync/ 放数据源和调度 policy；
maintenance/migrations/ 放版本化 schema/数据迁移；
maintenance/backfills/ 放带窗口、dry-run、checkpoint 的历史回填；
maintenance/repairs/ 放需要显式确认的修复；
tools/query/ 放只读查询；
scripts/ 只保留很薄的兼容 wrapper，打印弃用提示并转发到新 CLI；
docs/ 放数据契约、调度矩阵和迁移记录。

兼容 wrapper 至少保留一个发布周期，并在 sync_entrypoints.yaml 记录旧名、新名、是否写库、所需权限、替代命令和计划删除版本。

### 4.9 具体落地拓扑

建议的包结构：

sync/orchestrator.py：创建 run、解析依赖、分派 step；
sync/sources/base.py：统一 adapter 协议；
sync/sources/tushare.py、yahoo.py、google.py、eastmoney.py、akshare.py 等：源站实现；
sync/transforms/market.py、instrument.py、text.py：标准化；
sync/sinks/market_daily.py、mirror.py、flow.py 等：幂等写入；
sync/checkpoint.py：watermark、cursor、lease；
sync/retry.py：错误分类、退避、DLQ；
sync/quality/emitter.py 和 sync/quality/checks.py：指标和检查；
ops/：dashboard API、run store、source health；
maintenance/：迁移和人工运维动作。

应用内 API 的 GET 必须纯读；缓存刷新改成异步 POST 创建 run，返回 run_id，由 worker 执行。实时请求若允许 stale fallback，只能读缓存，不得在请求线程内直接抓取和写库。

## 5. 分阶段实施步骤

| 阶段 | 目标与工作项 | 退出条件 |
|---|---|---|
| Phase 0：冻结与基线 | 固化 live crontab、systemd、应用内任务和数据表映射；定义唯一生产 env 注入方式；记录每个数据集的 owner、SLA、source precedence；暂停新增旧脚本和重复 cron | 有版本化 inventory、调度矩阵、数据字典和环境检查；未改动用户已有 data/redk_push_state.json |
| Phase 1：基础设施 | 建立 bounded DB pool、HTTP session factory、全局 source limiter、错误分类、run/step/watermark/quality schema；统一 runner；所有命令支持 --dry-run 和离线 fixture | 连接/HTTP 生命周期测试通过；错误不会被无条件转为 0；schema 不完整时 fail-fast |
| Phase 2：A 股 pilot | 将 A daily/basic/adj 接入新 engine；按 trade date 和 instrument 建水位；实现 T-3 correction、gap repair、canonical-only 写入；旧表只读兼容 | 连续 2–4 周 shadow diff；新旧行数、主键、数值和延迟达到约定阈值；重复运行无新增重复 |
| Phase 3：HK/US | 接入交易所 calendar、HK quota policy、US Eastern/DST、Yahoo 明确窗口和批准的 Google fallback；把 mirror 降为缓存；停止两个全量 US cron，改消费 retry queue | A/HK/US 各自达到 freshness/coverage SLO；源站降级可见；未产生越权请求或未关闭 session |
| Phase 4：辅助数据域 | 迁移 flow/text、ASPD、ETF、fina/HSGT/rate、bond/gold/macro；XTick 已退役，不进入迁移计划；权限失败、空响应和字段变更都有明确状态 | 每个仍在用的数据集有 source adapter、watermark、质量检查和 dashboard 指标；不再有直接 requests/PyMySQL 入口 |
| Phase 5：调度切换 | 启用独立 sync worker；移除应用内重复注册和 root 同步 cron；保留只读 health/状态查询；统一锁、coalesce、misfire 和依赖 | 观察窗口内无重复 run、无孤儿进程；root crontab 与 repo 配置一致且只保留必要运维任务 |
| Phase 6：清理与收口 | 旧表停止写入；dual write 改 canonical + 兼容 view/outbox；清理旧脚本、旧状态文件和模糊命名；补齐操作手册 | parity 检查通过；旧入口仅 wrapper 或已删除；恢复演练和审计记录完成 |

迁移期间不建议直接删除旧表或旧脚本。先停止旧写入、保留只读兼容和可重放批次，确认新链路覆盖后再删除；任何需要重跑的 backfill 都必须指定明确日期范围、标的范围和 run_id。

## 6. 测试与验收计划

### 6.1 单元与契约测试

- calendar：A/HK/US 假期、半日市、周末、时区和 DST；calendar 不可用必须 BLOCKED_CALENDAR。
- symbol/normalize：交易所映射、ETF、ADR、停牌、退市、重复字段、数值精度和时区。
- source adapter：fixture 覆盖 200、空响应、429、403、5xx、timeout、错误 JSON、字段新增/缺失、分页和 Retry-After。
- retry policy：可重试/不可重试分类、full jitter、最大尝试次数、熔断和 fallback 事件。
- sink：相同批次重复执行、乱序执行、部分批次失败、唯一键冲突、事务回滚和版本覆盖规则。

### 6.2 集成与故障注入

- 用 SQLite fixture 验证 watermark、gap repair、幂等 upsert、批次重放和质量结果；测试禁止读取生产 env。
- 用隔离 MySQL 测试库验证连接池上限、连接回收、死锁重试、事务 rollback、索引/唯一键和 DDL fail-fast。
- scheduler 测试 misfire、coalesce、max_instances=1、分布式 lease、服务重启恢复、孤儿 RUNNING reaper 和依赖阻塞。
- 注入网络超时并确认不会遗留 daemon 请求、HTTP session、子进程或子进程组；cron timeout 必须终止整个 process group。
- 注入数据库中断、半批提交、进程 kill、机器重启，验证批次只推进到最后一个完整 commit，重启可以从 checkpoint 继续。
- 重复提交同一数据集/窗口，验证 canonical 行数、唯一键和数值不发生非预期变化。

### 6.3 shadow、压测与发布验收

- A/HK/US 各保留 2–4 周 shadow：旧链路只读采样，新链路写隔离表；对比 key coverage、OHLC、volume、adj、latest date、fallback 和延迟。
- 对 hostile source 做低配压测，验证全局 host/token budget 在多 worker、多进程下仍不超额；观察 429、403 和熔断恢复。
- dashboard contract test：每个 run 必有 run_id、status、counts、latency、source 和 error_class；UNKNOWN/BLOCKED 不得渲染为 PASS。
- 发布前做一次从空 watermark 开始的受控 backfill、一次中断恢复、一次源站降级和一次回滚演练。
- 验收指标建议按市场配置，而非写死一个阈值：订阅 universe 覆盖率、最新交易日延迟、内部缺口数、重复主键数、无效 OHLC 数、source 429/5xx 率、canonical/mirror parity、连接池耗尽次数和孤儿进程数。

## 7. 本次审查交付与后续注意事项

本文件是方案交付，不包含代码实现。后续实施首先应把 live 调度、生产 env 注入和数据主表归属冻结下来，再从 A 股 daily pilot 开始。任何新增数据源都必须先补 source policy、错误分类、watermark、sink 主键和质量契约，不能再通过新增一个独立 backfill_*/retry_* 脚本解决日常同步问题。
