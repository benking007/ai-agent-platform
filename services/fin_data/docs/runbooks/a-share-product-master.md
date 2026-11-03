# A 股产品主数据：股票日更与 ETF 身份对齐

任务总表见 [`product-master.md`](./product-master.md)。本 runbook 给运维在生产库执行。云端 agent 不连生产库。本变更不删除 `core_instruments` 的行。

前置：`migrations/20261001_instrument_type_governance.sql` 已在目标库执行。

## 调度（部署后即生效的只有股票日更）

| 任务 | 时刻（北京，周一到周五） | 谁打开 | 行为 |
|---|---|---|---|
| `cron_tasks.a_stock_basic` | 16:10 `10 16 * * 0-4` | `BUILTIN_CRON_TASKS`，`enabled=1` | `crawl/crawl_a_stock_basic.py --refresh-statuses`，真实刷新 L/D/P。插入上市新股、更新已有名称和状态。不降级缺席 core-only |
| `event_a_stock_basic` | 同一时刻 | seed 后 `registered + enabled=0` | 不要打开。打开会和上面的内置任务双跑 |
| `cron_tasks.etf_daily` | 16:35，原任务 | 保持原 `enabled` | 刷新 `etf_basic` 后，把沪深京 ETF 身份 upsert 进主表。不降级缺席行 |
| `event_etf` | 16:35 | seed 后仍 `enabled=0` | 不要为了这次对齐单独打开 |

降级 A 股 core-only 只在手工 `--backfill`（L+D+P 且上市行数 ≥ 4000）发生。ETF 路径没有降级。

日更使用独立 `--refresh-statuses`，避免已转暂停/退市的本地旧 L 行和已有 P 行永远得不到上游更新。三个状态请求全部成功返回后才写镜像；仅实际返回的行更新 `cached_at`，缺席行不刷时间戳、不删除、不猜测状态。全空或没有可写有效行时退出码为 1，cron 不应记为成功。D/P 状态桶可以合法为空。

部署后若开盘啦报 `stock_master_stale`，在 fin-data 主机按既有生产环境加载流程执行一次：

```bash
python3 crawl/crawl_a_stock_basic.py --refresh-statuses
```

应返回 `ok=true`、`mode=refresh-statuses`、`statuses_covered=["L","D","P"]`、`written>0`、`reconcile_applied=false`、`reconcile_blocked=upsert_only`。相邻状态仍间隔 61 秒。裸 CLI 继续仅拉 L；`--refresh-statuses` 不与 `--backfill` 或 `--apply-only` 混用。没有真实上游返回的陈旧行仍需排查，禁止仅把 `cached_at` 改为当前时间来绕过门禁。

## 1. 建 A 股镜像表

在部署会启动 cron 的版本之前执行：

```sql
SOURCE migrations/20261001_a_stock_basic.sql;

SHOW CREATE TABLE a_stock_basic;
```

确认没有 `DROP`，也没有对 `core_instruments` 的 `DELETE`。旧表 `tushare_a_stock_basic` 继续原样，本任务不写它。

## 2. 部署后先对账一次（不访问 Tushare）

镜像还是空的时候，这条命令退出码 1，主表不应被改写：

```bash
cd /path/to/services/fin_data
python3 crawl/crawl_a_stock_basic.py --apply-only
```

有镜像之后，成功时退出码 0，JSON 里 `deleted=0`、`reconcile_applied=false`、`reconcile_blocked=not_complete_snapshot`。`master.core_only_symbols` 的 `action` 都是 `keep`。

只想刷新镜像、不动主表：

```bash
python3 crawl/crawl_a_stock_basic.py --no-apply-master
python3 crawl/crawl_etf.py --no-apply-master
```

## 3. 验收

```sql
SELECT COUNT(*) AS a_rows
FROM core_instruments
WHERE market IN ('SH','SZ','BJ');
-- 可以因新上市增加，不可以比部署前少。

SELECT eb.ts_code
FROM etf_basic eb
LEFT JOIN core_instruments ci ON ci.symbol = eb.ts_code
WHERE eb.ts_code LIKE '%.SH' OR eb.ts_code LIKE '%.SZ' OR eb.ts_code LIKE '%.BJ';
-- 16:35 任务成功后，上市 ETF 不应再只存在于 etf_basic。
-- 主表这些行 instrument_type=etf；status=L 且有名称时 governance_flag=active。

SELECT symbol, instrument_type, governance_flag
FROM core_instruments
WHERE market IN ('SH','SZ','BJ') AND instrument_type='etf'
LIMIT 20;
```

`etf_basic.track_index` / `fund_type` / `unit` 仍只在卫星表。主表行业三列不会被 `a_stock_basic.industry` 填上。

## 4. 可选：判断退市

```bash
python3 crawl/crawl_a_stock_basic.py --backfill
```

相邻状态默认间隔 61 秒。`statuses_covered` 应为 `["L","D","P"]`，`deleted=0`。

| 结果 | 含义 |
|---|---|
| 代码出现在 D 或 P | 更新已有行的 `list_status`。不在主表的退市/暂停代码不新增 |
| 仍不在 L+D+P 里，且 `reconcile_applied=true` | 股票行 `governance_flag=unclassified`。不删除，不改成 quarantine |
| `reconcile_blocked=below_min_rows` | 上市行少于 4000。不降级 |
| `fetched=0` | 上游空响应。不要把缺席行当成脏数据 |

ETF 退市只更新 `etf_basic` 里出现的那一行（`list_status=D`，`governance_flag=unclassified`）。没出现在 `etf_basic` 里的主表 ETF 保持原样。

## 5. 不要做的事

- 不要 `DELETE FROM core_instruments`。
- 不要把 `event_a_stock_basic` 或 `event_etf` 设成 `enabled=1` 来“补跑”。股票日更已经由内置 cron 承担；ETF 日更已经由 `etf_daily` 承担。
- 不要把 `a_stock_basic.industry` 写进 `industry_l1/l2/l3`。那一列不是三级行业。
- 不要用名称猜测港股 ETF。那不在本变更里。
