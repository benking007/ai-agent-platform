# 产品主数据：运维入口

权威表是 `core_instruments`。本页只回答现在谁在写、什么时候写、怎么核对开关。为什么这样定，看 ADR；某条任务怎么手工跑、怎么看失败 JSON，看对应 runbook。

只读入口：`GET /api/v1/instruments`、`GET /api/v1/instruments/{market}/{code}`。列表默认排除 `governance_flag=quarantine`，不默认 `active`。卫星按代码 LEFT JOIN `etf_basic` / `hk_basic` / `us_basic` / `hk_etf_basic` / `hk_index_basic`。`us_etf_basic` 是美股 ETF 镜像，不在这个 JOIN 里。

任何路径都不 `DELETE core_instruments`。缺席降级只打 `governance_flag`（以及约定的粗类），行还在。

## 2026-10-01 生产记录（Asia/Shanghai）

下面三行是验收之后的库内状态。进程约 18:04 重启后，调度按当时的 `active + enabled=1` 装上港股 ETF 与美股 ETF；`event_us_basic` 在此之前已经打开，同一次重启不会把它关回去。

| definition_key | cron_expr | activation_state | enabled |
| --- | --- | --- | --- |
| `event_us_basic` | `0 6 * * 1-5` | `active` | `1` |
| `event_us_etf` | `20 6 * * 1-5` | `active` | `1` |
| `event_hk_etf_index` | `45 16 * * 0-4` | `active` | `1` |

APScheduler 的 `0` 是周一。`1-5` 是周二至周六，`0-4` 是周一至周五。时区 `Asia/Shanghai`。

新库第一次 `seed_sync_definitions()` 插入的行仍是 `registered + enabled=0`。`ON DUPLICATE KEY UPDATE` 不改 `activation_state` 和 `enabled`。重启、重新 seed，都不会把上表三行打回 0，也不会把下面故意保持关闭的定义打开。

核对（以 `is_current=1` 为准，不要拿 seed 默认值代替这一行）：

```sql
SELECT definition_key, cron_expr, activation_state, enabled, is_current
FROM ops_sync_definitions
WHERE definition_key IN (
  'event_us_basic',
  'event_us_etf',
  'event_hk_etf_index',
  'event_a_stock_basic',
  'event_etf',
  'event_hk_basic'
)
  AND is_current=1
ORDER BY definition_key;
```

2026-11-10 起（D4）后三行也由同步定义调度：`event_a_stock_basic` 接替内置 `a_stock_basic`，`event_etf` 接替 `etf_daily`，`event_hk_basic` 接替 `hk_basic`，同一时刻、同一命令。切换由 `scripts/apply_task_decisions.py` 完成：先 `--phase disable` 停内置行，再 `--phase activate` 激活定义；内置行还开着或还有实例在跑时，激活会被拒绝。切换完成后六行都应是 `active`、`enabled=1`，对应的三条内置行是 `enabled=0`。部署步骤见 [`../deploy-collection-task-convergence-20261110.md`](../deploy-collection-task-convergence-20261110.md)。

改完开关之后要让进程重新注册。`start_scheduler()` 会先 seed（不覆盖开关），再按 `is_current=1 AND enabled=1 AND activation_state='active'` 注册。`cron.scheduler.reload_jobs()` 也会重注册这批定义。做法是重启 fin-data（`deploy.sh restart` 或 `systemctl restart fin-data`）。启动日志里有 `active_sync_definitions=`。不要往 `cron_tasks` 再插 `us_basic` / `us_etf` / `hk_etf_index`：这三条只由同步定义调度，再插一行就是双跑。seed 只补缺失的内置行，已有行的 `enabled` 从不改。

回滚只把对应定义改回 `registered + enabled=0`，然后同样重启。不删镜像，不删主表。D4 的三条回滚用 `apply_task_decisions.py --apply --phase rollback --record <activate 记录>`，再用 disable 记录恢复内置行，顺序不能反。

## 谁在写

| 家族 | 生产任务 | 北京时间 | 命令 | 镜像 | 缺席时 |
| --- | --- | --- | --- | --- | --- |
| A 股股票 | `event_a_stock_basic`（D4 前为 `cron_tasks.a_stock_basic`） | 工作日 16:10 | `crawl/crawl_a_stock_basic.py --refresh-statuses`（无 `--backfill`） | `a_stock_basic` | 日更真实刷新 L/D/P，不降级缺席行。手工 `--backfill` 拉齐 L+D+P 且上市行 ≥ 4000，才把缺席股票标成 `unclassified` |
| A 股 ETF | `event_etf`（D4 前为 `cron_tasks.etf_daily`） | 工作日 16:35 | `crawl/crawl_etf.py` | `etf_basic` / `etf_daily` | 身份 upsert 进主表。缺席 ETF 不降级。跟踪指数留在卫星表 |
| 港股股票 | `event_hk_basic`（D4 前为 `cron_tasks.hk_basic`） | 每天 16:20 | `crawl/crawl_hk_basic.py`（无 `--backfill`） | `hk_basic` | 日更不降级 core-only。不改 `instrument_type=etf` 的行。手工 `--backfill` 且上市行 ≥ 2000 才降级缺席股票 |
| 港股 ETF | `event_hk_etf_index` | 工作日 16:45 | `crawl/crawl_hk_etf_index.py --hkex-list` | `hk_etf_basic` | 合格 ETF ≥ 30 才把缺席的港股 ETF 标成 `other + unclassified`。表头不对、整表数据行少于 1000、合格行为 0：不写主表 |
| 港股指数 | 无调度 | 手工 | `crawl/crawl_hk_etf_index.py --backfill` | `hk_index_basic` | 要 `TUSHARE_TOKEN`。文档种子只有 HSI / HKTECH / HKAH，过不了 8 行全量对账 |
| 美股主数据 | `event_us_basic` | 周二至周六 06:00 | `crawl/crawl_us_basic.py --backfill` | `us_basic` | 分页完整且合格行 ≥ 1000 才把缺席的合格美股标成 `other + unclassified`。已经是 `etf` 的行不用 EQ 改回去，也不因没出现在 `us_basic` 而降级 |
| 美股 ETF | `event_us_etf` | 周二至周六 06:20 | `crawl/crawl_us_etf.py --backfill` | `us_etf_basic` | 只降级本镜像曾经 `accepted=1`、这次目录没有的美股 ETF。门槛 4000。不写 `us_basic.ingest_complete` |

10:00 的 `us_daily` 是行情，不是主数据。顺序是 06:00 主数据、06:20 ETF 目录、10:00 日线（上一美股交易日）。`us_daily` 在 2026-10-05 从 06:10 改到 10:00：06:10 连续三个交易日上游为空。空响应不推进水位，并按 1 小时间隔最多再试 3 次。港股是 16:20 股票、16:45 ETF。

代码：

| 做什么 | 路径 |
| --- | --- |
| 定义与 seed | `jobs/sync_definitions.py`（`event_us_basic` / `event_us_etf` / `event_hk_etf_index`） |
| 内置 cron | `cron/cron_store.py` 的 `SOURCE_COMMANDS`、`BUILTIN_CRON_TASKS` |
| 注册 | `cron/scheduler.py` 的 `_register_versioned_sync_cron` |
| 港股计划 | `core/hk_product_master.py` |
| 港交所列表 | `core/hkex_securities_list.py`、`crawl/crawl_hk_etf_index.py` |
| 美股计划 / venue | `core/us_product_master.py`、`crawl/crawl_us_basic.py` |
| 美股 ETF 目录 | `core/nasdaq_etf_catalog.py`、`crawl/crawl_us_etf.py` |
| A 股 | `core/a_share_master.py`、`crawl/crawl_a_stock_basic.py`、`crawl/crawl_etf.py` |

## 类型和 venue（执行时不要另定）

- 港股 ETF 只认港交所列表：`Category=Exchange Traded Products`，且 `Sub-Category` 为 `Exchange Traded Funds` 或 `Leveraged and Inverse`。两类都写成 `etf`。不看名称，不看代号段。同一代码原来是股票，类别对上之后改成 `etf`，16:20 的股票任务不会改回去。
- 表头用单元格第一行。`Spread Table` 后面若还有换行，第一行仍是列名。缺固定表头任一列是 `header_mismatch`。只读模式里 `max_row` 小于 1000 且文件大于 200000 字节时，用普通模式重读（dimension 损坏兜底）。重读后数据行仍少于 1000 才是 `short_file`。
- 美股类型：Nasdaq 目录 `ETF=Y` 且 `Test Issue=N` 优先于 `us_basic` 的 EQ。`F` / `M` 的 `exchange` 留空，`governance_flag=unclassified`。已有规范 venue（含 OTC）不被目录覆盖。OTC 不升 `active`。纯数字美股代码进 `quarantine`。缺 venue 的合格股票保持 `unclassified`，不改成 `quarantine`，也不填 NASDAQ。
- 美股 venue 的查询键只有 `us_daily_adj` 的 `NAS` / `NYS` / `OTC`。输出列 `ARC` / `ARCA` / `ARCX` / `PCX` / `NYSEARCA` 收成 `NYSEARCA`。不把 `ARC` 或 AMEX / BATS / IEX 加进查询键。

## 还没收口

- AMEX / BATS / IEX 没有公开文档短码。输出列命中既有别名才写，否则继续留在 `venue.gaps`。不要为了消掉 gaps 去改查询键，也不要用行情脚本里的硬编码 ETF 名单补 venue。
- 港股指数调度里没有全市场列表。种子仍是 HSI / HKTECH / HKAH，`index + unclassified`。`index_basic` 探测留在手工 `--backfill`，合格全量行数到 8 之前不对账指数。

## 文档怎么读

| 问题 | 文件 |
| --- | --- |
| 粗类和治理标记 | [`../adr/0001-product-master-instrument-type.md`](../adr/0001-product-master-instrument-type.md) |
| 美股重建、不发明 NASDAQ | [`../adr/0002-us-product-master.md`](../adr/0002-us-product-master.md) |
| 港股股票对账；ETF 不从名称来 | [`../adr/0003-hk-product-master.md`](../adr/0003-hk-product-master.md)、[`../adr/0003-hk-etf-index.md`](../adr/0003-hk-etf-index.md) |
| A 股日更、美股 venue、`ARC`→NYSEARCA | [`../adr/0004-a-share-master-and-us-venue.md`](../adr/0004-a-share-master-and-us-venue.md) |
| 港交所列表与 Nasdaq `ETF=Y` | [`../adr/0005-hk-us-etf-listing-sources.md`](../adr/0005-hk-us-etf-listing-sources.md) |
| 手工步骤 | [`a-share-product-master.md`](./a-share-product-master.md)、[`hk-product-master.md`](./hk-product-master.md)、[`hk-etf-index.md`](./hk-etf-index.md)、[`us-product-master.md`](./us-product-master.md)、[`us-etf-listing.md`](./us-etf-listing.md) |
