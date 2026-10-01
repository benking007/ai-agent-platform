# ADR 0003：港股 ETF 与指数进入产品主数据

- 状态：已接受（代码与迁移，2026-10-01）
- 范围：`hk_etf_basic`、`hk_index_basic`、`core_instruments` 里由此任务写入的 `market=HK` 行、同步定义 `event_hk_etf_index`
- 不做：连生产库执行、删除主数据行、改 A 股 `etf_basic` / `crawl_etf.py`、继续重建美股、按名称猜测类型

## 背景

ADR 0001 把港股 ETF / 指数留到单独一轮。生产上港股大约 2700 行，绝大多数是股票；ETF 和指数基本是空的。`etf_basic` 是 A 股 ETF 镜像（大约 1800 行），不能拿来装港股。

对照 Tushare 文档和本服务已经在用的客户端：

- `hk_basic`（doc 191）是港股列表。输出没有产品类型。`market` 是市场类别（主板 / 创业板），不是 ETF。
- `etf_basic`（doc 385）只覆盖沪深，`exchange` 只有 SH / SZ。
- `fund_basic`（doc 19）是境内公募。
- `index_basic`（doc 94）的市场是 MSCI / CSI / SSE / SZSE / CICC / SW / OTH，没有 HK。
- `index_global`（doc 211）是国际指数行情。文档代码表里和港股相关的只有 HSI、HKTECH、HKAH。它不返回全市场列表，也没有交易所和上市状态。

## 决定

1. 新建两张卫星表（`migrations/20261001_hk_etf_index.sql`）。不扩展 `etf_basic`，也不把跟踪指数、发布商写进 `core_instruments`。
2. `crawl/crawl_hk_etf_index.py` 对 `hk_basic` 拉 `list_status` L/D/P。先要扩展列（`classify` 等）。上游拒绝则退回文档列。
3. 类型只认封闭令牌，不看名称：
   - `classify` / `fund_type` / `etf_type` / `product_type` / `sec_type` / `market` 的整值是 ETF / ETN / ETP / HKETF → ETF
   - 整值是 INDEX / IDX / IND → 指数
   - 「主板」「创业板」、名称里的「ETF」「恒生」都忽略。恒生银行保持股票。盈富基金在没有令牌时不入库。
4. 合格 ETF 代码必须是 5 位数字，符号 `02800.HK`。6 位或带 `.SH` 的代码 `accepted=0`。主表里已经是 ETF/指数且结构损坏的行标 `quarantine`。
5. `hk_basic` 是港交所上市列表，本产品的港股 venue 只有 HKEX。由此端点收下的合格 ETF 写 `exchange=HKEX`，`exchange_source=hk_basic_endpoint`，名称和 L/D/P 齐就能 `active`。这和美股不同：`us_basic` 覆盖多个 venue，缺列不能写成 NASDAQ。
6. 指数探测 `index_basic(market=HK|HKEX|HI)`。`.SH` / `.SZ` 或市场 SSE/SZSE/CSI/SW/MSCI/CICC/OTH（且后缀不是 HK/HI）整行丢掉。整页都是 A 股则记 `filter_ignored`，不当成港股快照。
7. 指数 `exchange=HKEX` 只在上游 `market` 或 `exchange` 明确是 HKEX 时写入，这时可以 `active`。`market=HK` 或 `.HI` 只说明指数家族，venue 留空，`unclassified`。
8. HSI / HKTECH / HKAH 按 `index_global` 文档代码表做种子，`coverage=doc_seed`，`ingest_complete=0`。它们会插入主表，但是 `index + unclassified`，而且不能单独打开指数对账。
9. 对账分开做，而且只打过期、不删除：
   - ETF：拉全、见过显式类型、合格行 ≥ 30，才把不在快照里的港股 ETF 改成 `other + unclassified`
   - 指数：`index_basic` 探测完整且 `coverage=full_list` 的合格行 ≥ 8，才同样处理港股指数
   - 文档种子过不了 8 这条线
   - 港股股票（`00700.HK` 这类）不在权威集里就不动。已经被误标成股票的同一只 ETF，显式令牌对上之后改成 `etf`
   - 纯数字指数代码不覆盖已有股票行
10. 空的 `hk_basic` 不写镜像、也不改主表。不完整列表可以更新已经拉到的代码，但不对账缺失 ETF。
11. `event_hk_etf_index` 使用 `legacy_crawl`，命令在 `SOURCE_COMMANDS['hk_etf_index']`，现为 `crawl/crawl_hk_etf_index.py --hkex-list`。seed 对新行写入 `registered + enabled=0`，不放进 `BUILTIN_CRON_TASKS`，也不覆盖已启用的当前行。生产开关见 [`../runbooks/product-master.md`](../runbooks/product-master.md)。
12. 跑完不要把 `instrument_type` 清空再执行 `classify_instrument_types.py`。通用分类器仍会把没有类型的港股标成股票。
13. 港交所 List of Securities 另走封闭类别对照（ADR 0005）：`Exchange Traded Products` 下的 `Exchange Traded Funds` 与 `Leveraged and Inverse` 都是 `etf`。那条路径不从名称或代号段推断。本文件的 `hk_basic` 令牌规则只留给手工 `--backfill`。

## 后果

- 调度路径已改走港交所列表（ADR 0005），不再等 Tushare 的类型列。手工 `--backfill` 在没有显式令牌时仍可能是 ETF 0 行；指数只有 3 只文档种子，而且都是 `unclassified`。那是上游缺口，不是把股票改名成 ETF。
- 一旦扩展字段里出现成批 ETF 令牌，同一符号上原来的 `equity` 会被改成 `etf`。股票行本身没有令牌时保持不动。
- 日线宇宙仍用 `is_index=0`。本任务写入的指数带 `is_index=1`。ETF 保持 `is_index=0`，所以会进入港股日线宇宙；`quarantine` 继续被排除。

## 验证

```bash
cd services/fin_data
python3 -m pytest tests/test_hk_product_master.py tests/test_us_product_master.py \
  tests/test_phase2a_scheduler.py -q
```

不要对生产库执行迁移或采集。生产步骤在 `docs/runbooks/hk-etf-index.md`。
