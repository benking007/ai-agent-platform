# ADR 0006：A 股日频双写收口

- 状态：提议（仅文档，2026-10-01）。本变更不改调度、不改爬虫、不执行 DDL、不启用任何 definition。
- 范围：A 股个股日频三份数据：`daily` → `mirror_a_daily` / `market_daily_kline`，`daily_basic` → `mirror_a_daily_basic` / `market_daily_basic`，`adj_factor` 的 A 股行 → `mirror_adj_factor` / `market_adj_factor`。
- 不做：见第 5 节。港股、美股、ETF、申万、基金净值和财务都不在本文改写路径里。

目标事实源沿用 [Tushare 本地化计划](../tushare-localization-plan.md) 的主表结论，调度顺序沿用 [Phase 2a](../tushare-phase2a-scheduler.md) 第 4 节。本文只把这两份计划收成 A 股日频可以执行的阶段，不重写它们。产品主数据的 16:10 仍以 [A 股 runbook](../runbooks/a-share-product-master.md) 和 [总表](../runbooks/product-master.md) 为准。

## 1. 现在谁在写、谁在读

`market_daily_kline`、`market_adj_factor` 是多资产表。A / HK / US / ETF / 申万共用同一张物理表，用 `core_instruments` 区分。收口时的覆盖、停写、兼容视图都要加个股条件，不能按整表 `MAX(trade_date)` 或整表改名来做。个股条件用 `core.symbol_utils.listed_equity_sql`：粗类 `equity`（粗类为空才认细类 equity），排除 quarantine 和 `is_index=1`。`jobs/sync_integrity.py` 的期望集还要求 `list_status='L'`，并且 `list_date` / `delist_date` 包住该交易日。

### 1.1 两条日终写路径

| 入口 | 时刻（Asia/Shanghai） | 写入 | 未映射代码时 |
| --- | --- | --- | --- |
| `ops_incremental_daily_1510` / `_1640` / `_2210` | `10 15`、`40 16`、`10 22`，表达式 `1-5` | 只写 `market_daily_kline`、`market_daily_basic`、`market_adj_factor`。入队参数 `markets=["A"]`，默认带 `daily_basic` 和 `adj_factor` | 全天作废。`_map_recs` 把对不上 `core_instruments` 的代码放进 `failed`，`_a_day_batch` 在三张表 upsert 之前返回。任务抛错，游标留在本轮开始，该日不推进 |
| `data_mirror` 21:00 | `FIN_DATA_MIRROR_CRON_ENABLED` 默认 `1`，`day_of_week=mon-fri` | 先写 mirror，再在同一事务里调 canonical sink。默认源含 `a_daily`、`a_daily_basic`、`adj_factor`，以及本文不收口的 `hk_daily`、`sw_sector_daily` | mirror 按 `ts_code` 照写。sink 跳过未映射行并记 `shadow_write_audit` status=`PARTIAL`。缺列导致的 upsert 失败在 savepoint 内回滚，返回 `failed`，不向外抛。cron 把非 ok 记成 `mirror_ok:canonical_*`，刷新继续，下一日照跑 |

第三条写入在读路径上：`get_or_fetch` 发现 mirror 窗口有缺口时会调上游并 `_upsert_mirror`，同样是先 mirror 再 sink。单标的行情在 shadow 模式下因此也会写库。

`a_eod_bundle`（`5 21 * * 0-4`）和 `event_a_stock_basic` 在 Phase 2a 里是 `registered + enabled=0`。`a_eod_bundle` 的适配器是 `legacy_mirror_refresh`，内部还是 `pull_one_day_detailed`。它只把 `status` 以 `fail` 开头当成上游失败；`mirror_ok:canonical_failed` 不会挡住后续 integrity。当天若已被 incremental 写进 `market_*`，integrity 仍可能 PASS 并推进水位。所以这条定义现在不是“只写主表”的入口。打开它会和 21:00、15:10/16:40/22:10 叠成第三个 A 股写入器。

16:10 `cron_tasks.a_stock_basic`（`10 16 * * 0-4`，`enabled=1`）不写日频表。它把上市（L）新股插入 `a_stock_basic` 和 `core_instruments`。`event_a_stock_basic` 保持关闭，避免和它双跑。

仓库里 APScheduler `from_crontab` 的既有口径是 0=周一，因此 `1-5` 是周二至周六，`0-4` 是周一至周五（[product-master.md](../runbooks/product-master.md)）。按这个口径，周一没有 15:10/16:40/22:10，A 股日频只靠 21:00 的 sink；周六 incremental 会触发，是否有交易日要看日历。这是代码差异，生产以 `ops_jobs.created_at` 的星期分布核对，本 PR 不改表达式。

### 1.2 谁在读

| 消费者 | 实际读哪边 | 说明 |
| --- | --- | --- |
| `GET /api/v1/tushare/stock/quote/daily`、`/daily-basic`、`/quote/adj-factor` | 默认 mirror | 单 `ts_code`、不传 `trade_date` 时走 `get_or_fetch`。`FIN_DATA_READ_SOURCE` 默认 `shadow`：返回 mirror 行，并行探测 canonical。这个变量是进程级的，改成 `canonical` 会连带 HK/US 日线、财务、申万、ETF。只传 `trade_date` 的全市场查询不进 mirror，直接打上游 |
| 选股 `services/screen_executor.py` | `market_daily_kline`、`market_daily_basic`、`market_adj_factor` | 限定 `market IN ('SH','SZ','BJ')` 且非指数。基本面只用已有列 `pe_ttm`、`turnover_rate`、`volume_ratio` |
| 宽度 `aggregate_kline_breadth`、日线条数兜底 | `market_daily_kline` | `aggregate_daily_breadth` 先打带 `trade_date` 的上游 daily（该形态不进 mirror），失败再聚合本地日线 |
| 红 K `crawl_kline_stats.py` | 先 `market_daily_kline`，缺口用 `mirror_a_daily` | 15:30。当天还没有日线时用东财快照，不在本收口里改 |
| `quality_runner`、健康检查 | `market_daily_kline` | 健康检查把这张表标成「A股日线」。整表 `MAX(trade_date)` 可能是别的市场的日期 |

读切换的含义：选股和 K 线宽度已经站在主表上，它们要的是主表当天覆盖完整。行情接口还站在 mirror 上，要等主表列和键都盖住 mirror 再按接口切。

## 2. 目标事实源和读切换顺序

A 股个股日频的事实源是三张主表里、落在 `listed_equity_sql` 且 `list_status='L'` 的行：

| 数据集 | 事实源 | mirror 的终点 |
| --- | --- | --- |
| `a_daily` | `market_daily_kline` | 停写后，`mirror_a_daily` 可改成只读兼容视图 |
| `a_daily_basic` | `market_daily_basic` | 停写后，`mirror_a_daily_basic` 可改成只读兼容视图 |
| `adj_factor` 的 A 股行 | `market_adj_factor` 中的 A 股个股 | `mirror_adj_factor` 仍是 A/HK/US 共用物理表。本方案不改名、不替换成视图 |

主表继续接待港股、美股、ETF、申万的写入。A 股收口不给这些写入加市场过滤，也不把表拆开。

读的切换顺序：

1. 保持选股、K 线宽度、质量巡检读主表。它们不先改到 mirror。最新日覆盖达标之前，这些读者看到的是不完整主表，这是现状，不是切换。
2. 只切 `quote/daily`（`a_daily`）。OHLCV 列与 mirror 对齐，按该接口切到 canonical 投影。保持 `FIN_DATA_READ_SOURCE` 不变。
3. 红 K 的历史补洞改为只读主表。15:30 的东财快照逻辑不动。
4. 再切 `daily_basic` 行情。sink 要写的 `close`、`turnover_rate_f`、`ps_ttm`、`dv_ttm`、`total_share`、`float_share`、`free_share` 在仓库 DDL 里不存在；列落地并且有数之后，这个接口才能切。选股不依赖这些缺列。
5. `adj_factor` 只对 A 股个股走主表投影。HK/US 读者继续走现有路径。
6. `aggregate_daily_breadth` 的主路径改为聚合主表个股宇宙，不再先打上游全市场 daily。
7. 上述接口切到主表之后，cache miss 只提交 repair，不在 API 进程写 mirror 或主表。这是本地化计划里「API 不直接写业务表」在这三份数据上的落地，账户拆分仍按那份计划，不在本文展开。

## 3. 前置

下面四项都完成之前，不进入第 4 节的 Phase 4，也不启用 `a_eod_bundle`。

### 3.1 加列

仓库 DDL（`scripts/phase1_schema.sql`）里，三张主表没有 sink 的 lineage：`source`、`fetched_at`、`ingest_run_id`、`raw_hash`、`quality_status`。`market_daily_basic` 还缺上一节列出的 7 个业务列。sink 对这三份数据 `include_lineage=True`，upsert 会带上 lineage；缺列时整批 canonical 回滚，mirror 已提交。incremental 的 INSERT 列清单是 Phase 1 那几列，新列保持可空时，旧 INSERT 仍能写。

后续迁移只做 additive `ADD COLUMN`，可空，不回填历史 `source`，不 `DROP`，不改唯一键。历史行 lineage 为空，直到被一次成功的 sink 或专门回填盖上。业务列对账不把空 lineage 当成失败。生产是否已经在仓库外加过这些列，用第 6 节的 `information_schema` 核对，不以仓库 DDL 代替生产。

### 3.2 审计

`shadow_write_audit` 已是 sink 的跳行和失败记录。Phase 2 之前用它看 `a_daily`、`a_daily_basic`、`adj_factor` 的 `PARTIAL` / `FAILED`，不新造审计表。

成功条件要补在以后的代码里，本文只定口径：A 股这三份数据的 `canonical_status` 不是 `ok` 时，该次运行不得记成成功，也不得推进 `ALL` 水位。21:00 这条 cron 同时拉港股和申万，A 股 sink 失败只告警 A 股，不把整次 `run_daily_refresh` 打成失败。`mirror_ok:canonical_failed` 在 `a_eod_bundle` 里必须视为失败；改这个判断属于后续代码，启用定义之前做完。

### 3.3 覆盖 SQL

验收用 `scripts/check_sync_integrity.py` 对 `a_daily`、`a_daily_basic`、`adj_factor`、市场 `A` 的结果。手写 SQL 与它对齐，并且只用于只读。mirror 的日期是 `YYYYMMDD` 字符串，主表是 `DATE`。下面用日历日 `2026-09-02` 作占位，执行时换成 `core_trade_calendar` 上不晚于今天的最近开市日。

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

### 3.4 新上市

竞态来自时刻，不来自缺一张表：

1. 15:10 的 incremental 早于 16:10。当天日线里出现、主表里还没有的代码会让这一日三张表都不写。
2. 16:10 `a_stock_basic` 插入上市新股。16:40 只有在这批插入已提交、且代码确实在 L 清单里时才能写进主表。
3. 21:00 不论主表有没有这个代码，mirror 都有这一行。sink 跳过未映射行。cron 不因此失败。
4. 22:10 仍是全天作废。16:10 没插入的代码会再次挡住整日。
5. 若周一确实没有 incremental，则周一的主表完全取决于 21:00 的 sink。sink 因缺列失败时，mirror 有数、主表没有，要等到周二 15:10 才有机会补，而且一个仍未映射的代码会让周二也写不进去。

目标行为，留到 Phase 2 的代码，本 PR 不实现：

- 新股仍只由 16:10 `a_stock_basic` 插入 `core_instruments`。日频任务不凭一条 K 线造主数据，也不把缺席代码改成 quarantine。
- 未映射代码记入当次审计，已映射的行照常 upsert。一个新代码不再让整日作废，游标也不再为了这一个代码停在本轮开始。
- 该日任务在缺口还在时不得记成功、不得推进 `ALL` 水位。16:10 之后的 16:40 或 22:10 只补审计里的代码。
- 16:10 之后仍然对不上的代码留在审计里，等下一次主数据日更，不在日频任务里降级或删除。

## 4. 分阶段

阶段是以后可以改调度的顺序。本 PR 停在文档。每一阶段单独变更、单独验收。回滚时先停新写入，再恢复唯一的旧写入，不同时开着两条 A 股日终任务。

### Phase 0：只读基线

做第 6 节的查询，留下时间戳。不写库、不改任务、不重启。

- 退出：列差异、最近一个开市日的键差样本、`shadow_write_audit` 状态分布、incremental 失败原因、`a_eod_bundle` 与 `event_a_stock_basic` 的 `enabled` 有记录。
- 回滚：无数据变更。

### Phase 1：只加列

执行第 3.1 节的 additive DDL。15:10/16:40/22:10 和 21:00 的注册都保持原样。

- 退出：三张主表出现可空 lineage；`market_daily_basic` 出现 7 个业务列。之后一次 A 股 sink 的失败原因不再是未知列。incremental 的原 INSERT 仍成功。
- 回滚：列留着。不用 `DROP COLUMN` 当回滚。

### Phase 2：新股可跳过，双写还在

改 incremental 和 21:00 的失败口径，使它们符合第 3.2 和 3.4 节。调度表达式、`enabled`、`FIN_DATA_MIRROR_CRON_ENABLED` 不动。`a_eod_bundle` 仍关闭。

- 退出：演练一个尚未进入 `core_instruments` 的 A 股代码时，其余个股仍写入 `market_*`，该代码出现在 `shadow_write_audit`，任务不是成功。16:10 插入该代码之后，下一次已有时段把它补进主表。同一轮 21:00 的 `hk_daily`、`sw_sector_daily` 行数与改前同一交易日的量级一致。
- 回滚：回退这次代码。调度没动，无需恢复 cron。

### Phase 3：按第 2 节切换 A 股读

仍是双写。每切一个接口之前，该数据集连续 5 个开市日 shadow 对账通过（键差和业务列 hash）。`FIN_DATA_READ_SOURCE` 保持默认 `shadow`，用接口自己的读源开关。

- 退出：`quote/daily`、红 K 补洞、`daily_basic`、A 股 `adj_factor`、宽度主路径都按第 2 节的顺序切完；这些路径的 cache miss 不再调用 `_upsert_mirror`。选股仍读主表，结果与切换前同一 `as_of` 的符号集合一致。
- 回滚：只把刚切的那个接口拨回 mirror。不恢复第二套日终任务。

### Phase 4：才允许动 A 股调度

前置是 Phase 1–3 的退出条件，外加适配器改动：A 股日终成功必须看到 `canonical_status=ok`，并且该次运行只 upsert 主表。现成的 `a_eod_bundle` 在这次改动落地之前保持 `enabled=0`。

顺序沿用 Phase 2a，范围收成 A 股三份数据：

1. 先停 A 股旧写入，再开新写入。21:00 不能用 `FIN_DATA_MIRROR_CRON_ENABLED=0` 整段关掉，那会停掉 `hk_daily` 和 `sw_sector_daily`。A 股的退出方式是从该 cron 的默认源里拿掉 `a_daily`、`a_daily_basic`、`adj_factor`，留下港股和申万。
2. 新的 A 股日终先连续 5 个开市日 PASS（run 成功且 `gap_count=0`，水位已推进），再拿掉 21:00 里的 A 股源。
3. 15:10 和 16:40 的全量式增量在逐日键集连续 10 个开市日 PASS、且 23:30 能抓住「job done 但几乎没写入」之后停用。22:10 改成按缺口修复，不再做第三次全市场拉取。这两条都是 Phase 2a 已写明的门槛。
4. `event_a_stock_basic` 继续关闭。16:10 内置任务仍是主数据日更。

- 退出：每个 A 股开市日只有一个日终写入器，目标只是三张主表里的 A 股个股行。`ops_sync_runs` 里该定义连续 5 个开市日 `success` 且 `gap_count=0`。港股 21:00、申万 21:00、16:10 `a_stock_basic` 仍在跑。
- 回滚：先把新定义设回 `enabled=0`，再只恢复一个旧入口（21:00 的 A 股三源，或 15:10/16:40/22:10 里的一条）。恢复之前确认另一个入口已经停。

### Phase 5：两张 A 股 mirror 退成视图

只处理 `mirror_a_daily` 和 `mirror_a_daily_basic`。停写之后改名为 `archive_mirror_<name>_<YYYYMMDD>`，建同名、不可更新的视图，从主表经 `core_instruments.symbol` 投影，日期格式化成 `YYYYMMDD`。观察至少 30 个自然日且不少于 20 个成功开市日。删除归档表需要单独确认。

`mirror_adj_factor` 留作物理表，直到港股和美股各自的收口方案接管它们的写入。

- 退出：库里没有对这两张旧物理表的 DML；视图下列名与现有行情接口一致；主表日检继续 PASS。
- 回滚：删掉视图，把归档表改回原名。此时新写入器必须已经关掉。

## 5. 明确不做

- 不收口港股日线、美股日线、申万日线、基金净值、财务三表和财务指标。
- 不改 ETF 列表、ETF 身份、`etf_daily` 16:35，也不启用 `event_etf`。
- 不启用 `a_eod_bundle`、`event_a_stock_basic`，不改 `BUILTIN_CRON_TASKS`，不改 `FIN_DATA_MIRROR_CRON_ENABLED`，不改 15:10/16:40/22:10 的表达式。
- 不把 `FIN_DATA_READ_SOURCE` 设成 `canonical`。
- 不 `DELETE core_instruments`，不把日频里的缺席代码标成 quarantine。
- 不把 `market_daily_kline` 收成 A 股专用表，不按市场拆表，不在本方案里做分区。
- 不重写本地化计划、Phase 2a 或产品主数据 runbook。

## 6. 生产只读核对

云端变更不连生产库。实施 Phase 0 的人用只读账号跑下面这些，跑完把时间写进实施记录。

1. 三张主表的 `information_schema.COLUMNS` 是否已经有 lineage，以及 `market_daily_basic` 是否已有那 7 个业务列。仓库 DDL 没有，生产可能加过。
2. 最近一个 SH/SZ 开市日：mirror 行数、主表个股行数、mirror 有而主表没有的 `ts_code` 样本。三份数据分开数。`adj_factor` 分开数 A 与非 A。
3. 近 10 次 `job_type='incremental'` 的 `ops_jobs`：失败文本是否是未映射代码，游标是否停在更早的交易日。`created_at` 的星期是否含周一。
4. `shadow_write_audit` 里 `source_key IN ('a_daily','a_daily_basic','adj_factor')` 近 10 个交易日的 status 分布，以及 `FAILED` 的 `error_message` 是缺列还是未映射。
5. API 进程里 `FIN_DATA_READ_SOURCE` 的实际值。默认是 `shadow`。
6. 21:00 日志里 A 股三源的 `canonical_status` 是 `ok`、`partial` 还是 `failed`。
7. 近 20 个开市日的新上市：同一天是否已在 `mirror_a_daily`，`core_instruments` 的插入是否晚于 16:10。
8. `ops_sync_definitions` 当前行：`a_eod_bundle`、`event_a_stock_basic` 应为 `registered` 且 `enabled=0`。核对语句的形状见 [product-master.md](../runbooks/product-master.md)。
9. `market_daily_kline` 按 `market`、`asset_type` 的最新日（用现成覆盖 SQL）。用来确认健康检查的整表最大值不是 A 股收口指标。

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
WHERE definition_key IN ('a_eod_bundle','event_a_stock_basic')
  AND is_current = 1;

SELECT source_key, status, COUNT(*) AS n
FROM shadow_write_audit
WHERE source_key IN ('a_daily','a_daily_basic','adj_factor')
  AND created_at >= UTC_TIMESTAMP() - INTERVAL 15 DAY
GROUP BY source_key, status;
```

`shadow_write_audit.created_at` 若列名不同，以 `SHOW COLUMNS` 为准，改成本表实际的时间列。不要为了核对去建列。

## 后果

- 本文合并之后，A 股日频的写入和开关与合并前相同。21:00 仍可能在 sink 失败时只留下 mirror。15:10 仍可能因为一只新股丢掉整天的主表写入。
- 后续 PR 按 Phase 0→5 走。跳过 Phase 1 去启用 `a_eod_bundle`，会在缺列未证实之前再增加一个 mirror-first 写入器。
- 选股和宽度在 Phase 2 之前继续读可能不完整的主表。这是当前行为，收口的第一件事实工作是让主表当天个股覆盖对齐 mirror，而不是把这些读者搬回 mirror。

## 相关文档

- [tushare-localization-plan.md](../tushare-localization-plan.md)：主表集合、mirror 最终成为只读视图、双写差异的 2026-09-03 快照。行数已过时，口径仍用。
- [tushare-phase2a-scheduler.md](../tushare-phase2a-scheduler.md)：`a_eod_bundle` 的定义、先停后开、5 日和 10 日门槛。
- [runbooks/a-share-product-master.md](../runbooks/a-share-product-master.md)：16:10 新股插入和「不要打开 `event_a_stock_basic`」。
- [runbooks/product-master.md](../runbooks/product-master.md)：已启用的是港股/美股主数据，不是本方案的日频定义；crontab 星期口径也在那里。
- [sql/market_daily_kline_latest_coverage.sql](../sql/market_daily_kline_latest_coverage.sql)：多资产最新日，不是 A 股个股通过线。
