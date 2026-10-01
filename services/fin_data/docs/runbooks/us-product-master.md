# 美股产品主数据：生产启用

本 runbook 给运维在生产库执行。云端 agent 不连生产库，仓库里的测试只用 SQLite。

前置：`migrations/20261001_instrument_type_governance.sql` 已经在目标库执行过（`instrument_type`、`governance_flag` 存在）。本变更不删除 `core_instruments` 的行。

## 1. 执行前点名

在生产库只读：

```sql
SELECT COUNT(*) AS us_rows FROM core_instruments WHERE market='US';

SELECT governance_flag, instrument_type, COUNT(*) AS n
FROM core_instruments
WHERE market='US'
GROUP BY governance_flag, instrument_type
ORDER BY n DESC;

SELECT COUNT(*) AS digit_us
FROM core_instruments
WHERE market='US'
  AND code REGEXP '^[0-9]+$';

SELECT COUNT(*) AS blanket_nasdaq
FROM core_instruments
WHERE market='US' AND exchange='NASDAQ';
```

记下这三个数。启用后 `us_rows` 不应下降。`digit_us` 应变为 `governance_flag=quarantine`。没有上游 venue 的 NASDAQ 会被清空，所以 `blanket_nasdaq` 会下降，这是预期，不是误删。

## 2. 建镜像表

```sql
SOURCE migrations/20261001_us_basic.sql;
-- 或把该文件内容贴进已连上 fin-data 的客户端。可重复执行。

SHOW CREATE TABLE us_basic;
```

确认没有 `DROP`，也没有对 `core_instruments` 的 `DELETE`。

## 3. 发布代码并注册任务

发布包含 `crawl/crawl_us_basic.py` 和 `event_us_basic` 的版本。进程启动时 `seed_sync_definitions()` 会插入定义，并保持：

- `activation_state=registered`
- `enabled=0`

不要往 `cron_tasks` 插 `us_basic`。`BUILTIN_CRON_TASKS` 每次初始化都会按代码覆盖 `enabled`，而这条任务故意不在那张内置表里。

核对：

```sql
SELECT definition_key, version, cron_expr, activation_state, enabled, is_current
FROM ops_sync_definitions
WHERE definition_key='event_us_basic';
```

应看到 `0 6 * * 1-5`（北京时间周二至周六 06:00，早于 06:10 的 `us_daily`）、`registered`、`enabled=0`、`is_current=1`。

## 4. 手工跑一轮，先不要启用调度

在 fin-data 服务账号、生产环境变量已经注入的主机上：

```bash
cd /path/to/services/fin_data
python3 crawl/crawl_us_basic.py --backfill
```

成功时进程退出码 0，最后一行 JSON 里 `ok=true`、`status=complete`、`published=true`、`reconcile_applied=true`、`deleted=0`。

下面几种情况必须停下来，不要执行第 5 步：

| 结果 | 含义 |
|---|---|
| 退出码非 0，`status=incomplete` | 分页没翻到短页，或 offset 被忽略。主表只更新了拉到的代码，没有把其余美股打成过期 |
| `reconcile_blocked=below_min_rows` | 合格行少于 1000。默认拒绝全量对账 |
| `fetched=0` | 上游空响应。镜像和主表都不应被当成新快照 |

抽查：

```sql
SELECT COUNT(*) AS mirrored,
       SUM(accepted=1 AND ingest_complete=1) AS published
FROM us_basic;

SELECT symbol, name, exchange, list_status, instrument_type, governance_flag
FROM core_instruments
WHERE symbol IN ('AAPL.US','MSFT.US','BRK.B.US')
ORDER BY symbol;

SELECT governance_flag, COUNT(*) AS n
FROM core_instruments
WHERE market='US'
GROUP BY governance_flag;
```

`published` 应大于等于 1000。`AAPL.US` 这类有名称的普通股，在上游没给交易所时是 `instrument_type=equity`、`governance_flag=unclassified`、`exchange` 为空。只有上游明确给了 NYSE/NASDAQ/AMEX/NYSEARCA/BATS/IEX 才是 `active`。数字代码应为 `quarantine`。

行数核对：

```sql
SELECT COUNT(*) AS us_rows FROM core_instruments WHERE market='US';
```

这个数可以因为新代码插入而增加，不可以比第 1 步少。

## 5. 启用调度

确认第 4 步退出码为 0 之后：

```sql
UPDATE ops_sync_definitions
SET activation_state='active', enabled=1
WHERE definition_key='event_us_basic' AND is_current=1;
```

然后重载 fin-data 的单个 scheduler（现有进程的 APScheduler，不要再起一套）。下一窗口是北京时间周二至周六 06:00。

回滚只关定义，不删数据：

```sql
UPDATE ops_sync_definitions
SET activation_state='registered', enabled=0
WHERE definition_key='event_us_basic';
```

`us_basic` 和已经写上的 `governance_flag` 留着。不要为了回滚去 `DELETE core_instruments`。

## 6. 不要做的事

- 不要在重建之后把美股 `instrument_type` 置空，再跑 `scripts/classify_instrument_types.py` 或 `migrations/20261001_instrument_type_governance.sql` 里的分类 UPDATE。那条路径会把美股重新标成 `other + unclassified`。
- 不要用 `fill_hk_us_basic.py` 代替本任务做全量对账。它只补本轮拉到的行。
- 不要把 `exchange_for_market('US')` 的 NASDAQ 填回空 venue 的行。
