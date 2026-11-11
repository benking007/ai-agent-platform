# 开盘啦匿名只读接入与监控

提供标签配置、板块最正宗排序、机构增仓排序、个股竞价过程、龙虎榜，
特色标签股票池与按响应表头对齐的扩展指标。默认采集入口已改为按股票主档的沪深京全名单逐股分批续跑，
先采盘口、相关概念观察与竞价；这些基础项完成仍不能代替全部特色维度验收。
数据入口与监控入口都由 fin-data 原有鉴权保护。对开盘啦的请求不登录，
不发送 Token、UserID、DeviceID、Cookie 或 fin-data 的内部访问令牌。

## 查询 API

所有路径前缀为 `/api/v1/kaipanla`。GET 只读本地采集快照，不触发上游请求。

| 路径 | 必填参数 | 返回内容 |
| --- | --- | --- |
| `/monitor` | 无 | 配置范围内的采集健康状态、异常与状态标识 |
| `/stock-deep-analysis` | `symbol` | 个股深度分析：按研究维度组织的结构化证据、缺失状态与口径限制 |
| `/capabilities` | 无 | 已实现与缺少有效样本的能力 |
| `/coverage` | 无，建议 `date` | 全 A 股分母、逐股观察维度/未知缺项、采集队列与三市覆盖 |
| `/stock-profile` | `symbol,date` | 经股票代码/日期核验的个股盘口与原命名估值字段 |
| `/stock-plates` | `symbol` | 相关概念的独立观察；响应无日期与全量标记，不冒充历史全集 |
| `/tags` | `plate_id` | 标签、开放标记、排序字段及原始配置 |
| `/sector-members` | `plate_id,date` | 最正宗排序范围，非板块成分全集 |
| `/institution-ranking` | `plate_id,date` | 机构增仓排序范围，非全部条目都在增仓 |
| `/tag-stocks` | `plate_id,tag_id,date` | 标签股票池、对齐指标、字段含义与核验状态；基础排序 |
| `/auction` | `symbol,date` | 保留原始顺序和重复分钟标签的竞价记录 |
| `/dragon-tiger` | `date` | 响应日期已核验的龙虎榜列表 |

日期为 `YYYY-MM-DD`，股票为六位代码，板块为 `8` 开头六位代码；
板块编号只在 kaipanla 命名空间解释，不映射成申万行业或可交易证券。
无快照返回 `available=false,status=not_collected`，不会伪造空市场数据。

业务快照包含 `data_date`、`requested_date`、`fetched_at`、`stale`、
`last_attempt_status`、`last_error_code` 与 `evidence_ids`。
`is_complete` 仅表示成员排序接口已收齐该次查询的 `Count`；
`universe_complete=null`，不据此宣称覆盖全市场或完整板块关系。

机构排序和标签股票池的扩展值由响应自己的 `TSZBTitle` 与 `TSZBlist` 逐行逐列对齐，
`field_mapping=header_aligned_extensions`。不认识的基础数组列继续保存在 `raw_row`，
扩展原值保存在 `raw_tag_row`，不猜含义。缺值是 `null`，原始 0 不补成缺值或反向补零。
竞价接口没有公开的历史日期参数，响应 `day` 与目标日期不符时记失败，禁止改写日期。

## 特色标签查询与字段契约（第二期）

```http
GET /api/v1/kaipanla/tag-stocks?plate_id=801159&tag_id=8&date=2026-11-02
GET /api/v1/kaipanla/tag-stocks?plate_id=801159&tag_id=20&date=2026-11-02
GET /api/v1/kaipanla/tag-stocks?plate_id=801159&tag_id=20&date=2026-11-02&symbol=601138
```

标签 ID 白名单来自实际配置：3 最正宗、7 低 PE、8 高股息、9 出海、13 三季报增长、
16 百日新高、17 人气激增、19 破净相关、20 机构增仓、21 研发费用、66 外资持股、69 机构预测。
9/17 在样本板块配置中未开放，不声明已采集成功；其他板块也必须逐项检查 `IsOpen`。
`/capabilities` 的 `anonymous_sample_verified` 只表示曾有真实样本，不能代替指定范围的数据可用性。

`TSZB` 是选择标签池的参数；不能把 `TSZB_Type` 全部直接塞进普通排序参数 `Type`。
`Filed_Type=2` 的高股息等标签这样做会返回 `errcode=0,Count=0,list=[]`。
统一查询采用公开请求中已有的 `Type=6,Order=1,TSZB_Type=0,IsZZ=0`，
`TSZB` 取所选标签编号。十个已开放标签均已匿名验证。
返回 `query_mode=tag_pool_base_order` 和实际 `ordering`，不宣称已按股息率等标签指标排序，
不宣称这是自定义阈值筛选或完整板块成分表。
`institution-ranking` 保留原先的 `Type=29` 排序范围，补充 `TSZB=20` 的扩展列；
与 `tag-stocks&tag_id=20` 的查询范围独立，不拼接两者的 Count 或分页。

| 标签视角 | `metrics` 中的主要键 |
| --- | --- |
| 低 PE | `pe_static,pe_dynamic,pe_ttm`（基础数组已核验列，单位倍） |
| 高股息 | `dividend_yield` |
| 百日新高 | `new_high_date,days_since_new_high,gain_since_new_high` |
| 破净相关 | `pb`（单位倍；不能自动当作正净资产低估筛选结果） |
| 机构增仓 | `increase_ratio,total_holding,float_share_ratio` |
| 外资持股 | `foreign_holding_shares,foreign_holding_ratio` |
| 机构预测 | `forecast_profit_yoy,recent_two_quarters_profit_growth` |
| 研发费用 | `rd_expense,rd_revenue_ratio,semiannual_rd_expense` 等 |
| 三季报增长 | `ytd_net_profit,ytd_net_profit_yoy,ytd_revenue,quarter_net_profit,disclosure_status` 等 |

`field_schema` 提供键、原始表头、列位置、单位核验状态、值类型和响应中明示的报告期。
有“万/亿”后缀时只还原明确的数值倍率，不据此猜币种；例如 `0.59亿` 数值还原为 59000000，
其 `unit` 仍可能是 null。比例字段在缺少明确单位证据时也保留 `unit=null`，不自行除以 100。
API 同时返回 `semantic_status` 和 `semantic_warnings`，机器人必须结合它们解释数值。

机构样本中，扩展表头写“第二季度机构增仓”，基础 `ZB` 却写“第三季度机构增仓”。
因此 `institution_context.period_status=conflicting_labels`，`report_period` 和 `increase_amount` 为 null，
`can_compare_across_periods=false`。不使用基础数组第 42 位冒充季度增仓金额；
“机构总持仓”的单位尚待核验，不能擅自当成元或股。
报告年份仅从明确写出的年份提取；“今年/明年/后年”和“第二季度”不能靠查询日期补年份。
机构增仓也不能解释为盘中主力资金流入或龙虎榜机构净买入。

2026-11-03 匿名采集 801159、数据日 2026-11-02 的分页验收：低 PE 161 条、高股息 84 条、
三季报增长 487 条、百日新高 17 条、破净相关 213 条、研发费用 923 条、外资持股 129 条、机构预测 387 条。
机构排序接口为 1310 条；同日标签视角的机构池首个样本 Count 为 1309，两者不会混合。
这些条数是该次查询的记录数，不是全市场覆盖承诺。

`tag-stocks` 和 `institution-ranking` 支持 `limit`（默认 50、最大 100）、`offset`、
`symbol`（当前池内过滤）及 `include_raw`（默认 false）。`row_count/is_complete` 描述完整采集快照，
`total_matches/returned_count/next_offset` 描述过滤和分页，不把本页条数当成采集完整度。
myfund 的 `fin_data_query` 对这些端点使用独立摘要，始终保留字段警示和报告期冲突，
在原有输出预算内返回合法 JSON，并给出准确的 `next_offset`，避免通用字符串截断丢失关键限制。
摘要可能少于 API 的默认 50 行，继续读取时应使用工具实际返回的 `next_offset`。

## 个股深度分析 API

```http
GET /api/v1/kaipanla/stock-deep-analysis?symbol=601138&date=2026-11-02
GET /api/v1/kaipanla/stock-deep-analysis?symbol=601138&date=2026-11-02&section=institution
```

统一名称为“个股深度分析 API”。首版覆盖已接入的 A 股特色数据，
以股票代码为入口，返回十个研究维度，供 Bot 按角色约定与研究框架组织报告：

| `section` | 研究维度 |
| --- | --- |
| `valuation` | 估值特征：低 PE、破净相关 |
| `growth` | 业绩与成长：三季报增长、机构预测 |
| `income` | 股息特征 |
| `institution` | 机构持仓 |
| `foreign_holding` | 外资持股 |
| `innovation` | 研发投入 |
| `momentum` | 价格强弱 |
| `themes` | 题材观察 |
| `dragon_tiger` | 龙虎榜观察 |
| `auction` | 竞价观察 |

参数：`symbol` 必填六位代码；`date` 选填，省略时按已核验交易日历和 16:00 日切取应到日期，
日历缺失返回 503 并要求显式指定日期。`plate_id` 可缩小板块标签范围；`section` 可指定一个维度；
`limit` 默认 10（最多 10），`offset` 按维度分页。摘要工具会按预算进一步缩短页面，继续读取时用工具实际的 `next_offset`。

API 读取配置范围内的排序/标签快照、龙虎榜及该股直接竞价快照，不请求上游，不触发采集或生成大模型报告。
每条证据保留独立的日期、范围、字段说明、核验状态和证据 ID，不合并有冲突的数值或季度口径。
竞价仅返回原始记录数、标签范围和实际报价区间，不把重复分钟标签解释成分钟 K 线。

维度状态：`observed` 表示存在该股的证据；`not_observed_in_checked_scopes` 仅说明在已核验完整的指定查询范围内未观察到；
未采集、分页不完整或范围未配置时为 `unknown`，不能解释为“该股票没有这个特征”。
顶层 `available/ready` 只有在全部十个必需维度及子项的范围、同日数据、分页、字段口径、证据和股票身份全部核验通过后才为 true。
配置中的少量板块、收齐单池 Count 或命中一条竞价，都不能通过完整性验收。
`section/plate_id` 只筛选展示，不能缩减就绪条件。缺项返回 `status=not_ready`、
`reason_code=analysis_coverage_incomplete` 和 `completeness.missing_reasons`。
`has_evidence` 独立表示有诊断样本；它不代表可用于完整分析。只有被核验的完整范围才允许解释未命中，
未命中池的单位或季度警示留在该池的覆盖诊断中，不冒充该股票的事实。

查询成功仍返回 HTTP 200 的业务状态对象，不能以 HTTP 成功代替 `ready=true`；日历或存储故障另返回 503。
机器人摘要在未就绪时只返回完整性缺项，不展示样本指标供拼接报告。
当前匿名采集器不产生经过核验的 `universe_complete=true`，因此当前数据不通过完整个股分析验收。
完整性阻碍和后续接入依据见 [COMPLETENESS.md](COMPLETENESS.md)。

## 采集与配置

默认工作日北京时间 **16:00–23:54，每 6 分钟**运行 `kaipanla_daily`，按沪深京全股票主表冻结目标名单，
分批续跑同一交易日的任务。无明确 `--dataset` 或 `--scoped` 时不再采少量样本板块。
每批最多 100 股、默认 300 次请求；达到预算保留断点，已成功任务不重复采集。
首次登记启用；运维随后修改的开关与 cron 表达式在初始化时保留。
APScheduler 的 0–4 表示周一至周五；法定休市按 `core_trade_calendar` 解析。
交易日历缺失时返回 `calendar_unavailable`，不猜交易日。

```sh
python crawl/crawl_kaipanla.py --date 2026-11-03 --max-stocks 100 --max-requests 300
python crawl/crawl_kaipanla.py --dataset stock_profile --symbol 600570 --date 2026-11-03
python crawl/crawl_kaipanla.py --dataset tags
python crawl/crawl_kaipanla.py --date 2026-11-02 --dataset members
python crawl/crawl_kaipanla.py --scoped --max-pages 50
python crawl/crawl_kaipanla.py --dataset tag_stocks --date 2026-11-02
python crawl/crawl_kaipanla.py --plate-id 801159 --tag-id 8 --date 2026-11-02
python crawl/crawl_kaipanla.py --monitor
```

环境变量：

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `KAIPANLA_ENABLED` | `1` | `0` 停采，监控显示 disabled |
| `KAIPANLA_PLATES` | `801159` | 仅手动配置池验证用，最多 10 个，不作全 A 股分母 |
| `KAIPANLA_AUCTION_SYMBOLS` | `000785` | 仅手动配置池验证用，最多 30 个；默认全 A 股队列不受此范围限制 |
| `KAIPANLA_TAG_IDS` | `7,8,13,16,19,21,66,69` | 配置范围内采集并监控的特色标签；空串关闭新增标签采集 |

以上 `KAIPANLA_PLATES/TAG_IDS/AUCTION_SYMBOLS` 只控制显式手动范围。
默认全 A 股队列读取 `a_stock_basic` 的 SH/SZ/BJ、L/P 身份，校验名称、类型边界、时效和三市数量合理性；
缺主档、主档陈旧、少于既有 4000 条合理性门槛等均不启动，不回退到机器人板块。
该数量门槛只是拒绝明显残缺名单，不是全市场认证。
深圳股票身份保护包含 `302xxx.SZ`；它仍须来自 `a_stock_basic`、有合法名称/后缀及 L/P 状态。
`302` 属于深交所[证券代码区间表](https://www.szse.cn/marketServices/technicalservice/doc/P020240510623040090566.pdf)的创业板股票范围，不能因旧白名单只含 300/301 而阻塞整批采集。
若门禁是 `stock_master_stale`，应通过 `crawl/crawl_a_stock_basic.py --refresh-statuses` 真实刷新 L/D/P，再检查门禁；
日更 cron 已使用该模式，缺席的 core-only 不会被降级。仅补号段不会刷新旧记录，禁止直接刷 `cached_at` 伪装新观测。
七天新鲜度、目标日/未来时间及三市门槛保持生效。具体主档刷新验收见[主数据 runbook](../docs/runbooks/a-share-product-master.md)。
主档指纹变化时，采集丢掉当日冻结名单并按当前主档重新开始，不把旧成功算进新名单；这次更换本身不是 cron 失败，退出码只看新批次的真实错误。只读监控在更换前仍返回 `scope_changed`。冻结的 `stock_count` 若不是名单长度（例如写成了时间戳），指纹未变时改正计数后续跑。
网络/限流/明确 5xx 可重试；身份要求、占位行、参数/结构错误不自动反复请求，
按日数据集断路器保留诊断，不登录或注入凭据。
初期为日终采集，不能把它作为盘中实时竞价监控；盘中高频采集另行配置。
单进程请求间隔至少一秒；HTTP 有超时、4MiB 响应上限和分页预算。
手动样本配置的 1 个板块仍形成 13 个补充监控范围（原 5 项 + 8 个标签），
其计数与默认全 A 股队列计数分开显示。标签缓存按板块、标签、日期独立保存。
采集器使用数据库租约阻止重叠运行，每个范围开始前续租，续租失败立即停止。
CLI 默认 `--max-requests=300`（含失败尝试），每项最多 50 页；超出预算保留快照并记录异常。
网络失败、429、5xx 最多请求两次，
登录墙、占位行和字段错误不重试。失败保留最后有效快照，下一日终任务再尝试。
不使用其他来源伪装补齐开盘啦数据。

`members` 和 `institution_ranking` 的排序参数从该板块实际标签配置读取，
分别采用 TSZB=3 和 TSZB=20；IsOpen=0、标签缺失或无合法排序字段时停止该项。

## 机器人监控契约

建议每五分钟用现有 `fin_data_query` 查询 `/api/v1/kaipanla/monitor`。
接口已登记进 myfund 的查询目录，可用“开盘啦 数据接入 健康监控”检索。
`market_coverage` 给出完整当前 A 股名单的分母、观察数/缺失数和市场计数；
`full_market_collection` 给出冻结名单的任务完成、失败、剩余数。
逐股缺项通过 `/coverage?date=...&limit=50&offset=...` 分页查看；港股/美股单独标为未核验。
`ready` 表示完整个股分析契约已就绪；API 的 `collection_ready` 表示全 A 股基础任务已采完，
`health.scoped_collection` 保留显式配置特色池的采集状态，`counts_scope` 明示这些计数的范围。
采集健康、字段核验与业务完整性必须分开检查，不代表 98 个外部登记数据集已接入。
监控 API 也支持 `limit/offset`；汇总、覆盖范围与 `state_token` 始终基于全部配置，
`datasets` 与范围告警为当前页，全局分析覆盖告警在每一页保留。机器人须按 `next_offset` 读完所有页，不能把当前页当成全部范围。

| 字段 | 解释 |
| --- | --- |
| `status` | 汇总 healthy / partial / failed / disabled |
| `datasets[].status` | healthy / partial / stale / restricted / failed / not_checked / disabled |
| `datasets[].reason_code` | 稳定的机器可读原因 |
| `last_attempt_at,last_success_at` | 北京时间 ISO 时间 |
| `consecutive_failures,attempts,successes` | 当前范围及目标日期的采集计数 |
| `row_count,upstream_total,is_complete` | 实际行数与排序查询覆盖 |
| `semantic_status,semantic_warnings` | 字段核验情况，独立于采集成功；采全不代表单位/报告期均已明确 |
| `health.collection,collection_ready` | 全 A 股基础采集；status_scope=full_a_share_collection。配置池状态在 scoped_collection |
| `health.semantics` | 单位、报告期等字段契约核验状态 |
| `health.analysis,ready` | 完整分析可用程度：ready / not_ready；缺项列在 completeness |
| `latency_ms` | 上游请求耗时累计，不含限速等待 |
| `last_good_data_date,last_good_row_count` | 最新尝试失败时仍保留的有效数据 |
| `alerts[].incident_key` | 同类异常的稳定标识 |
| `state_token` | 仅状态或原因变化时改变，轮询时间变化不会改变 |
| `coverage` | 配置池范围、完整范围核验数、缺失维度；只有真实完整凭证可改变 full_market |
| `unavailable_capabilities` | 暂缺验证的尾盘抢筹、龙虎榜预测等，独立列示 |

默认全 A 股队列、覆盖查询及个股分析在 16:00 切到当日已开市交易日；此前取最近完结交易日。
旧配置特色池仍保留 19:00 更新容忍窗口，应到日期单独放在 scoped_expected_data_date。
周末与节假日不按自然日机械报过期。缺日历会使 `ready=false`。
监控 GET 不会触发采集或修复；修改任务仍需现有 cron 管理权限。
字段口径问题也生成 `semantic_contract_incomplete` 警示事件，使用稳定的 `incident_key`，
建议动作是核验字段契约。采集全部健康时仍可能是 `health.analysis.status=not_ready`；
此时不得把诊断样本作为完整个股分析，也不得跨单位或冲突报告期比较。
缺少全量覆盖另生成 `analysis_coverage_incomplete` 告警；缩减配置或分页不会隐藏该告警。
最近采集失败时继续显示最后有效快照的语义警示，并标注 `semantic_basis=last_good_snapshot`。

机器人跟踪规则：持久保存上次 `state_token` 和各 `incident_key`；
状态变化、恢复或异常持续超过约定时长时通知；重复的相同状态保持安静。
不要把 HTTP 200 当作健康；必须检查 `ready`、各项状态和覆盖范围。

## 存储与证据

使用 `core.db_connection` 的 MySQL/SQLite 适配层，原始快照和证据四张独立表：
`kaipanla_snapshots`、`kaipanla_ingestion`、`kaipanla_evidence`、`kaipanla_collection_lease`。
全 A 股队列另有 `kaipanla_full_market_runs/tasks/circuits` 三张表，持久化冻结名单、逐股任务和日级断路器；
`queue_status` 只读，GET 不建队列。主档读取不修改 `a_stock_basic/core_instruments`。
分页数据按快照保存，未验证的排序子集不写入正式全量成分关系表。
证据保存请求参数、HTTP 状态、耗时、原始响应实体的 Base64 和 SHA-256。
该 SHA-256 对应 HTTP 解压后的实体字节，不是 TLS/HTTP 线上压缩报文字节。

### 七天存储窗口与空间回收

本批数据采用 **7 天采集存储窗口**。清理窗口依据本地采集、写入或更新的时间，
不是行情所属日期，也不是七个交易日；仅删除存储时间严格小于 `cutoff_at` 的到期记录，
恰好处于七天边界的记录保留。快照的 24 小时 TTL 只表示读取时 `stale`，不会自动删除落库数据。
清理限定在开盘啦采集命名空间，不删除 `a_stock_basic`、`core_instruments` 或其他来源的数据。

`kaipanla_cleanup` 首次登记默认启用，每天北京时间 **03:20** 执行；
保留运维随后修改的开关和执行时间。每次默认最多 200 批、每批 500 行；
超过七天的记录列入每日清理，不会在满七天的瞬间删除。达到预算的积压记录由后续任务继续处理，
`has_more=true` 表示仍需续清，不能视为全部清理完成。

原始响应证据也在七天窗口内清理，不永久保留。仍被保留快照、近期失败记录或未到期队列任务引用的证据
临时保护，解除引用后再清理，避免留下断引用；引用结构异常时停止证据删除并报告错误。

```sh
# 默认仅预览，使用当前 DB_TYPE 等数据库配置，不请求任何上游
python scripts/cleanup_kaipanla.py
# 实际执行七天窗口清理；调整单次批数不会改变保留窗口
python scripts/cleanup_kaipanla.py --apply --batch-size 500 --max-batches 200
```

输出包含 `cutoff_at`、逐表 `eligible_rows/deleted_rows`、总删除行数、`has_more` 和 `space`。
部分预算未完成属于正常断点；删除、引用核验等实际错误会以非零退出码交给 cron 记录。
删除后的空闲页通常先供数据库内部复用，不保证文件或磁盘占用立即缩小；
核心空间维护仅在周日且碎片比例达到阈值时尝试回收空间；即使当天没有新删除，
周日也会检查已有开盘啦表的历史碎片并重试维护。SQLite 使用 `VACUUM` 重建整个共享数据库，
并非只压缩开盘啦表。MySQL 仅对已核验属于实际同库的白名单表执行 `OPTIMIZE`，
使用独立 600 秒超时连接；维护成功不等于操作系统文件已经缩小，执行与验证情况以 `space` 返回为准。

`tests/fixtures/kaipanla/manifest.json` 保存 2026-11-03 匿名实测的请求、时间与哈希；
JSON fixture 保留原字节，测试逐一验 hash。仅单测分页合成样本会显式标记。

```sh
DB_TYPE=sqlite DB_SQLITE_PATH=/tmp/kaipanla-tests.sqlite \
  FIN_DATA_TOKEN_FILE=/tmp/kaipanla-tests-token \
  python -m pytest tests/test_kaipanla.py tests/test_kaipanla_tags.py tests/test_kaipanla_analysis.py -q
```

本期未改动产品前台，不展示数据供应商名称；接口与后台保留来源追溯。

个股分析还会从该股相关概念的本地观察中发现候选缓存池，再核验实际请求日与股票代码。
这不会将当前相关概念冒充历史概念全集，scope_discovery.certified 始终明确该观察不构成全量凭证。
