# ADR 0006：A 股日频双写收口

- 状态：提议。2026-10-01 仓库 DDL 与 incremental 未映射口径已按第 4 节 Phase 1 / Phase 2 落地。历史键差脚本、周一 incremental 星期、21:00 的 A 股成功口径见第 3.3.1 节。按审计代码补写、A 股日频健康检查、以及 API read-through 默认不写主表见第 3.3.2 节。Phase 3 第一步给 `quote/daily` 加了默认关闭的读开关 `FIN_DATA_A_SHARE_QUOTE_DAILY_READ`；2026-10-23 生产已把这一项设成 `market`。同日仓库把 `daily-basic` 与 A 股 `adj-factor` 的读开关接上。红 K 补洞的开关仍只留名。退出条件未满足，见第 4 节。这次不改生产开关，不对生产执行 DDL，不打开 `a_eod_bundle`，不把 `FIN_DATA_READ_SOURCE` 设成 `canonical`，也不打开 `FIN_DATA_A_SHARE_API_CANONICAL_SINK`。

2026-10-24：`daily-basic` 与 A 股 `adj-factor` 的代码默认改为 `market`（不设置即读主表，显式 `mirror` 才回退）。依据是当日只读差分，全日样本 `mirror_only=0`，而 10 月残量日 mirror 只剩个位数，再默认读 mirror 会把半空轨当成产品事实。`quote/daily` 的代码默认仍是不设置 = `mirror`，生产环境变量已经是 `market`。A 股三源 dual-write 在 canonical upsert 失败时回滚本批 mirror，任务不得记成功，不推进水位。`partial`（未映射）仍留下已映射主表行，但不是干净成功。说明见 [a-share-daily-triad-authority.md](../a-share-daily-triad-authority.md)。
- 范围：A 股个股日频三份数据：`daily` → `mirror_a_daily` / `market_daily_kline`，`daily_basic` → `mirror_a_daily_basic` / `market_daily_basic`，`adj_factor` 的 A 股行 → `mirror_adj_factor` / `market_adj_factor`。
- 不做：见第 5 节。港股、美股、ETF、申万、基金净值和财务都不在本文改写路径里。
- 生产现状以第 6 节 2026-10-01 只读核对为准。空库 seed 的默认开关不能代替 `ops_sync_definitions` 里 `is_current=1` 的行。

目标事实源沿用 [Tushare 本地化计划](../tushare-localization-plan.md) 的主表结论，调度顺序沿用 [Phase 2a](../tushare-phase2a-scheduler.md) 第 4 节。本文只把这两份计划收成 A 股日频可以执行的阶段，不重写它们。产品主数据的 16:10 仍以 [A 股 runbook](../runbooks/a-share-product-master.md) 和 [总表](../runbooks/product-master.md) 为准。

## 1. 现在谁在写、谁在读

`market_daily_kline`、`market_adj_factor` 是多资产表。A / HK / US / ETF / 申万共用同一张物理表，用 `core_instruments` 区分。收口时的覆盖、停写、兼容视图都要加个股条件，不能按整表 `MAX(trade_date)` 或整表改名来做。个股条件用 `core.symbol_utils.listed_equity_sql`：粗类 `equity`（粗类为空才认细类 equity），排除 quarantine 和 `is_index=1`。`jobs/sync_integrity.py` 的期望集还要求 `list_status='L'`，并且 `list_date` / `delist_date` 包住该交易日。

收口之前，持续维护得最完整的 A 股个股日频库存仍是 `mirror_a_daily`，以及 basic / adj 的 mirror。行情接口默认 shadow。`market_*` 是多资产汇，加上已经站在主表上的内部读者；它还不是可靠的、排他的消费事实源。目标事实源仍是收口之后主表里的 A 股个股行。Phase 0 显示最近一个开市日可以和 mirror 对齐，日与日之间的路径还不稳。

### 1.1 两条日终写路径，加上曾经短暂打开的第三个写入器

| 入口 | 时刻（Asia/Shanghai） | 写入 | 未映射代码时 |
| --- | --- | --- | --- |
| `ops_incremental_daily_1510` / `_1640` / `_2210` | `10 15`、`40 16`、`10 22`，表达式 `1-5` | 只写 `market_daily_kline`、`market_daily_basic`、`market_adj_factor`。入队参数 `markets=["A"]`，默认带 `daily_basic` 和 `adj_factor` | 已映射行照常 upsert。未映射代码留在 `failed`，并写 `shadow_write_audit` status=`PARTIAL`。有写入时游标记到该日，但任务以 `partial_fail` 失败，不记 done，也不推进 `ALL` 水位。整日都对不上、或上游空响应时不写，游标留在本轮开始 |
| `data_mirror` 21:00 | `FIN_DATA_MIRROR_CRON_ENABLED` 默认 `1`，`day_of_week=mon-fri` | 先写 mirror，再在同一事务里调 canonical sink。默认源含 `a_daily`、`a_daily_basic`、`adj_factor`，以及本文不收口的 `hk_daily`、`sw_sector_daily` | mirror 按 `ts_code` 照写。sink 跳过未映射行并记 `shadow_write_audit` status=`PARTIAL`。缺列导致的 upsert 失败在 savepoint 内回滚，返回 `failed`，不向外抛。cron 把非 ok 记成 `mirror_ok:canonical_*`，刷新继续，下一日照跑 |
| `a_eod_bundle` | `5 21 * * 0-4`。生产当前行 `activation_state=active`、`enabled=0`（2026-10-01 19:35 Asia/Shanghai）。同日约 19:24 曾短暂 `enabled=1` | 适配器 `legacy_mirror_refresh`，内部仍是 `pull_one_day_detailed`：mirror-first，再 sink。不是只写主表。当前未启用 | 与 21:00 同一类跳过。重新打开后，`status` 不以 `fail` 开头时，后续 integrity 仍可能继续 |

读路径上还有一条写入：`get_or_fetch` 发现 mirror 窗口有缺口时会调上游并写 mirror。A 股 `a_daily` / `a_daily_basic` / `adj_factor` 默认不再在这条请求路径上调用 canonical sink（`FIN_DATA_A_SHARE_API_CANONICAL_SINK` 默认关，设为 `1` 才恢复）。21:00 cron 仍走 `_upsert_mirror_result`，不受这个开关影响。港股 `hk_daily` 的 `get_or_fetch` 仍是 mirror 再 sink。单标的行情在 shadow 模式下因此仍会写 mirror，但默认不再写这三份的主表。整段改为 cache miss 只入队、连 mirror 也不写，仍是 Phase 3，本次不做。

`a_eod_bundle` 在 2026-10-01 约 19:24 曾短暂 `enabled=1`，当时和 21:00、15:10/16:40/22:10 叠成第三个 A 股写入器。同日约 19:35 运维把它改回 `enabled=0`，`activation_state` 仍是 `active`，cron 仍是 `5 21 * * 0-4`，行 `updated_at` 为 2026-10-01 19:35:44（Asia/Shanghai）。空库 seed 仍可能插入 `registered + enabled=0`，而且 seed 不覆盖已有开关。当前生产行是运维关掉之后的状态，不是 seed 默认值，也不要再理解成 19:24 的 `enabled=1`。`event_a_stock_basic`、`event_etf` 仍是 `registered`、`enabled=0`。

它只把 `status` 以 `fail` 开头当成上游失败；`mirror_ok:canonical_failed` 不会挡住后续 integrity。定义重新打开之后，当天若已被 incremental 写进 `market_*`，integrity 仍可能 PASS 并推进水位。所以这条定义即使再启用，也不是“只写主表”的入口。2026-09-30 21:05 的运行是 `partial`、`gap_count=36`（当时它是开着的）。不要在本变更里把它再打开，也不要在适配器改成「只 upsert 主表且 `canonical_status=ok`」之前把它当成收口写入器。

16:10 `cron_tasks.a_stock_basic`（`10 16 * * 0-4`，`enabled=1`）不写日频表。它把上市（L）新股插入 `a_stock_basic` 和 `core_instruments`。`event_a_stock_basic` 保持关闭，避免和它双跑。

仓库里 APScheduler `from_crontab` 的既有口径是 0=周一，因此核对当时的 `1-5` 是周二至周六，`0-4` 是周一至周五（[product-master.md](../runbooks/product-master.md)）。按这个口径，周一没有 15:10/16:40/22:10。`a_eod_bundle` 当前 `enabled=0`，周一的主表写入只剩 21:00 的 sink。周六 incremental 会触发，是否有交易日要看日历。上表保留核对当时的 `1-5`。后续把进程内 incremental 改成 `0-5`（周一至周六），见第 3.3.1 节。不打开 `a_eod_bundle`。

近期 `ops_jobs` 的形状见第 6 节：改口径之前，incremental 的 `daily_kline` 经常因未映射代码整日失败、`upserted=0`；同一天较晚的一轮可以在映射完成后把该日补上。改完之后，已映射行会在较早一轮写上，任务仍然失败，下一轮按现有窗口再拉最近交易日。

### 1.2 谁在读

| 消费者 | 实际读哪边 | 说明 |
| --- | --- | --- |
| `GET /api/v1/tushare/stock/quote/daily`、`/daily-basic`、`/quote/adj-factor` | 默认 mirror | 单 `ts_code`、不传 `trade_date` 时走 `get_or_fetch`。`FIN_DATA_READ_SOURCE` 默认 `shadow`：返回 mirror 行，并行探测 canonical。这个变量是进程级的，改成 `canonical` 会连带 HK/US 日线、财务、申万、ETF。只传 `trade_date` 的全市场查询不进 mirror，直接打上游 |
| 选股 `services/screen_executor.py` | `market_daily_kline`、`market_daily_basic`、`market_adj_factor` | 限定 `market IN ('SH','SZ','BJ')` 且非指数。基本面只用已有列 `pe_ttm`、`turnover_rate`、`volume_ratio`。这是内部读者，不把主表提升成排他事实源 |
| 宽度 `aggregate_kline_breadth`、日线条数兜底 | `market_daily_kline` | `aggregate_daily_breadth` 先打带 `trade_date` 的上游 daily（该形态不进 mirror），失败再聚合本地日线 |
| 红 K `crawl_kline_stats.py` | 先 `market_daily_kline`，缺口用 `mirror_a_daily` | 15:30。当天还没有日线时用东财快照，不在本收口里改 |
| `quality_runner`、健康检查 | `market_daily_kline` 的沪深京个股 | `/health/dashboard` 的「A股日线」和 `quality_runner` 的 freshness / completeness 用 `a_share_listed_equity_sql`，新鲜度再对 `core_trade_calendar` 数落后的开市日。港股红 K 仍读自己的表，不用这条个股条件。日历缺失时健康检查退回自然日，但仍不用整表 `MAX(trade_date)` |

消费口径：行情接口默认 shadow，对外完整库存是 mirror。选股和 K 线宽度已经站在主表上，它们要的是主表当天覆盖完整；覆盖不完整时，它们读到的是汇，不是已经收口的事实源。行情接口要等主表列和键都盖住 mirror，再按接口切。

## 2. 目标事实源和读切换顺序

收口之后，A 股个股日频的事实源是三张主表里、落在 `listed_equity_sql` 且 `list_status='L'` 的行。收口之前不适用这一句：对外消费仍以 `mirror_a_*` 为准。

| 数据集 | 收口后的事实源 | mirror 的终点 |
| --- | --- | --- |
| `a_daily` | `market_daily_kline` 的 A 股个股行 | 停写后，`mirror_a_daily` 可改成只读兼容视图 |
| `a_daily_basic` | `market_daily_basic` 的 A 股个股行 | 停写后，`mirror_a_daily_basic` 可改成只读兼容视图 |
| `adj_factor` 的 A 股行 | `market_adj_factor` 中的 A 股个股 | `mirror_adj_factor` 仍是 A/HK/US 共用物理表。本方案不改名、不替换成视图 |

主表继续接待港股、美股、ETF、申万的写入。A 股收口不给这些写入加市场过滤，也不把表拆开。2026-09-30 同一天，`market_daily_kline` 在个股之外还有 etf 与 other，见第 6 节。

读的切换顺序：

1. 保持选股、K 线宽度、质量巡检读主表。它们不先改到 mirror。最新日覆盖还不能按日稳定对齐之前，这些读者看到的是不完整主表，这是现状，不是切换。
2. 只切 `quote/daily`（`a_daily`）。OHLCV 列与 mirror 对齐，按该接口切到 canonical 投影。保持 `FIN_DATA_READ_SOURCE` 不变。开关是 `FIN_DATA_A_SHARE_QUOTE_DAILY_READ`，默认不设（mirror）。见第 4 节 Phase 3 第一步。
3. 红 K 的历史补洞改为只读主表。15:30 的东财快照逻辑不动。`FIN_DATA_A_SHARE_RED_K_FILL_READ` 仍未接线。
4. 再切 `daily_basic` 行情。生产上 sink 要写的 `close`、`turnover_rate_f`、`ps_ttm`、`dv_ttm`、`total_share`、`float_share`、`free_share` 已经在（2026-10-01）。仓库 DDL 仍可能落后，空库要靠迁移补齐，不能把「仓库没有列」理解成生产缺列。列齐之后，这个接口仍要等键和业务列对账通过才能切。选股不依赖这些列。读开关 `FIN_DATA_A_SHARE_DAILY_BASIC_READ` 已接到 `stock_daily_basic`。2026-10-24 起不设置即 `market`；显式 `mirror` 才是遗留读。
5. `adj_factor` 只对 A 股个股走主表投影。HK/US 读者继续走现有路径。读开关 `FIN_DATA_A_SHARE_ADJ_FACTOR_READ` 已接到 A 股 `stock_quote_adj_factor`。2026-10-24 起不设置即 `market`；显式 `mirror` 才是遗留读。
6. `aggregate_daily_breadth` 的主路径改为聚合主表个股宇宙，不再先打上游全市场 daily。
7. 上述接口切到主表之后，cache miss 只提交 repair，不在 API 进程写 mirror 或主表。这是本地化计划里「API 不直接写业务表」在这三份数据上的落地，账户拆分仍按那份计划，不在本文展开。

## 3. 前置

列和开关的生产现状已经在第 6 节记下。审计成功口径和新股跳过仍是后续代码。这些没做完之前，不进入第 4 节的 Phase 4。已经打开的 `a_eod_bundle` 继续当作 mirror-first 的第三个写入器，不当作收口入口。本文不改它的 `enabled`。

### 3.1 列

2026-10-01 生产核对：`market_daily_kline`、`market_daily_basic`、`market_adj_factor` 都已有 lineage（`source`、`fetched_at`、`ingest_run_id`、`raw_hash`、`quality_status`）。`market_daily_basic` 已有 `close`、`turnover_rate_f`、`ps_ttm`、`dv_ttm`、`total_share`、`float_share`、`free_share`。Phase 1 的「在生产上 `ADD COLUMN`」大体已经做完。仓库 `migrations/phase1_schema.sql` 与 `scripts/phase1_schema.sql` 已补上同一组可空列；落后的 warehouse 用 `migrations/20261001_market_daily_lineage.sql`，按列幂等，已有列则跳过。不能用这次仓库变更代替生产核对，也不要在生产上再跑一遍，好像这些列还不存在。

sink 对这三份数据 `include_lineage=True`，upsert 会带上 lineage。incremental 的 INSERT 列清单是原先那几列，新列保持可空时，旧 INSERT 仍能写。近 15 日审计里没有缺列造成的 `FAILED`，见第 6 节。

后续仓库迁移只做 additive `ADD COLUMN`，可空，不回填历史 `source`，不 `DROP`，不改唯一键。历史行 lineage 为空，直到被一次成功的 sink 或专门回填盖上。业务列对账不把空 lineage 当成失败。

### 3.2 审计

`shadow_write_audit` 已是 sink 的跳行和失败记录。Phase 2 之前用它看 `a_daily`、`a_daily_basic`、`adj_factor` 的 `PARTIAL` / `FAILED`，不新造审计表。

近 15 日（截至这次核对）这三份只有 `PARTIAL`（46 / 45 / 50），信息是「N rows could not be mapped/normalized」，不是缺列的 `FAILED`。

成功条件要补在以后的代码里，本文只定口径：A 股这三份数据的 `canonical_status` 不是 `ok` 时，该次运行不得记成成功，也不得推进 `ALL` 水位。21:00 这条 cron 同时拉港股和申万，A 股 sink 失败只告警 A 股，不把整次 `run_daily_refresh` 打成失败。`mirror_ok:canonical_failed` 在已经打开的 `a_eod_bundle` 里必须视为失败；改这个判断属于后续代码，在把它当成收口写入器之前做完。当前它已经在跑，partial 不会被这个缺口拦住。

### 3.3 覆盖 SQL

验收用 `scripts/check_sync_integrity.py` 对 `a_daily`、`a_daily_basic`、`adj_factor`、市场 `A` 的结果。手写 SQL 与它对齐，并且只用于只读。mirror 的日期是 `YYYYMMDD` 字符串，主表是 `DATE`。下面用日历日 `2026-09-02` 作占位，执行时换成 `core_trade_calendar` 上不晚于今天的最近开市日。第 6 节已经用 2026-09-30 等日期留下一批个股键差，那是 `mirror_a_daily` 对主表上市个股，不是 basic / adj 的逐日表。

个股成员条件与 `listed_equity_sql('i')` 一致：

```sql
-- 只读。日期换成目标开市日。不要用 market_daily_kline 的整表 MAX 代替 A 股交易日。
SET @d_iso = '2026-09-02';
SET @d_compact = '20260902';

-- 主表个股覆盖
SELECT 'market_daily_kline' AS src, COUNT(DISTINCT k.instrument_id) AS n
FROM market_daily_kline k
JOIN core_instruments i ON i.id = k.instrument_id
WHERE k.trade_date = @d_iso
  AND i.market IN ('SH','SZ','BJ')
  AND i.list_status = 'L'
  AND (i.list_date IS NULL OR i.list_date <= @d_iso)
  AND (i.delist_date IS NULL OR i.delist_date >= @d_iso)
  AND (
    LOWER(TRIM(COALESCE(i.instrument_type, ''))) IN ('equity','stock','a_stock','ashare')
    OR (
      (i.instrument_type IS NULL OR TRIM(i.instrument_type) = '')
      AND UPPER(TRIM(COALESCE(i.asset_type, ''))) IN ('EQUITY','STOCK','A_STOCK','ASHARE')
    )
  )
  AND LOWER(TRIM(COALESCE(i.governance_flag, 'active'))) <> 'quarantine'
  AND UPPER(TRIM(COALESCE(i.instrument_type, ''))) <> 'QUARANTINE'
  AND COALESCE(i.is_index, 0) = 0;

-- mirror 有、主表个股没有的代码（新上市或未映射会落在这里）
SELECT m.ts_code
FROM mirror_a_daily m
LEFT JOIN core_instruments i ON i.symbol = m.ts_code
LEFT JOIN market_daily_kline k
  ON k.instrument_id = i.id AND k.trade_date = @d_iso
WHERE m.trade_date = @d_compact
  AND k.instrument_id IS NULL
ORDER BY m.ts_code
LIMIT 50;
```

`market_daily_basic`、`mirror_a_daily_basic` 用同一形状再跑一遍。`adj_factor` 必须带同样的个股 JOIN，禁止对 `mirror_adj_factor` 或 `market_adj_factor` 做无市场过滤的行数对比。多资产最新日分布用现成的 [market_daily_kline_latest_coverage.sql](../sql/market_daily_kline_latest_coverage.sql)，它不能当作 A 股收口的通过条件。

通过线与本地化计划第 7.1 节相同：期望个股键差为 0，或每一条差额都有负责人、原因和到期日；共同键的业务列 hash 差为 0。停牌没有结构化例外表时，缺口保持 FAIL，不从期望集里静默删掉。`ops_sync_integrity_exceptions` 不存在时，integrity 检查保持 fail-closed。

### 3.3.1 历史键差、周一主表、21:00 的 A 股成功口径

这一节是 2026-10-01 在第 6 节键差之后补的操作说明，不改第 6 节的核对数字。

中间日的 mirror-only 不会被全市场 incremental 自动重放。`incremental_window` 从游标或主表 `MAX(trade_date)` 往前走。#49 之前，未映射代码会让当天三张主表都不落库；#49 之后已映射行会写入，更早的日期仍然留着。第 6.2 节的 2026-09-29（mirror_only 16）和 2026-09-24（mirror_only 14）就是这种缺口，最新日 2026-09-30 当时是 0。周一则是另一条：进程内 incremental 的 `1-5` 在本仓库是周二至周六，`a_eod_bundle` 虽是周一至周五但 `enabled=0`，周一主表几乎只靠 21:00 的 sink。21:00 原先把非 ok 的 canonical 记成 `mirror_ok:canonical_*`，整轮继续，看起来像成功。

只读对账和定点回补用 [reconcile_a_share_daily_gap.py](../../scripts/reconcile_a_share_daily_gap.py)，SQL 预览是 [reconcile_a_share_daily_gap.sql](../../scripts/reconcile_a_share_daily_gap.sql)。默认 dry-run，不随部署执行。宇宙用 `a_share_listed_equity_sql`（沪深京个股，非隔离，非指数），不是第 3.3 节那条还要求 `list_status='L'` 的验收 SQL。`--apply` 只把 mirror 有、主表没有的上市个股行交给现有 `write_canonical_rows`，不另写 INSERT，不推进 `ALL` 水位，不改 `core_instruments`。ETF 和未映射行记 `outside_universe`，不回补。

收口：每个目标日、每个所选数据集的 `mirror_only=0`。`market_only` 只报告。默认数据集是 `a_daily`（`mirror_a_daily` 对 `market_daily_kline`）。`a_daily_basic` 和 `adj_factor` 用同一脚本的 `--datasets`。

周一的最小改动是把进程内三档 incremental 从 `1-5` 改成 `0-5`（周一至周六）。钟点仍是 15:10 / 16:40 / 22:10。周六保留，因为原来就会对最近交易日再拉一次，收窄星期会少掉这档。表达式在进程启动时注册，不改 `ops_sync_definitions.enabled`，也不打开 `a_eod_bundle`。部署后要等进程重启，这三档才会在周一入队。

21:00 `run_daily_refresh` 在 A 股三源的 `canonical_status` 不是 `ok` 时，摘要里 `a_share.ok=false`，并打 `alert=a_share_canonical`。同一轮的 `hk_daily`、`sw_sector_daily` 照常记自己的状态，整轮不因此抛错。这条 cron 本身不推进 `ALL` 水位。`a_eod_bundle` 仍是 `enabled=0`；它的适配器若被手动跑，A 股 canonical 非 ok 时结果是 `partial`，不调用 `advance_watermark`。港股、美股定义仍按原有 integrity 口径决定是否推进自己的水位。

### 3.3.2 按审计代码补写，以及健康检查和 API 不写主表

全市场 incremental 追上最近交易日之后，更早日期的 `PARTIAL` 不会自动重放。16:10 把新股写入 `core_instruments` 时，如果 15:10 已经把这些代码留在审计里，而该日又不是下一次增量窗口会再拉的最近交易日，主表会一直缺这几行。这和按日键差不是同一件事。

| | `reconcile_a_share_daily_gap.py` | `repair_a_share_audit_gaps.py` |
| --- | --- | --- |
| 找缺口 | 某一天 mirror 有、上市个股主表没有 | 最近 `shadow_write_audit` 里 `a_daily` / `a_daily_basic` / `adj_factor` 的 `PARTIAL`，文案含 `could not be mapped/normalized` |
| 补什么 | 该日全部 mirror-only 上市个股 | 这些代码里，主数据已经在上市个股宇宙、并且 mirror 或审计载荷里有行情行的那些 |
| 不补 | ETF、未映射、非个股，记 `outside_universe` | 主数据还没有的代码留 `still_unmapped`；没有行情行的记 `mirror_missing`，不打上游 |
| 收口 | 每个目标日 `mirror_only=0` | 所选范围 `actionable=0`。仍未映射的审计保持 `PARTIAL`，等 16:10 之后再跑。不要求 `PARTIAL` 行数先变成 0 |

两边都复用 `write_canonical_rows`，都不推进 `ALL` 水位，都不改 `core_instruments`。同一条审计里只有一部分代码写上时，状态保持 `PARTIAL`。全部代码都已在主表、且没有未映射 / 缺行情 / 宇宙外残留时，才把该条标成 `REPLAYED`。默认 dry-run，不随部署执行，也不注册 cron。`--days` 最大 90；更早的整日历史用按日脚本，不用本脚本扫。

`/health/dashboard` 里名叫「A股日线」的源，以及 `quality_runner` 的 freshness，以前用 `market_daily_kline` 整表 `MAX(trade_date)`。港股或美股更新会把这个日期抬高。现在这两处只取 `a_share_listed_equity_sql` 的最大交易日。健康检查再拿 `core_trade_calendar` 上不晚于今天的最近开市日，按错过的开市日和阈值 3 比较。completeness 的窗口和空值计数同样只覆盖这个个股宇宙。`market_hk_kline_stats` 等其余健康源不改。

`get_or_fetch` 对 `a_daily`、`a_daily_basic`、`adj_factor` 默认 `canonical=False`，缺口仍补 mirror，读路径不变，但不调用 `write_canonical_rows`。`FIN_DATA_A_SHARE_API_CANONICAL_SINK=1` 恢复旧的请求路径双写。`hk_daily` 以及 21:00 的 `_upsert_mirror_result` 不读这个变量。不要为此把 `FIN_DATA_READ_SOURCE` 设成 `canonical`。cache miss 改为只入队 repair、连 mirror 也不写，留在 Phase 3。

### 3.4 新上市

竞态来自时刻，不来自缺一张表：

1. 15:10 的 incremental 早于 16:10。2026-10-01 15:10 的失败名单里同时有深市与北交所代码，整日 `upserted=0`，见第 6 节。那是改口径之前的作业。改完之后，对得上的代码会写入，对不上的留在 `failed` 和 `shadow_write_audit`；任务仍失败，`ALL` 水位不推进。
2. 16:10 `a_stock_basic` 插入上市新股。16:40 只有在这批插入已提交、且代码确实在 L 清单里时才能写进主表。2026-10-01 16:40 已把 `last_trade_date=2026-09-30` 写成 upserted=5561。incremental 追上最近交易日之后，下一次全市场增量仍会再拉这一天，所以 16:10 新插入的代码可以在 16:40 补上。
3. 21:00 不论主表有没有这个代码，mirror 都有这一行。sink 跳过未映射行。cron 不因此失败。审计停留在 `PARTIAL`。这条路径的成功口径本次没改。
4. 22:10 不再因为个别未映射代码整日不写。2026-09-30 22:10 的整日失败是改口径之前的作业。本变更没有把 22:10 改成「只补审计代码」；它仍是全市场增量，表达式不变。
5. 若周一确实没有 incremental，则周一的主表取决于 21:00 的 sink。`a_eod_bundle` 当前 `enabled=0`，21:05 不会跑。21:00 仍是 mirror-first。sink 跳过未映射行时，mirror 有数、主表缺这些代码，审计是 `PARTIAL`，任务不一定失败。

incremental 已按下面的口径改代码。21:00 的 A 股成功口径见第 3.3.1 节。按审计代码补写见第 3.3.2 节，它是手动脚本，不是新的 cron：

- 新股仍只由 16:10 `a_stock_basic` 插入 `core_instruments`。日频任务不凭一条 K 线造主数据，也不把缺席代码改成 quarantine。
- 未映射代码记入当次 `failed` 和 `shadow_write_audit`（`PARTIAL`，「N rows could not be mapped/normalized」），已映射的行照常 upsert。一个新代码不再让整日作废。有写入时游标记到该日，不再为了这一个代码停在本轮开始。整日都对不上时不写，游标留在本轮开始。
- 该日任务在缺口还在时抛 `partial_fail`，`job_worker` 记 failed，不记 done。incremental 不调用 `advance_watermark`，不会把 `ALL` 水位当成干净成功推进。
- 16:10 之后仍然对不上的代码留在审计里，等下一次主数据日更，不在日频任务里降级或删除。按审计代码补写是第 3.3.2 节的手动脚本，不随日频任务跑，也不推进 `ALL` 水位。已追上时，现有 `incremental_window` 会再拉最近一个交易日；更早日期的未映射不会被全市场增量自动重放。

## 4. 分阶段

阶段是以后可以改调度的顺序。本次落地的是 Phase 1 的仓库 DDL，以及 Phase 2 里 incremental 的未映射口径。调度表达式和开关不动。回滚时先停新写入，再恢复唯一的旧写入，不同时开着多条 A 股日终任务。`a_eod_bundle` 当前是 `enabled=0`；若以后重新打开再回滚，先确认 21:00 或 incremental 里至少还有一条在写。

### Phase 0：只读基线

2026-10-01 约 19:24（Asia/Shanghai）的只读核对已经做完，数字在第 6 节。本阶段不写库、不改任务、不重启。

- 退出：列是否存在、最近开市日的键差、`shadow_write_audit` 状态分布、incremental 失败原因、`a_eod_bundle` 与 `event_a_stock_basic` / `event_etf` 的 `enabled` 都有记录。这次核对满足该退出。
- 这次退出说明的是：最近一个开市日的个股键可以对齐，路径还不稳。中间历史日仍有 mirror-only 缺口。核对当时 incremental 会因未映射整日作废；`a_eod_bundle` 当时在跑但是 partial，19:35 起已 `enabled=0`。21:00 路径留下 `PARTIAL` 审计。消费侧最完整的 A 股个股日频库存仍是 `mirror_a_*`。
- 回滚：无数据变更。

### Phase 1：确认生产列，并让仓库 DDL 跟上

生产列已经在。本阶段不是对生产再执行 `ADD COLUMN`。15:10/16:40/22:10 和 21:00 保持原调度。`a_eod_bundle` 保持当前 `enabled=0`。

- 退出：第 6 节的列清单在生产上仍然成立（本次已确认）。仓库 `phase1_schema.sql` 两份副本，以及 `migrations/20261001_market_daily_lineage.sql`，补上同一组可空列，使空库与生产形状一致。迁移按列跳过，生产上再执行也是空操作，但本次不安排对生产执行。之后一次 A 股 sink 的失败原因不是未知列；本次审计的形态是未映射 / 未规范化的 `PARTIAL`。incremental 在代码都能映射时，原 INSERT 仍成功（2026-10-01 16:40，`last_trade_date=2026-09-30`，upserted=5561）。新列可空，旧 INSERT 不写 lineage。
- 回滚：不 `DROP COLUMN`。仓库迁移若只加可空列，回滚是不再把该迁移应用到新库；生产列留着。

### Phase 2：新股可跳过，双写还在

incremental 的未映射口径已按第 3.4 节改完。21:00 仍会把非 ok canonical 记成 `mirror_ok:canonical_*` 并继续跑港股和申万；A 股这一份是否算成功，改由第 3.3.1 节的 `a_share.ok` 和告警表达，不再把整轮当成 A 股成功。`enabled`、`FIN_DATA_MIRROR_CRON_ENABLED` 不动。`a_eod_bundle` 保持生产现状：`active + enabled=0`。本阶段不打开它，也不把它改成主表专用入口。进程内 incremental 的星期见第 3.3.1 节。

- 退出：演练一个尚未进入 `core_instruments` 的 A 股代码时，其余个股仍写入 `market_*`，该代码出现在 `shadow_write_audit`，任务不是成功，`ALL` 水位不推进。16:10 插入该代码之后，下一次已有时段的全市场增量（最近交易日会再拉）把它补进主表。同一轮 21:00 的 `hk_daily`、`sw_sector_daily` 不在本次改动里。
- 回滚：回退这次代码。调度没动，无需恢复 cron。

### Phase 3：按第 2 节切换 A 股读

仍是双写。每切一个接口之前，该数据集连续 5 个开市日 shadow 对账通过（键差和业务列 hash）。`FIN_DATA_READ_SOURCE` 保持默认 `shadow`，用接口自己的读源开关。切换之前，对外消费事实源仍是 `mirror_a_*`。

- 退出：`quote/daily`、红 K 补洞、`daily_basic`、A 股 `adj_factor`、宽度主路径都按第 2 节的顺序切完；这些路径的 cache miss 不再调用 `_upsert_mirror`。选股仍读主表，结果与切换前同一 `as_of` 的符号集合一致。第 3.3.2 节只停了 API 路径上这三份的 canonical sink，mirror 缺口仍会 upsert，不能当成这一条退出。下面的第一步也还没满足这一条。
- 回滚：只把刚切的那个接口拨回 mirror。不为此再开一条日终任务。

#### Phase 3 第一步：quote/daily 的读开关，默认关闭

仓库里现在有这个开关。2026-10-23 生产进程已把它设成 `market`；仓库和示例环境仍然不写这个值。`FIN_DATA_A_SHARE_QUOTE_DAILY_READ` 未设置时，`GET /api/v1/tushare/stock/quote/daily` 的单代码窗口仍走 `get_or_fetch`（shadow/mirror）。只有显式 `market` 才读 `market_daily_kline` 的 `a_daily` 投影，并且不调用 `get_or_fetch`。`FIN_DATA_READ_SOURCE` 保持默认 `shadow`。`canonical` 不是这个开关的合法值。

投影相对该请求窗口不完整时失败关闭：mirror 有键而投影没有，或可比业务列不一致，该请求返回 503，不回退上游，不写 mirror 或主表。两边都没有行时返回空列表，不补洞。只传 `trade_date` 或逗号多代码仍打上游。

`FIN_DATA_A_SHARE_RED_K_FILL_READ` 仍只保留名字。红 K 的 `_fetch_mirror_daily` 不读它。15:10 / 16:40 / 22:10 与 21:00 不动。`a_eod_bundle` 保持 `enabled=0`。

操作、对账和回滚见 [a-share-quote-daily-read-cutover.md](../runbooks/a-share-quote-daily-read-cutover.md)。

#### Phase 3 第二步：daily-basic 与 A 股 adj-factor 的读开关，默认关闭

仓库把这两个路由接到与 quote/daily 相同的比较和 503 语义。2026-10-24 起，`FIN_DATA_A_SHARE_DAILY_BASIC_READ`、`FIN_DATA_A_SHARE_ADJ_FACTOR_READ` 未设置时，单代码窗口读 `market_daily_basic` 或 `market_adj_factor` 投影，响应 `_read_source=market`，不调用 `get_or_fetch`。显式 `mirror` / `shadow` / `off` / 空字符串才走 `get_or_fetch`。不读 `FIN_DATA_READ_SOURCE`。`canonical` 不是这两个开关的合法值。

投影相对该请求窗口的最新交易日不完整时失败关闭：当日 mirror 有键而投影没有，或当日可比列不一致，该请求返回 503，不回退上游，不写 mirror 或主表。更早的缺行和 `canonical_only` 不 503。两边都没有行时返回空列表。只传 `trade_date`、逗号多代码，以及 `daily-basic` 的非空 `fields`，仍打上游。港股、美股复权因子不读 A 股这个开关。

不在仓库或示例环境里把这两个变量写成 `market` 赋值；默认来自代码。回滚是进程环境里显式写成 `mirror` 后重启。不打开 `a_eod_bundle`，不把 `FIN_DATA_READ_SOURCE` 设成 `canonical`，不设置 `FIN_DATA_A_SHARE_API_CANONICAL_SINK`。红 K 补洞仍不接线。

A 股三源（`a_daily`、`a_daily_basic`、`adj_factor`）的 dual-write：canonical upsert 失败时，本批 mirror 与主表一起回滚，失败审计单独留下，拉取状态以 `fail:` 开头。`a_eod_bundle` 因此抛错，不推进 `ALL` 水位。`partial` 仍提交已映射主表行，任务不是干净成功。港股、美股、申万不改这条。21:00 混跑不因为 A 股失败中断港股和申万。只刷 A 股三源且 canonical 非 ok 时，手动 refresh 返回 503。

### Phase 4：才把 A 股日终收成一个主表写入器

前置是 Phase 1–3 的退出条件，外加适配器改动：A 股日终成功必须看到 `canonical_status=ok`，并且该次运行只 upsert 主表。生产上的 `a_eod_bundle` 当前是 `active + enabled=0`。它在 2026-10-01 约 19:24 到 19:35 之间曾短暂 `enabled=1`。适配器仍是 mirror-first。重新打开、但运行仍可为 partial 时，这个开关不算 Phase 4 完成。2026-09-30 21:05 的 `gap_count=36` 不能计入下面的 5 个 PASS 日。本文不改这个开关。

顺序沿用 Phase 2a，范围收成 A 股三份数据：

1. 先停多余的 A 股旧写入，再让留下的那一条满足「只写主表」。21:00 不能用 `FIN_DATA_MIRROR_CRON_ENABLED=0` 整段关掉，那会停掉 `hk_daily` 和 `sw_sector_daily`。A 股的退出方式是从该 cron 的默认源里拿掉 `a_daily`、`a_daily_basic`、`adj_factor`，留下港股和申万。
2. 收口后的那条 A 股日终先连续 5 个开市日 PASS（run 成功且 `gap_count=0`，水位已推进），再拿掉 21:00 里的 A 股源。当前关掉、且仍是 mirror-first 的 `a_eod_bundle` 不计入这 5 日。它曾在 19:24 到 19:35 之间开过，那段 partial 运行也不计入。
3. 15:10 和 16:40 的全量式增量在逐日键集连续 10 个开市日 PASS、且 23:30 能抓住「job done 但几乎没写入」之后停用。22:10 改成按缺口修复，不再做第三次全市场拉取。这两条都是 Phase 2a 已写明的门槛。
4. `event_a_stock_basic` 继续关闭。16:10 内置任务仍是主数据日更。

- 退出：每个 A 股开市日只有一个日终写入器，目标只是三张主表里的 A 股个股行。`ops_sync_runs` 里该定义连续 5 个开市日 `success` 且 `gap_count=0`。港股 21:00、申万 21:00、16:10 `a_stock_basic` 仍在跑。
- 回滚：先把收口定义设回 `enabled=0`，再只恢复一个旧入口（21:00 的 A 股三源，或 15:10/16:40/22:10 里的一条）。恢复之前确认另一个入口已经停。若回滚的是本已打开的 `a_eod_bundle`，同样先确认还有一条 A 股日终在写。

### Phase 5：两张 A 股 mirror 退成视图

只处理 `mirror_a_daily` 和 `mirror_a_daily_basic`。停写之后改名为 `archive_mirror_<name>_<YYYYMMDD>`，建同名、不可更新的视图，从主表经 `core_instruments.symbol` 投影，日期格式化成 `YYYYMMDD`。观察至少 30 个自然日且不少于 20 个成功开市日。删除归档表需要单独确认。

`mirror_adj_factor` 留作物理表，直到港股和美股各自的收口方案接管它们的写入。

- 退出：库里没有对这两张旧物理表的 DML；视图下列名与现有行情接口一致；主表日检继续 PASS。
- 回滚：删掉视图，把归档表改回原名。此时新写入器必须已经关掉。

## 5. 明确不做

- 不收口港股日线、美股日线、申万日线、基金净值、财务三表和财务指标。
- 不改 ETF 列表、ETF 身份、`etf_daily` 16:35，也不启用 `event_etf`（生产仍是 `enabled=0`）。
- 不改 `a_eod_bundle` 的开关。生产当前行是 `active + enabled=0`（2026-10-01 19:35）。同日约 19:24 曾短暂 `enabled=1`，随后运维关掉。空库 seed 仍可能插入 `registered + enabled=0`。不要按 19:24 的库存再把它打开，也不要在本方案里再开一个写入器。
- 不启用 `event_a_stock_basic`（生产仍是 `enabled=0`），不改 `BUILTIN_CRON_TASKS`，不改 `FIN_DATA_MIRROR_CRON_ENABLED`。15:10/16:40/22:10 的钟点不动；星期从核对当时的 `1-5` 改为 `0-5` 见第 3.3.1 节。
- 不把 `FIN_DATA_READ_SOURCE` 设成 `canonical`。API 路径停主表写入用的是 `FIN_DATA_A_SHARE_API_CANONICAL_SINK`（默认关），不是这个进程级读源开关。
- 不在仓库或示例环境里把这三个变量写成 `market` 赋值。`quote/daily` 的代码默认仍是不设置 = mirror（生产进程环境已设成 `market`，回滚是删掉该变量或改成 `mirror`）。`daily-basic` 与 A 股 `adj-factor` 的代码默认是 `market`（2026-10-24），回滚是显式 `mirror`。红 K 的 `FIN_DATA_A_SHARE_RED_K_FILL_READ` 仍不接线。
- 不把 `get_or_fetch` 的 cache miss 改成只入队 repair。那仍是 Phase 3 的后续。默认 mirror 路径仍会补 mirror。`quote/daily` 的 `market` 模式不写库，但默认不打开。
- 不 `DELETE core_instruments`，不把日频里的缺席代码标成 quarantine。
- 不把 `market_daily_kline` 收成 A 股专用表，不按市场拆表，不在本方案里做分区。
- 不对生产补跑 Phase 1 的 `ADD COLUMN`。仓库 DDL 和幂等迁移只给空库或落后 warehouse；生产列已经在。
- 不重写本地化计划或产品主数据 runbook。Phase 2a 里 `a_eod_bundle` 的当前状态按第 6 节：先短暂启用，19:35 起 `enabled=0`。那份文档的 2026-09-03 验收记录保留。

## 6. 生产核对（2026-10-01，Asia/Shanghai）

只读库存，已完成。列、键差和作业数字来自约 19:24 的核对。`a_eod_bundle.enabled` 在约 19:35 改为 0，以 19:35 的当前行为准。云端变更不连生产库。下面的数字不外推到 basic / adj 的逐日键差，也不外推到未列出的交易日。

运维连接：有的环境把 CDB 主机名解析到 `198.18.0.1`，这个地址不可用。用已经解析出的公网 IP，或先修好 DNS。凭据仍是 `FIN_DATA_DB_PASSWORD`，主机、端口、用户、库名用现有约定。

### 6.1 列

三张主表都已有 `source`、`fetched_at`、`ingest_run_id`、`raw_hash`、`quality_status`。`market_daily_basic` 另已有 `close`、`turnover_rate_f`、`ps_ttm`、`dv_ttm`、`total_share`、`float_share`、`free_share`。Phase 1 的生产加列大体完成。仓库 phase1 DDL 与 `migrations/20261001_market_daily_lineage.sql` 已跟上这组可空列。空库走更新后的 phase1；只跑过旧 phase1 的库走这条幂等迁移。不要对生产再执行一遍。

### 6.2 最新库存日与个股键差

`mirror_a_daily` / `market_*` / `etf_daily` 的最大日期约 **2026-09-30**。

下表是 `mirror_a_daily` 对主表上市个股（SH/SZ/BJ）。`mirror_only` 是 mirror 有、主表个股没有的差额。

| 日 | mirror_a_daily | 主表上市个股（SH/SZ/BJ） | mirror_only |
| --- | ---: | ---: | ---: |
| 2026-09-30 | 5561 | 5561 | 0 |
| 2026-09-29 | 5559 | 5543 | 16 |
| 2026-09-24 | 5557 | 5543 | 14 |
| 2026-09-02 | 5547 | 5547 | 0 |

2026-09-30 当天，`market_daily_kline` 在个股之外还有 etf 约 1998 行、other 约 88 行。它是多资产汇。合计：`mirror_a_daily` 约 530896 行；`market_daily_kline` 约 2.6M 行（多资产）。

最近日可以对齐。2026-09-29 与 2026-09-24 的 mirror-only 缺口还在，所以「最新日相等」不能当成逐日收口。

### 6.3 定义与近期作业

| 定义 | 生产当前行 |
| --- | --- |
| `a_eod_bundle` | `active`，`enabled=0`，cron `5 21 * * 0-4`。约 19:24 曾是 `enabled=1`（行 updated 2026-09-03）；19:35:44 起 `enabled=0` |
| `event_a_stock_basic` | `registered`，`enabled=0` |
| `event_etf` | `registered`，`enabled=0` |

近期 `ops_jobs`：

- incremental 的 `daily_kline` 经常因未映射代码失败（北交所、科创等），`upserted=0`。2026-10-01 15:10 的失败名单包括 `001246.SZ` … `920298.BJ`。同日 16:40 为 done，`last_trade_date=2026-09-30`，upserted=5561。
- 2026-09-30 15:10 失败，原因是「A daily empty」。同日 21:05 `a_eod_bundle` 为 partial，`gap_count=36`。22:10 incremental 因未映射失败。23:30 backfill 失败。

`shadow_write_audit` 近 15 日，`a_daily` / `a_daily_basic` / `adj_factor` 只有 `PARTIAL`：46 / 45 / 50。信息类似「N rows could not be mapped/normalized」，不是缺列的 `FAILED`。

### 6.4 消费和入库还没收口

- 中间历史日仍有 mirror-only 缺口。核对当时 incremental 是未映射则整日作废；代码改完后已映射行会写入，缺口留在审计，任务仍失败。`a_eod_bundle` 曾在跑并且 partial，19:35 起 `enabled=0`。21:00 路径留下 `PARTIAL` 审计。
- 收口之前，持续维护得最完整、可供消费的 A 股个股日频库存仍是 `mirror_a_daily`，加上 basic / adj 的 mirror。行情接口默认 shadow。
- 目标事实源仍是收口之后 `market_*` 里的 A 股个股行。Phase 0 只说明最新日可以已经对齐，不能说明这条路径逐日可靠。

### 6.5 核对语句

下次重跑时仍用只读账号。列和键差以上面 19:24 的结果为对照。`a_eod_bundle` 的生产期望是 19:35 之后的 `active + enabled=0`，不是 19:24 的 `enabled=1`，也不是「因为 seed 默认是 0 所以生产应该是 0」这句旧话。当前的 0 是运维关掉之后的行。

```sql
-- 只读
SELECT TABLE_NAME, COLUMN_NAME
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('market_daily_kline','market_daily_basic','market_adj_factor')
  AND COLUMN_NAME IN (
    'source','fetched_at','ingest_run_id','raw_hash','quality_status',
    'close','turnover_rate_f','ps_ttm','dv_ttm','total_share','float_share','free_share'
  )
ORDER BY TABLE_NAME, COLUMN_NAME;

SELECT definition_key, cron_expr, activation_state, enabled, is_current
FROM ops_sync_definitions
WHERE definition_key IN ('a_eod_bundle','event_a_stock_basic','event_etf')
  AND is_current = 1;

SELECT source_key, status, COUNT(*) AS n
FROM shadow_write_audit
WHERE source_key IN ('a_daily','a_daily_basic','adj_factor')
  AND created_at >= UTC_TIMESTAMP() - INTERVAL 15 DAY
GROUP BY source_key, status;
```

`shadow_write_audit.created_at` 若列名不同，以 `SHOW COLUMNS` 为准，改成本表实际的时间列。不要为了核对去建列。

本轮没有另报进程里 `FIN_DATA_READ_SOURCE` 的覆盖值。文档口径仍是默认 `shadow`。21:00 的逐源 `canonical_status`、近 20 个开市日的新上市插入时刻，这次没有单独列出，不在这里补数。

## 后果

- 本文合并之后，调度表达式和开关与合并前相同。生产上 `a_eod_bundle` 当前 `enabled=0`。它在 19:24 到 19:35 之间开过，适配器仍是 mirror-first：2026-09-30 21:05 为 partial、`gap_count=36`。21:00 仍会把未映射行留成 `PARTIAL`，这次不改那条 cron 的成功口径。incremental 不再因为未映射丢掉整天已映射的行；任务在缺口还在时失败，不推进 `ALL` 水位。同一天 16:40 仍会再拉最近交易日，16:10 新插入的代码可以补上。
- Phase 0 的这次核对已完成。Phase 1 的仓库 DDL 已跟上，不是对生产补 `ADD COLUMN`。`a_eod_bundle` 当前关闭，不是收口写入器，也不要按 19:24 的 `enabled=1` 再打开。
- 收口之前，对外消费的完整 A 股个股日频库存仍是 `mirror_a_*`。选股和宽度继续读主表。主表最新日可以与 mirror 对齐，历史日和未映射缺口仍会使它不完整。第一件事实工作仍是让主表个股覆盖按日稳定对齐 mirror。历史日的定点回补、周一 incremental `0-5`、以及 21:00 只把 A 股非 ok canonical 标成 A 股告警，见第 3.3.1 节。按审计代码补写、个股健康检查、API 默认不写这三份主表，见第 3.3.2 节。`quote/daily` 可以按接口拨到主表投影，但默认关闭，见第 4 节 Phase 3 第一步。部署不会自动跑回补，也不会打开 `a_eod_bundle`，也不会把读开关设成 `market`。

## 相关文档

- [tushare-localization-plan.md](../tushare-localization-plan.md)：主表集合、mirror 最终成为只读视图、双写差异的 2026-09-03 快照。行数已过时，口径仍用。
- [tushare-phase2a-scheduler.md](../tushare-phase2a-scheduler.md)：`a_eod_bundle` 的定义、先停后开、5 日和 10 日门槛。2026-09-03 验收记录里的「未激活」不覆盖后来的短暂启用；2026-10-01 19:35 起生产当前行又是 `enabled=0`。
- [runbooks/a-share-product-master.md](../runbooks/a-share-product-master.md)：16:10 新股插入和「不要打开 `event_a_stock_basic`」。
- [runbooks/a-share-quote-daily-read-cutover.md](../runbooks/a-share-quote-daily-read-cutover.md)：Phase 3 第一步，只切换 `quote/daily` 的读源。默认关闭。
- [runbooks/product-master.md](../runbooks/product-master.md)：已启用的是港股/美股主数据，不是本方案的日频定义；crontab 星期口径也在那里。
- [sql/market_daily_kline_latest_coverage.sql](../sql/market_daily_kline_latest_coverage.sql)：多资产最新日，不是 A 股个股通过线。
