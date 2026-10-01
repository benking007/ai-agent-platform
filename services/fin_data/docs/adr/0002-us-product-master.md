# ADR 0002：用 Tushare us_basic 重建美股产品主数据

- 状态：已接受（代码与迁移，2026-10-01）
- 范围：`us_basic` 镜像、`core_instruments` 里 `market=US` 的行、同步定义 `event_us_basic`
- 不做：连生产库执行、删除主数据行、港股 ETF/指数入库、把 `etf_basic` 扩成美股卫星表

## 背景

ADR 0001 把结构正常的美股标成 `instrument_type=other`、`governance_flag=unclassified`，并明确本轮不重建。生产上大约 3.2 万行美股落在这一档：不少没有名称，交易所被写成笼统的 NASDAQ，还有纯数字代码被标成 US。

本地没有 `us_basic` 表。`scripts/fill_hk_us_basic.py` 能分页拉 Tushare，但只是往主表补空，而且会在没有 venue 时退回 `exchange_for_market('US')='NASDAQ'`。权威表仍然是 `core_instruments`，唯一键是 `symbol` 和 `(code, market)`。

## 决定

1. 新增 `us_basic`（`migrations/20261001_us_basic.sql`）。采集脚本 `crawl/crawl_us_basic.py` 从 `offset=0` 分页调用 `us_basic`，页大小 5000。同一页重复出现视为 offset 失效，快照标不完整。
2. 扩展字段 `exchange,list_status` 先试一次。上游拒绝则只用官方列重拉。不使用文档里的错拼入参 `list_stauts`，避免过滤条件把列表拆漏。
3. 主表符号是 `<code>.US`（`BRK.B` → `BRK.B.US`）。只 UPDATE/INSERT `market=US`。不改港股和 A 股。
4. 粗类只看上游 `classify`，不从名称猜测：
   - EQ / EQT / EQUITY / CS / ORD / STOCK / ADR / GDR / PF / PFD / PREF → `equity`（ADR、GDR、优先股仍算股票粗类）
   - ETF / ETN / ETP → `etf`，`is_index=0`
   - INDEX / IDX / IND → `index`，`is_index=1`
   - 空或无法识别 → `other`，行上记 `classify_gap`
5. `governance_flag=active` 必须同时满足：粗类是 equity/etf/index、中文名或英文名非空、`list_status` 为 L/D/P、venue 属于 NYSE / NASDAQ / AMEX / NYSEARCA / BATS / IEX。OTC 可以入库，但不升 active。
6. 没有上游 venue 时不写 NASDAQ。已经存在的 NYSE/AMEX/NYSEARCA/BATS/IEX 保留，并可作为 active 的 venue。值为 NASDAQ 且本行上游没给 venue 时，视为 ADR 0001 所说的旧默认，写成 NULL。
7. `list_status`：上游给了 L/D/P 就用，来源 `upstream`。否则有 `delist_date` 记 D，没有记 L，来源 `derived_delist`。P 无法从官方输出区分。
8. 纯数字代码（`600519`、`00700` 这类）不进入权威集。主表里已有的这类 US 行标 `quarantine`，并清掉笼统 NASDAQ。符号不是 `<code>.US` 但代码本身合格时，改符号；目标符号已被别的行占用则隔离，不覆盖那一行。
9. 只有分页完整（最后一页短于页大小）且合格权威行 ≥ 1000 时，才把不在快照中的合格美股改成 `other` + `unclassified`。没拉全或行数不够时，只更新拉到的行和数字代码，不对账过期。任何路径都不 DELETE。
10. 完整且达到门槛的批次把 `us_basic.ingest_complete=1`。其他批次的 `accepted` 和 `ingest_complete` 清零，避免旧镜像继续当权威。`--apply-only` 只重放已发布行。
11. 同步定义 `event_us_basic` 使用已有 `legacy_crawl`。命令在 `SOURCE_COMMANDS['us_basic']`。seed 对新行写入 `registered + enabled=0`，不放进 `BUILTIN_CRON_TASKS`（那个初始化会覆盖 `enabled`），也不覆盖已经打开的当前行。生产开关见 [`../runbooks/product-master.md`](../runbooks/product-master.md)。
12. `fill_hk_us_basic.py` 继续能补本轮拉到的美股，但 `ingest_complete=False`，所以不会把没拉到的标的打成过期，也不会再默认 NASDAQ。
13. 通用分类器 `classify_instrument` 对美股仍返回 `other + unclassified`，并且不覆盖已写入的粗类。重建之后不要把 `instrument_type` 置空再跑 `classify_instrument_types.py`，否则美股会退回未验收。

## 后果

- 官方 `us_basic` 在没有 exchange、没有 ETF/指数枚举时，绝大多数合格股票会变成 `equity + unclassified`，`exchange` 从笼统 NASDAQ 变成空。这是有意的：空 venue 不标 active。
- 日线、复权和美股财务加载在 `governance_flag` 列存在时跳过 quarantine。`unclassified` 仍留在这些宇宙里，避免任务启用前把尚未重建的美股从行情回补里拿掉。
- `dual_write` 本来就跳过 quarantine。数字代码隔离后不再被按 symbol 命中。

## 验证

```bash
cd services/fin_data
python3 -m pytest tests/test_us_product_master.py tests/test_instrument_type.py \
  tests/test_phase2a_scheduler.py tests/test_daily_kline_backfill.py \
  tests/test_adj_factor_backfill.py -q
```

不要对生产库执行迁移或采集。生产步骤在 `docs/runbooks/us-product-master.md`。

## 增补（2026-10-01）：venue 来源

官方 `us_basic` 仍然没有 exchange。能升 active 的补齐来源仍是 `us_daily_adj`：入参 `exchange=NAS|NYS|OTC`（查询键即证据，收成 NASDAQ/NYSE/OTC），加上输出列 `exchange`。`ARC` 收成 NYSEARCA。OTC 不升 active。同一代码落在两个交易所则丢弃。AMEX / BATS / IEX 没有文档短码，只有输出列命中既有别名才写入，否则继续留空。查不到的代码不写 NASDAQ，也不改成 quarantine。ETF 类型不在这条任务里决定，见 [`0005-hk-us-etf-listing-sources.md`](./0005-hk-us-etf-listing-sources.md)。`event_us_basic` 的 seed 对新行仍是 `enabled=0`；2026-10-01 起生产当前行是 `active + enabled=1`。细节见 [`0004-a-share-master-and-us-venue.md`](./0004-a-share-master-and-us-venue.md)。
