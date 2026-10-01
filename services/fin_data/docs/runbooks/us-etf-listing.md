# 美股 ETF 目录

现行开关和时刻见 [`product-master.md`](./product-master.md)。2026-10-01 验收后，生产上 `event_us_etf` 已是 `active + enabled=1`，cron `20 6 * * 1-5`（北京时间周二至周六 06:20）。本页是手工补跑。云端 agent 不连生产库，仓库里的测试只用 SQLite。

这条任务和 `event_us_basic` 分开。它不读 `us_daily_adj`，不把 `ARC` / `AMEX` 加进查询键，也不写 `us_basic.ingest_complete`。目录失败不能降级港股 ETF。

`ETF=Y` 且 `Test Issue=N` 才入库。Q/G/S 写成 NASDAQ，A/N/P/Z/V 写成 AMEX / NYSE / NYSEARCA / BATS / IEX。`F` / `M` 的 `exchange` 留空，`governance_flag=unclassified`。已有规范 venue（含 OTC）不被目录覆盖。OTC 不升 `active`。纯数字代码不进权威集。

`us_basic` 之后如果把同一只写成 EQ，类型仍保持 `etf`。

## 1. 建镜像表

```sql
SOURCE migrations/20261001_us_etf_basic.sql;
SHOW CREATE TABLE us_etf_basic;
```

确认没有 `DROP`，也没有对 `core_instruments` 或 `us_basic` 的 `DELETE`。

## 2. 发布代码并核对任务

`seed_sync_definitions()` 插入缺失的 `event_us_etf`。新行是 `20 6 * * 1-5`、`registered`、`enabled=0`。已经启用的当前行保持 `active + enabled=1`，seed 不改开关。不要往 `cron_tasks` 插 `us_etf`。

```sql
SELECT definition_key, cron_expr, activation_state, enabled, is_current
FROM ops_sync_definitions
WHERE definition_key='event_us_etf';
```

生产当前行应是 `active`、`enabled=1`、`is_current=1`。空库第一次 seed 才是 `enabled=0`。改过开关后重启 fin-data。

## 3. 手工补跑

```bash
cd /path/to/services/fin_data
python3 crawl/crawl_us_etf.py --backfill
```

成功时退出码 0，`ok=true`、`deleted=0`。两份文件都有 `File Creation Time` 且合格行不少于 4000 时，`reconcile_applied=true`，只把本镜像曾经收下、这次目录没有的美股 ETF 打成 `other + unclassified`。

`header_mismatch`、`no_qualified_rows`、`download_failed` 退出码非 0，主表不应被改写。缺结尾时间戳时可以更新拉到的代码，但 `reconcile_applied=false`。

抽查：`QQQ` 一类在纳斯达克文件里的代码，若主表还没有 venue，`exchange=NASDAQ`。`F` / `M` 的 `exchange` 仍是空。`AAPL` 这类 `ETF=N` 保持股票。`us_basic` 行数不变。

## 4. 开关

生产在 2026-10-01 验收后已经打开。空库在第 3 步抽查通过之后才执行：

```sql
UPDATE ops_sync_definitions
SET activation_state='active', enabled=1
WHERE definition_key='event_us_etf' AND is_current=1;
```

然后重启 fin-data。下一窗口是北京时间周二至周六 06:20。

回滚只关定义，不删数据：

```sql
UPDATE ops_sync_definitions
SET activation_state='registered', enabled=0
WHERE definition_key='event_us_etf';
```
