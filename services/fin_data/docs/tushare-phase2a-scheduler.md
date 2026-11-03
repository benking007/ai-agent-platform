# Tushare 本地化 Phase 2a：调度收敛基建

> ⚠️ 时效性说明（2026-09-30）
> 本文保留历史决策与规划原文；旧限频、US 日线只能逐证券及据此估算的调用量、耗时不再作为当前同步依据，其他历史内容不变。
> `hk_daily` 以 0.3s 间隔连续调用 6 次全部成功，旧“1 次/分钟～1 次/小时硬限频”假设不成立；按 `trade_date` 一次拉当天全市场，正常每日 cron 无该限频瓶颈。（2026-09-30 实测更新）
> `us_daily` 单页 8,000 行且支持 `offset`；实测 `2026-09-28` 数据 3 页拉全 17,913 只、约 4.5s。同步口径为按日分页 `per_trade_date_paged`，旧“最多 6,000 行、不能覆盖完整 universe、必须逐证券／per_symbol_full_universe”结论错误；一个交易日可需多次分页请求。（2026-09-30 实测更新）
> 本轮确认的 `jobs/rate_limit.py` 配置口径为 `us_daily` 60/min、1.2s，`hk_daily` 1/min、3600s；这是本地节流配置，不是上游硬限频，正常每日同步无实际约束。本文不据此推断历史回补的吞吐上限，亦不将日线实测外推至复权因子等接口。

状态日期：2026-09-03。Phase 2a 采用现有 `cron.scheduler` 的单一
APScheduler 和 `jobs.job_worker`，不引入第二个 scheduler 服务。

## 1. 现状到目标映射

| dataset / 市场 | 当前触发 | 目标定义 / 窗口 | 数据源接口 | 当前写入 | 当前 watermark / run | Phase 2a 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| A 日线 + daily_basic + adj_factor | 内存 `data_mirror` 工作日 21:00；另有 ops incremental 15:10/16:40/22:10 | `a_eod_bundle@1`，21:05；三个 dataset 组件定义共享 `tushare:A:eod` | `daily` / `daily_basic` / `adj_factor` | 21:00 mirror-first 后经 canonical sink 双写；ops incremental 直接写 canonical。未映射不再整日作废，但缺口还在时任务失败、不推进 ALL 水位。`a_eod_bundle` 适配器仍是 mirror-first，当前未启用 | mirror cron 无 run/watermark；ops 有 `ops_jobs`/cursor | 生产当前行 `active + enabled=0`，cron `5 21 * * 0-4`（2026-10-01 19:35 Asia/Shanghai）。同日约 19:24 曾短暂 `enabled=1`（行 updated 2026-09-03），随后运维关掉。空库 seed 仍是 `registered + enabled=0`。见 [ADR 0006](./adr/0006-a-share-daily-dual-write.md)。22:10 conditional repair 定义本轮未改口径 |
| HK 日线 | 21:00 mirror cron，与 A 混跑 | `hk_daily@1`，21:25 | `hk_daily` | `mirror_hk_daily` + canonical sink 到 `market_daily_kline` | 无持久化 run；无该入口的统一 watermark | registered，disabled；HK calendar 缺失时 gate=SKIP，不能 PASS |
| fund NAV / CN fund | 查询/refresh 路径，未进入 21:00 cron | `fund_nav@1`，21:35 | `fund_nav` | `mirror_fund_nav` | 无统一 run/watermark | blocked：生产缺 `fund_nav_daily` canonical |
| SW 行业日线 | 21:00 mirror cron 中运行 | `sw_sector@1`，21:45 | `sw_daily` | 仅 `mirror_sw_sector_daily` | 无持久化 run/watermark | blocked：SW instrument/canonical sink 未接通 |
| US 日线 | 可恢复 backfill / 单标的 fallback；旧 21:00 明确排除 | `us_daily@2`，次日 10:00（周二至周六）。2026-10-05 从 06:10 后移：该时刻连续三个交易日 `upstream_empty`。空响应延迟重试，不推进水位 | `us_daily` + 已批准 fallback | `mirror_us_daily` + `market_daily_kline` | backfill 已有 instrument/source watermark 和 ops run | 仓库 cron 已是 `0 10 * * 1-5`。seed 不改 `enabled` / `activation_state` |
| 财务三表 +指标 | cron_tasks 17:20；可恢复 `tushare_financial` backfill | `financial@1`，17:20 | income / balancesheet / cashflow / fina_indicator | mirror 与 canonical 现有语义保持 | backfill 有分片/watermark/ops run；17:20 crawl 无统一 run；且 `SOURCE_COMMANDS` 当前缺入口 | blocked，保留旧任务，不激活新定义 |
| HK basic | `cron_tasks` 每日 16:20 | `event_hk_basic@1`，16:20 | `hk_basic` | `hk_basic` | `cron_logs`，无统一 watermark | registered，disabled；实跑后以 fetched>0 + completion probe 才推进 |
| A 股 stock_basic | `cron_tasks` 工作日 16:10（BUILTIN enabled=1，`--refresh-statuses`，不带 `--backfill`） | `event_a_stock_basic@1`，16:10 | `stock_basic` | `a_stock_basic` 真实刷新 L/D/P，回写 `core_instruments` 返回行，不降级缺席 core-only | `cron_logs` | 内置任务开启；Phase2a 定义 registered，disabled，避免双跑 |
| ETF basic/daily | `cron_tasks` 工作日 16:35 | `event_etf@1`，16:35 | etf_basic / fund_daily | `etf_basic` / `etf_daily`；身份 upsert 进 `core_instruments`，不降级缺席行 | `cron_logs`，无统一 watermark | 内置任务维持原开关；Phase2a 定义 registered，disabled |
| 财务事件 | `cron_tasks` 工作日 17:25 | `event_fina@1`，17:25 | dividend / repurchase / share_float | 三张 `fina_*` 旧表 | `cron_logs`，按表 MAX 日期，无统一 watermark | registered，disabled |
| HSGT | `cron_tasks` 工作日 17:30 | `event_hsgt@1`，17:30 | ggt_daily / ggt_top10 | `flow_hsgt_flow` | `cron_logs`，无统一 watermark | registered，disabled |
| 大宗交易 | `cron_tasks` 工作日 17:40 | `event_block_trade@1`，17:40 | block_trade | `flow_block_trade` | `cron_logs`，无统一 watermark | registered，disabled |
| 利率 | `cron_tasks` 工作日 17:45 | `event_rate@1`，17:45 | shibor / LPR / AkShare 国债曲线 | `rate_shibor` / `rate_lpr` / `rate_yc` | `cron_logs`，无统一 watermark | registered，disabled |
| conditional repair | quality runner 23:30 可能只创建一条 backfill；22:10 仍是 A 全拉 | `conditional_repair@1`，22:10 | 本地逐日键集 + Tushare repair | 复用现有幂等 backfill | 旧 backfill 有 ops run，gap 与 run success 未绑定 | registered，disabled；超过 100 个缺口拒绝自动放大修复 |
| quality gate | 内存 hard-coded 23:30，直接运行 quality runner | `quality_gate@1`，23:30 | `ops_sync_runs` + `core_trade_calendar` | `ops_quality_results` / alerts | 旧 gate 自身无 ops run | registered，disabled；success+gap>0 判假绿并 `alert=` |

## 2. 持久化模型

- `ops_sync_definitions`：同一 `definition_key` 可保存多版本；代码 registry 是受审查的不可变版本来源，DB 保存版本快照和独立的 `activation_state/enabled`。seed 只更新定义内容，永不自动启用。
- `ops_sync_runs`：与 `ops_jobs` 一一关联，保存 definition/version/run key、trigger、`running/success/failed/partial/skipped`、`gap_count`、`error_class` 和 JSON summary。
- `ops_job_leases`：以 `concurrency_key` 为主键，owner token + expiry + heartbeat 实现跨进程 `max_instances=1`。APScheduler 同时设置 `max_instances=1` 和 `coalesce=True`。
- schedule run key 有唯一约束；同一触发分钟重复入队会在事务内回滚并去重。

Phase 2a 的 `sync_gate` 元数据在 `ops_quality_checks` 中保持 disabled，避免旧
quality runner 扫描未知类型；实际 23:30 启停只由 versioned `quality_gate`
definition 管理。gate 仍把每次结果/告警写入既有 quality tables。

失败分类为 `upstream_empty`、`rate_limit`、`timeout`、`db_error`、
`data_gap`、`data_error`、`config_error`、`concurrency`、`unknown`。
失败和 partial 统一记录 `alert=sync_phase2a` 日志；quality gate 记录
`alert=phase2a_quality_gate` 并写现有 `ops_quality_alerts`。

## 3. watermark 与完整性

复用 `sync.watermark.build_watermark_key()`，键固定为
`dataset::MARKET::INSTRUMENT::source`。日终全市场通过验收后写 `ALL`，
可恢复 backfill 继续使用已有 instrument 级键。写入/事务失败、上游零行、
completion probe 为空或 `gap_count>0` 均不推进。

`scripts/check_sync_integrity.py` 以 `core_trade_calendar` 的 SH/SZ 开市日和
当日有效 `EQUITY` 标的集合对账 canonical daily keys。当前没有结构化停牌
例外表，因此结果中的停牌缺口保持 FAIL/待分类，不被静默排除。HK/US calendar
未进入 core 时只返回 SKIP；数据日期推断仅作诊断，永不产生 PASS。

## 4. 激活与回滚顺序

2026-09-03 验收时，本节列出的 Phase 2a 定义都是 `registered + enabled=0`。这句话不覆盖后来的产品主数据：`event_us_basic`、`event_us_etf`、`event_hk_etf_index` 已在 2026-10-01 生产启用，以 [`runbooks/product-master.md`](./runbooks/product-master.md) 为准。它也不覆盖 `a_eod_bundle` 的生产当前行。

2026-10-01 生产只读核对：约 19:24 `a_eod_bundle` 曾是 `active + enabled=1`，cron `5 21 * * 0-4`（当时行 updated 2026-09-03）。同日约 19:35 运维改回 `enabled=0`，`activation_state` 仍是 `active`，cron 未改，行 `updated_at` 为 2026-10-01 19:35:44（Asia/Shanghai）。空库 seed 仍插入 `registered + enabled=0`，且不覆盖已有开关。当前的 0 是这次关掉之后的生产行，不是「seed 保持禁用」那句旧话，也不要按 19:24 的库存再打开。它曾经和 21:00 mirror、15:10/16:40/22:10 incremental 叠成第三个 A 股写入器，适配器仍是 mirror-first，运行可以是 partial。不要把它当成已经收口的主表入口。数字和 partial 记录见 [ADR 0006](./adr/0006-a-share-daily-dual-write.md)。下面的切换顺序仍适用于还没改成「只写主表」的日线定义。

2026-10-01 后续，仍不打开 `a_eod_bundle`。进程内 incremental 的星期从 `1-5`（周二至周六）改为 `0-5`（周一至周六），钟点不变，用来补上周一的主表写入；周六补拉保留。21:00 混跑里，A 股三源 `canonical_status` 不是 `ok` 时只告警 A 股（`a_share.ok=false`），不把整轮打成失败，也不推进 A 股 `ALL` 水位。港股和申万照常记自己的状态。历史日的 mirror-only 用 `scripts/reconcile_a_share_daily_gap.py` 先 dry-run 再定点回补，部署不自动执行。细节见 ADR 0006 第 3.3.1 节。

安全切换必须：

1. 在禁用态完成 dry-run、当日幂等实跑、双写 hash/键集和 watermark 验证。
2. 选择无在途 run 的变更窗，先停对应旧 writer；不得先开新任务。
3. 将单个定义改为 `active + enabled=1`，reload 单一 scheduler，观察该窗口。
4. 失败回滚先禁用新定义，再只恢复一条对应旧 schedule。

旧 21:00 writer 的显式开关为 `FIN_DATA_MIRROR_CRON_ENABLED`（默认 `1`）。
切换窗先配置为 `0` 并重启确认 `data_mirror_daily_refresh` 未注册，再激活新定义；
回滚时先禁用新定义，随后恢复开关并重启。Phase 2a 本批未修改该生产变量。

21:00 mirror cron 至少在新 A/HK 定义连续 5 个交易日 PASS 后才可退；
15:10/16:40 全拉和完整 Phase 2b 退役要求逐日键集/freshness 连续 10 个交易日
PASS、429/timeout/DB error 演练可恢复、无 lease 重叠、23:30 能抓到假绿，且
fund NAV/SW/HK/US 的 calendar/instrument/canonical 前置项已关闭。

## 5. 2026-09-03 验收与接管结论

下面是当天的记录，不改写。产品主数据三条定义的后来启用不改写这一节。其中「未激活新定义」只描述 2026-09-03。`a_eod_bundle` 后来曾短暂 `enabled=1`，2026-10-01 19:35 起又是 `enabled=0`，以 [ADR 0006](./adr/0006-a-share-daily-dual-write.md) 为准。

- 生产 additive DDL 已落地；17 个 v1 定义全部为 `registered + enabled=0`，
  旧 `cron_tasks` 与 21:00 内存任务均未变更。
- 21:00 旧任务完成：A daily/daily_basic/adj_factor 分别 5549/5549/5569
  行，HK 2251 行，SW 439 行；SW 的 canonical sink 按既有策略明确 SKIP。
- 新入口随后只实调 A bundle 一次。三接口返回行数与 mirror/canonical 写入行数
  一致；逐日 gate 得到 daily 20、daily_basic 20、adj_factor 0 个缺口，run 为
  `partial + data_gap + gap_count=40`，对应 ops job 为 failed，三个 ALL watermark
  均不存在。这证明“writer 返回不等于 run done”。
- 首次手工验收曾发现预填交易日历被错误取到 2026-12-31；零行保护使该 run
  fail-closed 为 `upstream_empty`，没有推进 watermark。解析逻辑已改为
  `MAX(open_day <= requested_or_today)` 并增加未来日期回归测试。
- 20:5x 已不足以在 21:00 前完成受控重启/观察，因此未重启、未激活新定义。
  今夜由旧任务继续写入是明确的过渡策略；明日变更窗从 `a_eod_bundle` 单任务
  开始 shadow/active 验证，不能同时保留两个 writer。
