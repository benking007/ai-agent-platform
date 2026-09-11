# 金属仓单历史加深（AG / AU）

执行日：2026-09-11。生产 MySQL；只对 `metal_warehouse_daily` 做 INSERT 补齐。
未改表结构，未 DROP/TRUNCATE/DELETE，未 commit，未碰 myfund / gold_factors / timer 日更链。

结论：**Tushare `fut_wsr` 对 AG、AU 均可回溯到 2014-05-19**（此前月份接口成功但 0 行，不造数）。
已把 2014-05-19—2024-08-30 的缺失行补入；2024-09-02 起既有行指纹未变；复跑 `inserted_rows=0`。

## 探测矩阵

接口：`fut_wsr`。对照：文档示例 ZN@20181113 有 22 行；库内已知日 AG/AU@20240902 有数。
原始记录：`docs/metals_warehouse_probe_phase1.json`、`docs/metals_warehouse_probe_phase2.json`。

### 指定交易日 × 品种（`exchange=SHFE`）

| 时点 | AG 成功 | AG 行数 | AU 成功 | AU 行数 |
|---|---|---:|---|---:|
| 2012-05-10 / 2012-06-15 | 是 | 0 | 是 | 0 |
| 2013-01-15 / 2013-06-12 / 2013-12-16 | 是 | 0 | 是 | 0 |
| 2014-01-02 / 2014-01-06 / 2014-03-03 | 是 | 0 | 是 | 0 |
| 2014-06-11 | 是 | 2 | 是 | 1 |
| 2016-06-15 | 是 | 2 | 是 | 1 |
| 2018-06-13 / 2018-11-13 | 是 | 2 | 是 | 1 |
| 2020-06-10 | 是 | 4 | 是 | 1 |
| 2022-06-15 | 是 | 5 | 是 | 1 |
| 2024-09-02（对照） | 是 | 5 | 是 | 1 |

去掉 `exchange` 的同日抽测行数与上表一致。`exchange=SHF`（错误代码）AG@20140611 成功但 0 行。
`symbol=ag` 小写与 `AG` 相同（2 行）。不传 symbol、只传 `exchange=SHFE`+交易日返回全品种 143 行，回填未用此口径。

### 周窗口 × 品种（`start_date/end_date` + SHFE）

| 窗口 | AG | AU |
|---|---|---|
| 2014-06-09—13 | 10 行 / 5 日 | 5 行 / 5 日 |
| 2016-06-13—17 | 10 行 / 5 日 | 5 行 / 5 日 |
| 2018-06-11—15 | 10 行 / 5 日 | 5 行 / 5 日 |
| 2020-06-08—12 | 20 行 / 5 日 | 5 行 / 5 日 |
| 2022-06-13—17 | 25 行 / 5 日 | 5 行 / 5 日 |

### 月窗口：寻找最早日

| 窗口 | AG | AU |
|---|---|---|
| 2012-01 / 2012-05 / 2012-06 | 0 | 0 |
| 2013-01 / 2013-06 / 2013-12 | 0 | 0 |
| 2014-01 / 2014-02 / 2014-03 / 2014-04 | 0 | 0 |
| 2014-05 | 20 行，首日 **2014-05-19** | 10 行，首日 **2014-05-19** |
| 2014-06 | 40 行 / 20 日 | 20 行 / 20 日 |

文档示例 ZN@20181113：成功 22 行，说明 token 对仓单历史深度本身开放；AG/AU 在 2014-05-19 之前是上游无数据，不是权限失败。

2014-06-11 样本字段：`vol`/`vol_chg` 为整数，`unit=千克`（入库规范化为 `kg`），仓库 AG=`中储吴淞`+`外运华东虹桥`，AU=`上期所交割库`。缺测未出现，未补 0。

## 回填统计

脚本：`scripts/backfill_metal_warehouse.py`（14 日窗口、`symbol+exchange=SHFE`、1000 行封顶二分；`insert_missing` 只 INSERT 缺失主键）。

| 项目 | AG | AU |
|---|---:|---:|
| 回填区间 | 2014-05-19—2024-08-30 | 同左 |
| 上游拉取行 | 7969 | 2506 |
| **INSERT 行** | **7969** | **2506** |
| 回填交易日 | 2506 | 2506 |
| 回填前（≥2024-09-02） | 2213 行 / 490 日 | 471 行 / 470 日 |
| 回填后全表 | 10182 行 / 2996 日 | 2977 行 / 2976 日 |
| 全表区间 | 2014-05-19—2026-09-10 | 同左 |

合计新插入 **10475** 行；表总量 **13159**（2684+10475）。空窗口 0。
与 2024-09-02 既有行的 `warehouse_id` / `raw_hash` / `quality_flags` 对齐后再写；`合计`/`总计` 标 `aggregate_do_not_sum_with_details`；AU 别名规则与日更一致（历史仅「上期所交割库」，未新增 `duplicate_alias`）。

上游真实 0 仓单保留为 0（深圳威豹 2020-05-22 起 13 日、中工美 2021-06 四日，共 17 行），不是缺测补 0。`quantity`/`change_qty`/`unit` 无 NULL；元数据 `source/observed_at/quality_flags/raw_hash` 缺失 0。

## 验证证据

1. **既有行不受影响**  
   `trade_date>=2024-09-02`：AG 仍 2213/490、AU 仍 471/470；`observed_at` 仍为 2026-09-11 06:34—06:47（原 phase2 回填时刻）。  
   行指纹 `5c0e396547b0756ece7c8061ff37aefa1bce36fafc49e18b24dd120f29e9340e` 回填前后相同。  
   抽验 2024-09-02：AG 五仓库 + AU 上期所交割库的 `quantity/change_qty/raw_hash/observed_at` 与回填前一致（例：外运华东虹桥 178484、`raw_hash=0de66178…`）。

2. **新区间抽验**  
   2014-05-19：AG 中储吴淞 121275 / 外运华东虹桥 111693；AU 上期所交割库 426 kg。  
   2020-06-10：与探测矩阵一致（AG 四仓库含「合计」不可加总标记；AU 1 行）。

3. **幂等复跑**  
   同一命令再跑：`fetched_rows=10475`，**`inserted_rows=0`**（AG/AU 均为 0）；既有指纹仍为 `5c0e3965…`。  
   日志：`logs/metals_warehouse_backfill_rerun.json`。

4. **审计**  
   `scripts/audit_metals_phase2.py --output docs/metals_warehouse_backfill_audit.json`  
   `metal_warehouse_daily=13159`；coverage AG 10182/2996、AU 2977/2976；`metadata_missing=0`。  
   不可加总：AG 合计 1423、总计 2（回填前合计 293，新增 1132）；AU 别名 1 行未增加。  
   `missing_warehouse_dates=22`，与 phase2 一致（期货日线 2024-09 起的上游空日，未补值）。  
   审计脚本为 `metal_import_spread` 补了 `valuation_date` 日期列（phase3 表，否则 GROUP BY `trade_date` 会 1054）；只读，不写该表。

5. **单测**  
   `scripts/test_metals_phase2.py` 16 项通过（含合计/NULL 纪律、`insert_missing` 跳过已有主键）。Ruff check 通过。

## 文件路径

| 路径 | 说明 |
|---|---|
| `scripts/backfill_metal_warehouse.py` | 幂等回填（仅 INSERT 缺失行） |
| `scripts/metals_store.py` | `build_warehouse_rows` / `insert_missing` |
| `scripts/collect_metals.py` | 日更仓单变换改为调用 `build_warehouse_rows`（行为对齐，未改 timer） |
| `scripts/test_metals_phase2.py` | 仓单变换与 insert_missing 回归 |
| `scripts/audit_metals_phase2.py` | spread 日期列兼容 |
| `docs/metals_warehouse_backfill_report.md` | 本报告 |
| `docs/metals_warehouse_backfill_audit.json` | 审计输出 |
| `docs/metals_warehouse_probe_phase1.json` | 探测矩阵原始 |
| `docs/metals_warehouse_probe_phase2.json` | 更早年份 / 参数变体 |
| `logs/metals_warehouse_backfill_20260911.json` | 首次回填统计 |
| `logs/metals_warehouse_backfill_rerun.json` | 复跑 `inserted_rows=0` |
