# 金属进口价差历史回填（CNH 口径）

执行日：2026-09-11。生产 MySQL `metal_import_spread`；只对 **成本/价差 NULL 且已有内外盘价** 的行做 UPDATE。
未 DROP/TRUNCATE/DELETE，未重写已有非 NULL 值，未 commit，未碰 myfund / gold_factors / timer。
前瞻采集仍只读腾讯 `cn_macro_monthly.usdcny`，缺行保持 NULL。

依据：`docs/fx_cny_cnh_report.md` 方案 A（CNH 回填 + 注记；重叠期偏差 ≤18bp，不改 250 日分位档）。

## 1. 回填前现状

表：`metal_import_spread`，主键 `(source, valuation_date, metal, benchmark)`。
窗口 2024-09-02—2026-09-10；公式与 `scripts/metals_store.py::import_cost` 一致：

```
1 troy oz = 31.1034768 g
银进口成本 = 外盘银价(USD/oz) × 汇率 × 1000 / 31.1034768 × 1.13 + 300
金进口成本 = 外盘金价(USD/oz) × 汇率 / 31.1034768 + 2
进口盈亏   = 内盘 − 进口成本
盈亏率     = 盈亏 / 进口成本 × 100
```

| 品种 | 总行 | 内盘非空 | 外盘非空 | `usdcny` 非空 | `cost` 非空 | `fx_pair` |
|---|---:|---:|---:|---:|---:|---|
| AG | 491 | 491 | 442 | 13 | 13 | 全部 `USDCNY` |
| AU | 491 | 491 | 408 | 13 | 12 | 全部 `USDCNY` |

AU 有 1 行（2026-09-04）已有腾讯 CNY、缺外盘，故 `cost` 仍为 NULL——本次不改。

NULL 汇率行的 `quality_flags`：`missing_usdcny`（825）或 `missing_foreign_price` + `missing_usdcny`（131）。
`fx_pair` 在缺汇率时仍写着占位 `USDCNY`（采集默认值），不是已填在岸真值。

## 2. 口径与分段

| 段 | 汇率 | 标注 | 写入路径 |
|---|---|---|---|
| **历史回填** | 离岸 `USDCNH.FXCM` `bid_close`，同日历日对齐 | `fx_pair=USDCNH`；`quality_flags` 去掉 `missing_usdcny`、加上 `cnh_proxy_for_cny` | `scripts/backfill_metal_import_spread_cnh.py` 只 UPDATE NULL 字段 |
| **前瞻日更** | 腾讯晨间 `USDCNY`（`cn_macro_monthly`） | `fx_pair=USDCNY` | `collect_metals.py` → `spread_rows`；**逻辑未改**，缺行仍 NULL，不用 CNH 顶替 |

汇率源：只读 `gold_factors/data/raw/usdcnh.csv`（4418 行，2012-02-18—2026-09-10）。不写 gold_factors。
对齐：**同名义交易日**，不用 D−1。raw 在本窗口几乎无周五（105 个周五仅 1 个有报价），这些交易日保持 NULL。

列名仍为 `usdcny`（既有 schema）；是否代理以 `fx_pair` / `cnh_proxy_for_cny` 为准。
与银/金因子「不含税简单溢价」不是同一对象（本表含 13% 增值税 + 固定费）。

## 3. 回填统计

脚本：`scripts/backfill_metal_import_spread_cnh.py`。
WHERE：`usdcny/cost/profit/profit_rate` 全为 NULL，且 `foreign_usd_oz`、`domestic_price` 非空。
SET 用 `IF(col IS NULL, %s, col)` 双保险；`observed_at` / `raw_hash` / 已有价量不改。

| 项目 | AG | AU |
|---|---:|---:|
| 缺汇率行 | 478 | 478 |
| 其中缺外盘（不补） | 49 | 82 |
| 有价但同日无 CNH（周五，保持 NULL） | 46 | 13 |
| **本次 UPDATE** | **383** | **383** |
| 回填后 `usdcny` 非空 | 396（13 CNY + 383 CNH） | 396（13 CNY + 383 CNH） |
| 回填后 `fx_pair=USDCNH` | 383 | 383 |
| 回填后仍缺汇率且有外盘 | 46 | 13 |

合计 **affected_rows=766**。未达到「银 ~478」是因为：49 行无 XAG、46 个周五无同日 CNH；有价且同日有 CNH 的历史行已全部补齐。

不补：缺外盘的 131 行（AG 49 + AU 82，AU 含已有 CNY 的 09-04）、周五无 CNH 的 59 行。

## 4. 抽验（与手工复算一致）

公式即 `import_cost`。CNH 取 raw `bid_close`。以下 5 日 × 金银均 `ok`。

| 日期 | 品种 | 内盘 | 外盘 USD/oz | CNH | 成本（库 / 手算） | 盈亏（库） | `fx_pair` |
|---|---|---:|---:|---:|---|---:|---|
| 2024-09-02 | AG | 7223 | 28.029 | 7.11839 | 7548.67932579 / 7548.67932579 | −325.6793 | USDCNH |
| 2024-09-02 | AU | 570.82 | 2492.89 | 7.11839 | 572.52667653 / 572.52667653 | −1.7067 | USDCNH |
| 2025-03-03 | AG | 7890 | 31.955 | 7.25056 | 8717.43707006 / 8717.43707006 | −827.4371 | USDCNH |
| 2025-03-03 | AU | 672.40 | 2917.46 | 7.25056 | 682.09177603 / 682.09177603 | −9.6918 | USDCNH |
| 2025-06-16 | AG | 8858 | 37.106 | 7.18867 | 9990.85718393 / 9990.85718393 | −1132.8572 | USDCNH |
| 2025-06-16 | AU | 792.30 | 3388.18 | 7.18867 | 785.07991345 / 785.07991345 | +7.2201 | USDCNH |
| 2026-01-05 | AG | 18247 | 81.076 | 6.97913 | 20857.15959652 / 20857.15959652 | −2610.1596 | USDCNH |
| 2026-01-05 | AU | 995.00 | 4494.56 | 6.97913 | 1010.50842928 / 1010.50842928 | −15.5084 | USDCNH |
| 2026-08-20 | AG | 16361 | 68.813 | 6.71719 | 17092.97456807 / 17092.97456807 | −731.9746 | USDCNH |
| 2026-08-20 | AU | 972.94 | 4608.07 | 6.71719 | 997.17111615 / 997.17111615 | −24.2311 | USDCNH |

flags 均为 `["asynchronous_date_match", "cnh_proxy_for_cny"]`，无 `missing_usdcny`。
银例：`28.029 × 7.11839 × 1000 / 31.1034768 × 1.13 + 300 = 7548.6793`。

## 5. 幂等与未覆盖证据

1. **复跑** `scripts/backfill_metal_import_spread_cnh.py`：`planned_rows=0`，**`affected_rows=0`**；覆盖面与指纹不变（`7497da2375abb1299f67f5bbada04ae7f2b5b24aadc554706a47892ab0afbca3`）。
2. **已有非 NULL 行未被覆盖**：回填前 26 条有汇率行指纹 `b40d084240dc973aca57654408e5def9dc1e9f101756ceb02ac6b05926c962b8` 在回填后对同一主键集合仍相同；`overwritten_existing=[]`。
   - AG 2026-08-24：`usdcny=6.7205`，`fx_pair=USDCNY`，`raw_hash=20db7aa19606…`（回填前一致）。
   - AU 2026-09-10：`usdcny=6.7080`，`cost=933.85271558`，`fx_pair=USDCNY`，`raw_hash=d87d28736c72…`。
   - AU 2026-09-04：`usdcny=6.7178`，`cost=NULL`（缺外盘）仍在，未被 CNH 改写。
3. **周五缺口仍 NULL**：如 2025-04-11 / 2024-09-06 有外盘、无同日 CNH，保持 `missing_usdcny`。

## 6. 采集链（前瞻未改）

`collect_metals.Collector.load_cny` 仍只查 `cn_macro_monthly WHERE indicator='usdcny'`。
`spread_rows` 缺汇率仍写 NULL + `fx_pair=USDCNY` + `missing_usdcny`。单测 `test_spread_rows_null_when_fx_or_cny_missing`、`test_forward_spread_rows_still_null_without_tencent_cny` 通过。
仅加了注释，以及 API `field_notes` / `fx_pair` 字段说明历史代理（不改变写入逻辑）。

## 7. 文件路径

| 项 | 路径 |
|---|---|
| 本报告 | `services/fin_data/docs/metals_spread_cnh_backfill_report.md` |
| 口径测算 | `services/fin_data/docs/fx_cny_cnh_report.md` |
| 回填脚本 | `services/fin_data/scripts/backfill_metal_import_spread_cnh.py` |
| 公式 / 补丁函数 | `services/fin_data/scripts/metals_store.py`（`import_cost` / `spread_cnh_patch`） |
| 前瞻采集 | `services/fin_data/scripts/collect_metals.py`（只加注释） |
| 离线测试 | `services/fin_data/scripts/test_metals_cnh_backfill.py` |
| CNH raw（只读） | `services/fin_data/gold_factors/data/raw/usdcnh.csv` |
