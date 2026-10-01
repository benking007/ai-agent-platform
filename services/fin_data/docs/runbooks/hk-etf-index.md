# 港股 ETF 与指数：生产启用

2026-10-01 起，`event_hk_etf_index` 的命令是 `crawl/crawl_hk_etf_index.py --hkex-list`。它读港交所 List of Securities，不调用 Tushare。`Exchange Traded Funds` 和 `Leveraged and Inverse` 都写成 `etf`。表头不对、整表数据行少于 1000，或合格 ETF 为 0 时不写主表。合格行达到 30 才对账缺席的港股 ETF。已经被标成 `etf` 的代码，16:20 的 `hk_basic` 不会改回股票。

调度 seed 后仍是 `registered + enabled=0`，不在 `BUILTIN_CRON_TASKS`。指数探测没有放进这条命令；需要时手工跑 `python3 crawl/crawl_hk_etf_index.py --backfill`（要 `TUSHARE_TOKEN`）。美股 ETF 是另一条任务，见 `us-etf-listing.md`。一份列表失败不能降级另一个市场。

本 runbook 给运维在生产库执行。云端 agent 不连生产库，仓库里的测试只用 SQLite。

前置：`migrations/20261001_instrument_type_governance.sql` 已经在目标库执行过。本变更不删除 `core_instruments` 的行，也不改 A 股 `etf_basic`。

当前上游缺口（回补之前先读）：

- Tushare 没有港股 ETF 列表。`etf_basic` / `fund_basic` 都是境内基金，本任务不读。
- `hk_basic` 没有类型列。`market` 是主板 / 创业板。名称里的「ETF」「恒生」不会被当成类型。没有显式令牌时，ETF 镜像可以是 0 行。
- `index_basic` 文档没有 HK 市场。任务会探测 `HK` / `HKEX` / `HI`。探测失败或返回 A 股代码时，不当成港股全量。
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

## 3. 发布代码并注册任务

发布包含 `crawl/crawl_hk_etf_index.py` 和 `event_hk_etf_index` 的版本。进程启动时 `seed_sync_definitions()` 会插入定义，并保持：

- `activation_state=registered`
- `enabled=0`

不要往 `cron_tasks` 插 `hk_etf_index`。`BUILTIN_CRON_TASKS` 每次初始化都会按代码覆盖 `enabled`，而这条任务故意不在那张内置表里。

核对：

```sql
SELECT definition_key, version, cron_expr, activation_state, enabled, is_current
FROM ops_sync_definitions
WHERE definition_key='event_hk_etf_index';
```

应看到 `45 16 * * 0-4`（北京时间周一至周五 16:45，晚于 16:20 的 `hk_basic`）、`registered`、`enabled=0`、`is_current=1`。

## 4. 手工跑一轮，先不要启用调度

```bash
cd /path/to/services/fin_data
python3 crawl/crawl_hk_etf_index.py --hkex-list
```

这一步不需要 `TUSHARE_TOKEN`。它下载港交所 xlsx。成功时退出码 0，`ok=true`、`status=complete`、`deleted=0`。`etf_reconcile_applied=true` 才表示合格 ETF 不少于 30，缺席的港股 ETF 被打成 `other + unclassified`。`below_min_rows` 只更新拉到的代码。`header_mismatch`、`short_file`、`no_qualified_rows` 退出码非 0，主表应保持原样。

指数手工探测（不是上面的调度命令，主机上要有 `TUSHARE_TOKEN`）：

```bash
python3 crawl/crawl_hk_etf_index.py --backfill
```

成功时进程退出码 0，最后一行 JSON 里 `ok=true`、`status=complete`、`deleted=0`。

ETF 对账不一定会打开。下面几种结果都要先看 JSON，再决定要不要做第 5 步：

| 结果 | 含义 |
|---|---|
| 退出码 0，`etf_reconcile_blocked=no_explicit_type` | `hk_basic` 拉全了，但是没有任何 ETF/指数令牌。主表股票不动。指数侧通常只有 3 只文档种子，且是 `unclassified` |
| 退出码 0，`published_etf=true`，`etf_reconcile_applied=true` | 显式 ETF ≥ 30，并且列表完整。不在快照里的港股 ETF 会被打成 `other + unclassified`，行还在 |
| 退出码 0，`etf_reconcile_blocked=below_min_rows` | 看到了令牌，但合格 ETF 少于 30。只更新拉到的代码，不对账 |
| 退出码非 0，`status=incomplete` | L/D/P 有一次失败。不对账缺失 ETF |
| 退出码非 0，`status=empty` | `hk_basic` 空响应。镜像和主表都不应被改写 |
| `index_status=probe_rejected` 或 `index_probe_notes` 里有 `filter_ignored` | `index_basic` 没有港股市场，或把 A 股指数吐了回来。不要把这些行当成港股指数 |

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

- `00700.HK` 仍是 `equity` + `active`。本任务不改没有类型令牌的股票。
- 若上游把 `02800.HK` 标成 ETF：`instrument_type=etf`、`is_index=0`、`exchange=HKEX`、`governance_flag=active`。交易所来自 `hk_basic` 这条港交所列表，不是猜出来的第二个 venue。
- 若上游没有 ETF 令牌：`02800.HK` 保持原样，`hk_etf_basic` 里没有它。
- `HSI.HK` / `HKTECH.HK`：`instrument_type=index`、`is_index=1`、`exchange` 为空、`governance_flag=unclassified`。文档种子没有 venue，不能升 `active`。
- 只有 `index_basic` 明确给出 `market=HKEX`（或 `exchange=HKEX`）的指数才是 `active`。
- `a_share_etf` 与第 1 步相同。

行数核对：

```sql
SELECT COUNT(*) AS hk_rows FROM core_instruments WHERE market='HK';
```

这个数可以因为新代码插入而增加，不可以比第 1 步少。

## 5. 启用调度

只有第 4 步退出码为 0，并且抽查符合上一节的预期之后：

```sql
UPDATE ops_sync_definitions
SET activation_state='active', enabled=1
WHERE definition_key='event_hk_etf_index' AND is_current=1;
```

然后重载 fin-data 的单个 scheduler。下一窗口是北京时间周一至周五 16:45。

`no_explicit_type` 时也可以启用：任务会每天重试，一旦 Tushare 开始返回类型令牌就会写 ETF，但在合格行达到 30 之前不会把其它 ETF 打成过期。若希望先等上游有类型再启用，就保持 `enabled=0`。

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

## 7. 后续（P1，本轮不做）

- 等 `hk_basic` 或新的港股基金接口给出稳定类型列之后，再把 ETF 全量对账打开（合格行 ≥ 30 且 `published_etf=1`）。在那之前不要用名称回填去「补齐」镜像。
- `index_basic` 若正式支持 HK 市场，核对 `coverage=full_list` 且 `ingest_complete=1` 的行数。达到 8 之后，缺失指数才会变成 `unclassified`。文档种子仍然不要单独当全市场。
- 镜像与主表的例行差异（`hk_etf_basic.accepted=1` 对 `core_instruments`）留到这条上游稳定之后再做自动对账。本轮只在同一次 apply 里写主表。
