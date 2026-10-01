# ADR 0001：产品档案用 instrument_type 做粗类

- 状态：已接受（结构契约，2026-10-01）
- 范围：`core_instruments`。不包含美股重建，也不包含港股 ETF / 指数入库。

## 背景

产品档案的目标范围是 A / HK / US 的股票、ETF 和指数。`core_instruments` 已是权威主表，唯一键是 `symbol` 和 `(code, market)`。

对照代码和现有文档，当前事实是：

- `is_index=1` 只在申万指数（`market=SI`）写入。沪深京、港股、美股的指数位都是 0。
- `etf_basic` 是 A 股 ETF 镜像（`ts_code`、跟踪指数、类型、份额）。本地化计划记录它当时没有映射进 `core_instruments`。
- 港股基础数据在 `hk_basic`（含 `list_board`），主表里的港股以股票为主，ETF 和指数还没进档案。
- 美股行来自 `us_basic` / 历史迁移，交易所写入默认 NASDAQ，不能当成干净的全市场主数据。本地化计划把未验证的美股键标成隔离/重取，而不是直接删除。
- 代码已经在读 `asset_type`（EQUITY / ETF / LOF / REIT / SW_INDEX）和 `instrument_type='QUARANTINE'`，但仓库 DDL 没有这两列。

## 决定

1. 主表增加可空 `instrument_type`：`equity` / `etf` / `index` / `other`。NULL 表示未分类。列默认是 NULL，避免 `COALESCE(instrument_type, asset_type)` 用 `other` 盖住细类。
2. `asset_type` 继续表示细类。LOF 的粗类是 `etf`，REIT 的粗类是 `other`。
3. 增加 `governance_flag`：`active` / `unclassified` / `quarantine`。历史哨兵 `instrument_type='QUARANTINE'` 改记在这个标记上。quarantine 不删除行。
4. `list_board` 可空，只从 `hk_basic` 回填。不从代码前缀猜板块。
5. `etf_basic` 保持卫星表。`index_basic` 保持在线接口，不新建本地指数档案，也不把跟踪指数、发布商折进主表。
6. 交易所规范码是 SSE / SZSE / BSE / HKEX / NYSE / NASDAQ / AMEX / NYSEARCA。`normalize_exchange` 在美股缺 venue 时返回空。`exchange_for_market('US')='NASDAQ'` 只留给旧写入兜底。本轮不 UPDATE 存量 `exchange`。
7. 分类只处理 `instrument_type` 为空或 `QUARANTINE` 的行：
   - `etf_basic` 能按 symbol 对齐，或细类是 ETF/LOF → `etf`
   - `market=SI`、`is_index=1` 或细类 SW_INDEX/INDEX → `index`
   - 其余沪深京、港股 → `equity` + `active`
   - 结构正常的美股 → `other` + `unclassified`
   - 未知市场、空代码、代码含空格、美股 symbol 对不齐 → `quarantine`
8. 查找：`dual_write` 默认不解析 quarantine；调用方传入 `instrument_type` 时按家族过滤。canonical sink 细类命中优先，粗类按家族放行，因此 `instrument_type=index` 且 `asset_type=SW_INDEX` 的申万行仍能写入。

## 后果

- 选股和财务宇宙在列未补齐时仍走原来的 `asset_type='EQUITY'` 语句。列齐了之后，粗类 `equity` 计入，quarantine 排除。
- 日线回填继续用 `is_index=0`。只写 `instrument_type=index` 而不写 `is_index` 的新指数，仍会被当成股票去拉日线。
- 已写成 equity/etf/index/other 的行，重跑分类不会覆盖。要重算须先把 `instrument_type` 置回 NULL。
- 美股 `asset_type` 若已经是 EQUITY，分类不改细类，只补粗类 `other` 和 `unclassified`。

后续 0002–0005 已落地。现行任务见 [`../runbooks/product-master.md`](../runbooks/product-master.md)。下面两条是本 ADR 当时明确留给后续的范围，决策本身没有改。

## 下一步（本 ADR 不做）

1. **美股重建**。决策见 [`0002-us-product-master.md`](./0002-us-product-master.md)。用 Tushare `us_basic` 分页落入 `us_basic`，再回写 `core_instruments`。上游给出真实 venue 且类型可识别的行写成 `equity|etf|index` + `active`。缺 venue 或类型不明的保持 `unclassified`。数字代码和结构损坏标 `quarantine`。不删除。本 ADR 的通用分类器仍然不覆盖已经写好的粗类。`us_basic` 后来仍没有 ETF 枚举；美股 ETF 类型以 [`0005-hk-us-etf-listing-sources.md`](./0005-hk-us-etf-listing-sources.md) 的 `ETF=Y` 为准。
2. **港股 ETF 与指数入库**。决策见 [`0003-hk-etf-index.md`](./0003-hk-etf-index.md)。`etf_basic` 仍是 A 股卫星表。港股 ETF / 指数走 `hk_etf_basic` / `hk_index_basic`，再回写 `core_instruments`。`instrument_type` 与 `is_index` 一起写。卫星列不折进主表。
3. 上述两步都要单独迁移和验收，不能靠本文件的 best-effort UPDATE 完成。

A 股股票日更、A 股 ETF 身份对齐、美股 venue 补齐见 [`0004-a-share-master-and-us-venue.md`](./0004-a-share-master-and-us-venue.md)。

## 验证

```bash
cd services/fin_data
python3 -m pytest tests/test_symbol_utils.py tests/test_instrument_type.py \
  tests/test_canonical_sink.py -q
```

本机分类（不连生产）：

```bash
python3 scripts/classify_instrument_types.py --sqlite /tmp/instruments.db          # 只打印
python3 scripts/classify_instrument_types.py --sqlite /tmp/instruments.db --apply  # 行数不变
```

生产只执行 `migrations/20261001_instrument_type_governance.sql`（幂等 ALTER + 分类 UPDATE，无 DELETE）。执行前后对比 `COUNT(*)`，并抽查 `instrument_type` / `governance_flag` 分布。脚本默认拒绝非本机 MySQL。
