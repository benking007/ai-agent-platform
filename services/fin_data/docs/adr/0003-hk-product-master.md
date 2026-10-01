# ADR 0003：用 hk_basic 对齐港股产品主数据

- 状态：已接受（代码，2026-10-01）
- 范围：`hk_basic` → `core_instruments` 中 `market=HK` 的股票
- 不做：删除主数据、改 A 股 `etf_basic`、改美股 `us_basic`、为股票对账启用新调度、发明港股行业、在本文件里把 ETF 补进主表。港股 ETF 的来源是 [`0005-hk-us-etf-listing-sources.md`](./0005-hk-us-etf-listing-sources.md)，不从名称补

## 背景

2026-10-01 只读对账：`core_instruments` 港股 2789 行（股票 2786、指数 3、ETF 0），`hk_basic` 2793 行，对齐 2783。镜像多 10 个上市代码，主表多 3 个股票代码，约 31 个名称滞后（含 `(新)` / `(五百)` 这类后缀）。`list_status` 没有偏差。行业三列全空。

`crawl/crawl_hk_basic.py` 原先只写镜像。`scripts/fill_hk_us_basic.py` 用 `COALESCE` 补空，不会覆盖已经写错的名称。Tushare `hk_basic` 不传 `list_status` 时默认只返回上市（L），所以「全量不传参」并不是 L+D+P。

指数种子 `HSI` / `HKTECH` / `HKAH` 来自 `hk_index_basic`，不是 `hk_basic` 的缺口。这次只读时主表 ETF 还是 0；后来的港交所列表见 ADR 0005，股票对账仍然不写 ETF。

## 决定

1. 股票对账计划在 `core.hk_product_master.plan_hk_equity_master`。`plan_hk_master` 仍只处理港股 ETF / 指数（见 [`0003-hk-etf-index.md`](./0003-hk-etf-index.md)）。采集入口仍是 `crawl/crawl_hk_basic.py`。只 UPDATE / INSERT `market=HK` 的股票，SQL 与计划都不带 DELETE。
2. 上市且主表没有的代码插入为 `equity` + `active`（没有中英文名时为 `unclassified`）、`exchange=HKEX`、`currency=HKD`、`is_index=0`。退市或暂停但不在主表里的代码不新增。
3. 镜像非空时覆盖 `name`、`name_en`、`list_status`、`list_date`，以及镜像给出的 `delist_date`、`list_board`。空值不把主表写成 NULL。名称按 64 字截断后比较，后缀差异以镜像为准。
4. 指数种子、`instrument_type=index`、`is_index=1`、ETF 行不更新、不降级、不计入缺口。
5. 缺席政策：
   - 只覆盖了 L 的快照（每日增量、`--apply-only`、超时的补数脚本）：core-only 保留原 `governance_flag`，只出现在报告里。
   - 同一次 `--backfill` 确实拿到 L、D、P，且 L 行数 ≥ 2000：仍不在快照里的股票降为 `governance_flag=unclassified`。`quarantine` 保持不动。不改 `instrument_type`，以便还看得出它曾经是股票。
   - 快照里以 D 或 P 出现的代码是仍有效的上市记录，更新状态，不降级。
6. 不写 `industry_l1/l2/l3`。`hk_basic` 没有行业列；`industry_leaders` 的港股种子只是人工龙头池，不是全市场分类。
7. 不新增 cron，不把 `event_hk_basic` 设为 enabled。已有每日 16:20 的 `hk_basic` 命令不带 `--backfill`，因此只会做第 5 条的上市范围回写。降级只在手工 `--backfill` 发生。
8. `fill_hk_us_basic.py` 的港股分支改为同一计划，并且 `statuses_covered` 只有 L。美股分支不动。

## 后果

- 日线加载排除的是 `quarantine` 和 `is_index=1`，不是 `unclassified`。降级后的 core-only 仍会留在行情宇宙里，直到单独决定隔离。
- 每日任务不会把退市股票改成 D。退市状态要等 `--backfill` 把 D 写进镜像并匹配到主表。
- 部署后先跑 `--apply-only`，用当前镜像消化已知的 10 个插入和名称漂移；三个 core-only 保持原样，等 backfill 再判断。

## 验证

```bash
cd services/fin_data
python3 -m pytest tests/test_hk_product_master.py tests/test_etf_hk_local.py \
  tests/test_us_product_master.py tests/test_phase2a_scheduler.py -q
```

生产步骤见 [`../runbooks/hk-product-master.md`](../runbooks/hk-product-master.md)。
