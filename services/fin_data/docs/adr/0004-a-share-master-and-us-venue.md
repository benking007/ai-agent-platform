# ADR 0004：A 股主数据日更、ETF 身份对齐、美股 venue 补齐

- 状态：已接受（代码，2026-10-01）
- 范围：`a_stock_basic`、`etf_basic` → `core_instruments` 的沪深京股票/ETF；`us_daily_adj` 的交易所入参 → `us_basic.exchange`
- 不做：删除主数据、把 `etf_basic` 的跟踪指数折进主表、发明 NASDAQ、把缺 venue 的美股打成 quarantine、从名称猜测港股 ETF。本变更的代码不打开 `event_us_basic`；生产后来的开关见 [`../runbooks/product-master.md`](../runbooks/product-master.md)

## 背景

2026-10-01 生产只读：

- 变更当时，每天在写主表的任务只有 `cron_tasks.hk_basic`（16:20，`crawl_hk_basic.py`，港股股票）。A 股日更随本 ADR 进内置 cron。
- 变更当时 `event_hk_basic` / `event_us_basic` / `event_hk_etf_index` / `event_etf` 已注册且 `enabled=0`。其后 `event_us_basic` 与两条 ETF 定义已在生产启用，见 [`../runbooks/product-master.md`](../runbooks/product-master.md)。`event_hk_basic` 与 `event_etf` 仍保持关闭。
- A 股股票的 Phase1 来源 `tushare_a_stock_basic.updated_at` 停在 2026-05-03，没有 `stock_basic` → `core_instruments` 的日更。
- `etf_daily` 在写 `etf_basic` / `etf_daily`。ADR 0001 把 `etf_basic` 定为卫星表。约 45 行只在卫星表、不在主表。分类脚本是一次性的。
- `us_basic` 官方输出没有 exchange。ADR 0002 因此不把缺 venue 的合格股票标成 active，也不把旧的笼统 NASDAQ 当成证据。

## 决定

1. **A 股股票**走和港股同一形状：新镜像 `a_stock_basic`（不写旧表 `tushare_a_stock_basic`），计划在 `plan_a_equity_master`。增量只拉 `list_status=L`，插入新上市、覆盖非空名称和状态。core-only 不降级。`--backfill` 拉齐 L+D+P 且上市行数 ≥ 4000 才把缺席股票标成 `unclassified`。`quarantine` 不动。ETF / 指数 / REIT 不参与。`industry` 留在镜像，不写 `industry_l1/l2/l3`。任何路径都不 DELETE。
2. A 股 venue 用 ts_code 后缀：`.SH→SSE`、`.SZ→SZSE`、`.BJ→BSE`。上游 `exchange` 只有和后缀一致时才视为确认。这不是美股那种默认值：沪深京代码本身就是交易所。
3. 日更进 `BUILTIN_CRON_TASKS['a_stock_basic']`，工作日 16:10（`10 16 * * 0-4`），`enabled=1`，命令不带 `--backfill`。`event_a_stock_basic` seed 后仍是 `registered + enabled=0`，避免和内置任务双跑。
4. **A 股 ETF**：`crawl_etf.py` 在刷新 `etf_basic` 之后调用 `plan_a_etf_master`。匹配的沪深京行 upsert 为 `instrument_type=etf`。上市且有名称 → `governance_flag=active`；明确退市/暂停 → `unclassified`；已是 `quarantine` 的不改标记。不写 `track_index` / `fund_type` / `unit`。不降级主表里多出来的 ETF。`--no-apply-master` 只写卫星表。调度仍是已有的工作日 16:35，不新开 cron。
5. **美股 venue**：`us_basic` 仍不发明交易所。补齐来源仍是 Tushare `us_daily_adj`。入参 `exchange` 文档只写 `NAS` / `NYS` / `OTC`（doc 338，路由与 `tushare-skills-coverage.md`）。查询键就是证据，收成 NASDAQ / NYSE / OTC。OTC 可入库，不升 active。同一代码出现在两个交易所则丢弃。`us_basic` 行上已经有的交易所优先，不被日线结果覆盖。`exchange_source` 仍只记 `us_basic` 或 `us_daily_adj`。
6. 输出列 `exchange` 是文档字段。能收成已知 venue 时以这一列为准，比查询键更细。只给 `trade_date` 的分页不传 `exchange`，没有输出列的行跳过。`us_adjfactor`（doc 402）样例里的 `ARC` 收成已有规范码 NYSEARCA。AMEX / BATS / IEX 没有文档短码，不作为查询键；行上的 `exchange` 命中既有别名才写入。认不出的短码记在 `unmapped_exchanges`，不写成 NASDAQ。没对上的代码保持空 venue、`unclassified`，不改成 quarantine。旧的笼统 NASDAQ 仍按 ADR 0002 清空。`venue.gaps` 只留下这一轮没有分到代码的 AMEX / NYSEARCA / BATS / IEX。
7. `event_us_basic` 继续不进 `BUILTIN_CRON_TASKS`。seed 对新行保持 `enabled=0`，不覆盖已启用的当前行。跑之前要先执行 `migrations/20261001_us_basic_exchange_source.sql`。venue 拉取失败不挡住 `us_basic` 入库，只是这一轮没有新 venue。生产开关见 [`../runbooks/product-master.md`](../runbooks/product-master.md)。

## 后果

- 部署含本变更的版本后，进程初始化会把 `a_stock_basic` 写成 enabled。16:10 之前要先有 `a_stock_basic` 表，否则当天任务失败，主表不应被空响应改写。
- 16:35 的 ETF 任务开始改主表身份。卫星列仍只在 `etf_basic`。
- 生产上 `event_us_basic` 已启用。缺 venue 的行继续是 unclassified，不因任务开着就改成 quarantine。NAS/NYS 能对上的行可以变成 active。NYSEARCA 只在输出列给出 `ARC`（或既有 ARCA 别名）时写入。AMEX / BATS / IEX 仍看输出列是否命中既有别名，文档里没有对应短码。

## 验证

```bash
cd services/fin_data
python3 -m pytest tests/test_a_share_equity_master.py tests/test_a_share_etf_master.py \
  tests/test_us_venue.py tests/test_us_product_master.py \
  tests/test_hk_equity_master.py tests/test_etf_hk_local.py \
  tests/test_phase2a_scheduler.py -q
```

不要对生产库执行迁移或采集。步骤在 `docs/runbooks/a-share-product-master.md` 和 `docs/runbooks/us-product-master.md`。

## 增补（2026-10-01）：四个未入参的 venue

生产跑完 PR #41 后，`venue.gaps` 固定是 `AMEX` / `NYSEARCA` / `BATS` / `IEX`，因为当时只把查询键当证据。核对公开文档（不连生产库）之后：

- `us_daily_adj` 入参 `exchange` 仍然只写 NAS/NYS/OTC。不把 AMEX、NYSEARCA、BATS、IEX、ARC 加进查询键。未写入枚举的过滤如果被上游忽略，可能整本回声，和 NAS/NYS 撞车后两边都丢。
- 同一接口输出有 `exchange`。`exchange` 不是必填入参，只给 `trade_date` 再分页是文档允许的拉法。这一趟失败时 `coverage.ALL.status=failed`，NAS/NYS/OTC 的结果保留，整次 `venue.status` 不因此变成 `failed`。
- `us_adjfactor` 样例的交易所短码是 NAS、NYS、OTC、ARC。ARC 与仓库里已有的 ARCA/ARCX 收成同一个 NYSEARCA。这不是新交易所。
- 样例和入参枚举都没有 AMEX、BATS、IEX。Google 常用池里把 ETF 写成 NYSEARCA 的名单不采用。
- 无过滤那一趟没翻到短页时，`venue.status=incomplete`。已经分到的代码照写，gaps 只代表这一轮看见的结果。

因此 NYSEARCA 在输出列出现 ARC（或 ARCA/ARCX/PCX/NYSEARCA）时可以写入并升 active。AMEX/BATS/IEX 继续是残余：只有行上 `exchange` 已经是这些别名时才出现，否则留在 `venue.gaps`。
