# 港股 ETF 与指数

现行开关和时刻见 [`product-master.md`](./product-master.md)。2026-10-01 验收后，生产上 `event_hk_etf_index` 已是 `active + enabled=1`，cron `45 16 * * 0-4`（北京时间周一至周五 16:45）。本页是手工补跑和失败时怎么看 JSON。

命令是 `crawl/crawl_hk_etf_index.py --hkex-list`。它读港交所 List of Securities，不调用 Tushare。`Exchange Traded Funds` 和 `Leveraged and Inverse` 都写成 `etf`。表头按单元格第一行匹配；`Spread Table` 带换行时第一行仍算这一列。只读模式里 `max_row` 小于 1000 且文件大于 200000 字节时，用普通模式重读，兜住损坏的 dimension。表头不对、整表数据行少于 1000，或合格 ETF 为 0 时不写主表。合格行达到 30 才对账缺席的港股 ETF。已经被标成 `etf` 的代码，16:20 的 `hk_basic` 不会改回股票。

这条任务不在 `BUILTIN_CRON_TASKS`。新库 seed 插入 `registered + enabled=0`；已经启用的当前行，重启不改回去。指数探测没有放进这条命令；需要时手工跑 `python3 crawl/crawl_hk_etf_index.py --backfill`（要 `TUSHARE_TOKEN`）。美股 ETF 是另一条任务，见 `us-etf-listing.md`。一份列表失败不能降级另一个市场。

本 runbook 给运维在生产库执行。云端 agent 不连生产库，仓库里的测试只用 SQLite。

前置：`migrations/20261001_instrument_type_governance.sql` 已经在目标库执行过。本变更不删除 `core_instruments` 的行，也不改 A 股 `etf_basic`。

和调度无关、仍然成立的缺口：

- Tushare 没有港股 ETF 列表。`etf_basic` / `fund_basic` 都是境内基金，本任务不读。类型来自港交所类别，不来自名称。
- `hk_basic` 没有类型列。`market` 是主板 / 创业板。名称里的「ETF」「恒生」不会被当成类型。`--hkex-list` 对得上 5 位代码时，只用它补中文名和上市日。
- `index_basic` 文档没有 HK 市场。手工 `--backfill` 会探测 `HK` / `HKEX` / `HI`。探测失败或返回 A 股代码时，不当成港股全量。
- `index_global` 文档代码表只有三只：`HSI` 恒生指数、`HKTECH` 恒生科技指数、`HKAH` 恒生 AH 股 H 指数。它们会进主表，但是 `instrument_type=index`、`governance_flag=unclassified`、`exchange` 为空。这三只不能打开全量对账。

## 1. 执行前点名

在生产库只读：

```sql
SELECT instrument_type, governance_flag, COUNT(*) AS n
FROM core_instruments
WHERE market='HK'
GROUP BY instrument_type, governance_flag
ORDER BY n DESC;

SELECT COUNT(*) AS hk_rows FROM core_instruments WHERE market='HK';

SELECT COUNT(*) AS hk_etf
FROM core_instruments
WHERE market='HK' AND instrument_type='etf';

SELECT COUNT(*) AS hk_index
FROM core_instruments
WHERE market='HK' AND instrument_type='index';

SELECT COUNT(*) AS a_share_etf FROM etf_basic;
```

记下 `hk_rows` 和 `a_share_etf`。启用后 `hk_rows` 不应下降。`a_share_etf` 应保持不变（本任务不写 `etf_basic`）。

## 2. 建镜像表

```sql
SOURCE migrations/20261001_hk_etf_index.sql;

SHOW CREATE TABLE hk_etf_basic;
SHOW CREATE TABLE hk_index_basic;
```

确认没有 `DROP`，也没有对 `core_instruments` 或 `etf_basic` 的 `DELETE`。

## 3. 发布代码并核对任务

发布包含 `crawl/crawl_hk_etf_index.py` 和 `event_hk_etf_index` 的版本。进程启动时 `seed_sync_definitions()` 会插入缺失的定义。新行是 `activation_state=registered`、`enabled=0`。已经是 `active + enabled=1` 的当前行保持原样，seed 只更新命令和 `params`。

不要往 `cron_tasks` 插 `hk_etf_index`。`BUILTIN_CRON_TASKS` 每次初始化都会按代码覆盖 `enabled`，而这条任务故意不在那张内置表里。

核对：

```sql
SELECT definition_key, version, cron_expr, activation_state, enabled, is_current
FROM ops_sync_definitions
WHERE definition_key='event_hk_etf_index';
```

生产当前行应是 `45 16 * * 0-4`（北京时间周一至周五 16:45，晚于 16:20 的 `hk_basic`）、`active`、`enabled=1`、`is_current=1`。空库上第一次 seed 才是 `registered`、`enabled=0`。看到 0 时先确认是不是还没做过验收 UPDATE，不要把生产上已经打开的行理解成应该关掉。

改过开关后重启 fin-data，让 scheduler 重新注册。启动日志里的 `active_sync_definitions=` 应包含这条。

## 4. 手工补跑

```bash
cd /path/to/services/fin_data
python3 crawl/crawl_hk_etf_index.py --hkex-list
```

这一步不需要 `TUSHARE_TOKEN`。它下载港交所 xlsx。成功时退出码 0，`ok=true`、`status=complete`、`deleted=0`、`index_reconcile_blocked=not_this_feed`。`published_etf=true` 且 `etf_reconcile_applied=true` 才表示合格 ETF 不少于 30，缺席的港股 ETF 被打成 `other + unclassified`。`below_min_rows` 只更新拉到的代码。`header_mismatch`、`short_file`、`no_qualified_rows`、`download_failed` 退出码非 0，主表应保持原样。

| `--hkex-list` 结果 | 含义 |
|---|---|
| 退出码 0，`published_etf=true`，`etf_reconcile_applied=true` | 合格 ETF ≥ 30。不在快照里的港股 ETF 被打成 `other + unclassified`，行还在 |
| 退出码 0，`etf_reconcile_blocked=below_min_rows` | 合格 ETF 少于 30。只更新拉到的代码，不对账 |
| 退出码非 0，`status=header_mismatch` | 表头缺列，或文件解析失败。不写主表 |
| 退出码非 0，`status=short_file` | 数据行少于 1000（含 dimension 重读之后仍不够）。不写主表 |
| 退出码非 0，`status=no_qualified_rows` | 表是完整的，但没有封闭类别里的 ETF。不写主表 |
| 退出码非 0，`status=download_failed` | 没下到 xlsx。不写主表 |

指数手工探测（不是上面的调度命令，主机上要有 `TUSHARE_TOKEN`）：

```bash
python3 crawl/crawl_hk_etf_index.py --backfill
```

这条走 Tushare，不读港交所 xlsx。成功时退出码 0，`ok=true`、`deleted=0`。没有显式类型令牌时 ETF 镜像可以是 0 行，主表股票不动。指数侧通常只有 3 只文档种子，且是 `unclassified`。`index_status=probe_rejected` 或 `index_probe_notes` 里有 `filter_ignored` 时，不要把返回的 A 股指数当成港股指数。`status=incomplete` 表示 L/D/P 有一次失败，不对账。`status=empty` 表示 `hk_basic` 空响应，不应改写镜像和主表。

抽查：

```sql
SELECT COUNT(*) AS mirrored_etf,
       SUM(accepted=1 AND ingest_complete=1) AS published_etf
FROM hk_etf_basic;

SELECT symbol, source_api, coverage, ingest_complete, exchange, classify_gap
FROM hk_index_basic
ORDER BY symbol;

SELECT symbol, name, exchange, list_status, instrument_type, governance_flag, is_index
FROM core_instruments
WHERE symbol IN ('00700.HK','02800.HK','HSI.HK','HKTECH.HK','HSCEI.HK')
ORDER BY symbol;

SELECT COUNT(*) AS a_share_etf FROM etf_basic;
```

预期：

- `00700.HK` 仍是 `equity` + `active`。列表里的 Equity 类不进这张镜像。
- `--hkex-list` 成功时，`02800.HK` 应是 `instrument_type=etf`、`is_index=0`、`exchange=HKEX`、`governance_flag=active`。抽样里它的子类是 `Exchange Traded Funds`。交易所来自这份港交所列表，不是猜出来的第二个 venue。
- 只有手工 `--backfill`、而且 Tushare 没有类型令牌时，`02800.HK` 才会保持原样、`hk_etf_basic` 里没有它。调度路径不靠这个令牌。
- `HSI.HK` / `HKTECH.HK`：`instrument_type=index`、`is_index=1`、`exchange` 为空、`governance_flag=unclassified`。文档种子没有 venue，不能升 `active`。`--hkex-list` 不改指数。
- 只有 `index_basic` 明确给出 `market=HKEX`（或 `exchange=HKEX`）的指数才是 `active`。
- `a_share_etf` 与第 1 步相同。

行数核对：

```sql
SELECT COUNT(*) AS hk_rows FROM core_instruments WHERE market='HK';
```

这个数可以因为新代码插入而增加，不可以比第 1 步少。

## 5. 开关

生产在 2026-10-01 验收后已经是 `active + enabled=1`。空库或曾经回滚过的库，在第 4 步 `--hkex-list` 退出码为 0、抽查符合上一节之后，用下面的语句打开，然后重启 fin-data：

```sql
UPDATE ops_sync_definitions
SET activation_state='active', enabled=1
WHERE definition_key='event_hk_etf_index' AND is_current=1;
```

下一窗口是北京时间周一至周五 16:45。不要为了「等 Tushare 类型令牌」把生产上已经打开的行改回 0。调度读的是港交所列表；合格行不到 30 时任务自己不对账。

回滚只关定义，不删数据：

```sql
UPDATE ops_sync_definitions
SET activation_state='registered', enabled=0
WHERE definition_key='event_hk_etf_index';
```

镜像表和已经写上的 `governance_flag` 留着。不要为了回滚去 `DELETE core_instruments`。

## 6. 不要做的事

- 不要把港股行写进 `etf_basic`，也不要改 `crawl/crawl_etf.py` 的 A 股口径。
- 不要用名称规则把「恒生」「ETF」扫进主表。恒生银行不是指数。
- 不要在回补之后把港股 `instrument_type` 置空，再跑 `scripts/classify_instrument_types.py`。那条路径会把还没分类的港股标成股票，并且不会改写已经写成 `etf` / `index` 的行；置空则会把本轮结果冲掉。
- 不要给 `index_global` 种子补 `exchange=HKEX`。没有上游 venue 时保持 `unclassified`。

## 7. 还没收口

- ETF 对账已经在 `--hkex-list` 里：合格行 ≥ 30 且当次发布成功才降级缺席的港股 ETF。不要再用名称去补镜像。
- 指数全量对账仍关着。`index_basic` 若正式支持 HK 市场，核对 `coverage=full_list` 且 `ingest_complete=1` 的行数。达到 8 之后，缺失指数才会变成 `unclassified`。文档种子仍然不要单独当全市场。种子集合仍是 HSI / HKTECH / HKAH。
- 没有第二条独立的镜像对账任务。主表只在同一次 apply 里写。
