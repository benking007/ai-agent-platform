# fin_data `scripts/` 目录与命名统一方案

状态：提案（对应 `sync-review-findata.md` 的 P2-4）

盘点日期：2026-09-02

范围：`services/fin_data/scripts/` 下 52 个文件；不含 `__pycache__/`。
边界：本文只定义目标布局、命名、迁移映射与实施顺序，不移动、重命名、删除或执行任何脚本。

## 1. 目标与原则

1. 目录表达任务种类，文件名表达业务动作、数据层、数据集、市场和数据源；不再用历史阶段或临时处置方式代替业务语义。
2. `core_*`、`market_*` 是 canonical 契约层；`mirror_*` 仅表示缓存或 fallback；`legacy` 只允许出现在来源限定（如 `from_legacy`）或 `deprecated/` 中。
3. 日常增量、一次性回填、只读查询/导出、定向修复、DDL/schema 变更必须分开。一个脚本跨两类职责时先拆分，再迁移路径。
4. 目录迁移不改变数据真源。尤其不得因为改名把 `mirror_*` 暗示为 canonical，也不得把一次性全量下载包装成日常增量同步。
5. 所有新路径先更新调用方并经过影子验证，再移除旧入口；禁止只移动文件而遗漏 cron、systemd、文档、测试或脚本间 import。

## 2. 目录分类规范

目标根目录仍为 `services/fin_data/scripts/`，根目录不再放可执行任务；所有任务进入以下六类目录。

| 目录 | 唯一职责 | 允许的副作用 | 最低运行门槛 | 明确禁止 |
|---|---|---|---|---|
| `sync/` | 日常、可重复调度的有界增量同步 | 按明确目标层幂等 upsert；推进持久化 watermark/checkpoint | `--once`；数据集/市场/源/目标层显式；有界窗口；任务锁；统一 run 状态；失败非零退出 | 无界全历史下载；把 fallback/mirror 当 canonical；用 `backfill_` 表示日常任务 |
| `backfills/` | 有起止边界的一次性历史回填或一次性导入 | 经审批向显式目标表批量写入 | 默认 dry-run；`--apply`；`--start/--end` 或等价范围；持久 checkpoint；`--resume`；审批号；幂等键；结果对账 | 无 dry-run 直接写；无 checkpoint 长跑；注册为永久日常调度；静默推进 canonical 水位 |
| `query/` | 只读查询、诊断、校验和文件导出 | `query_*`/`check_*` 只写 stdout；`export_*` 仅写显式 `--output` 文件 | 数据库只读账号/只读事务；导出默认 stdout 或要求显式输出路径；输出覆盖需 `--force` | DDL、DML、推进水位、隐式写库；用 `query_*` 隐藏文件或数据库写入 |
| `repair/` | 针对已知缺口、重复、错误行、保留期或事故范围的数据修复 | 仅在批准范围内 UPDATE/DELETE/重算/归档；可生成备份 | 默认 dry-run；`--apply`；范围预览；checkpoint；备份/回滚说明；审批号；修复后校验 | 无范围全库修改；把定期同步放入 repair；混入独立 DDL（应拆到 `apply/`） |
| `apply/` | DDL、schema、索引和版本化结构变更 | 仅执行版本化 DDL及 schema 版本登记 | 默认 plan/dry-run；`--apply`；`--verify-only`；目标 host/database/schema/table 显式回显；审批号；fail-fast | 业务数据 seed/backfill/repair；吞掉 DDL 错误继续；用模糊 `apply_phaseN` 长期存在 |
| `deprecated/` | 已退役、待下线或仅供取证的旧入口 | 无；默认不可执行 | 文件头注明替代入口、退役原因、owner、进入日期和最早删除日期；旧入口在过渡期应明确失败或只转发并告警 | 被 cron/systemd/应用注册；继续写库；作为新文档示例 |

### 2.1 Backfill 的强制门槛

`backfills/` 中的脚本必须同时满足以下条件后才允许实施路径迁移并恢复执行：

- dry-run 必须走与 apply 相同的读取、范围解析和校验路径，但不得调用写入 sink。
- checkpoint 必须落在持久化介质，至少包含 dataset、market、source、target layer、planned window、last completed unit、参数 hash 和脚本版本；进程退出前才推进已完成单元。
- `--resume` 必须校验参数 hash，参数变化时不得复用旧 checkpoint。
- `--apply` 仍不足以授权生产执行；必须提供可审计的审批号（建议 `--approval-id`），并由 runner 校验目标环境和审批状态。
- 每批写入必须幂等，并在结束时输出 planned/read/validated/written/unchanged/rejected/failed 计数及 canonical/mirror 对账结果。

## 3. 命名规范

### 3.1 通用语法

```text
scripts/<category>/<verb>_<dataset>[_<market>][_<source>][_<scope>].<ext>
scripts/<category>/<verb>_<layer>_<dataset>[_<market>][_<source>][_<scope>].<ext>
```

- 全部使用小写 `snake_case`；市场使用 `a`、`hk`、`us`，数据源使用稳定名（如 `tushare`、`yahoo`、`google`、`xtick`）。
- `<layer>` 需要消除歧义时必须出现：canonical 使用 `core` 或 `market`，缓存/fallback 使用 `mirror`，旧表来源使用 `from_legacy`。
- `phase1/phase2/phase3` 只可出现在过渡说明中，不作为长期业务文件名。DDL 使用 `YYYYMMDD` 或正式 migration id 表示执行顺序。
- 日期只用于固定事故范围的 repair 或版本化 apply；日常 sync/backfill 不把“今天”“最近一年”写进文件名，范围由参数表达。
- Shell 包装器同样遵循目录和动词规则，且不得隐藏其调用的 Python 任务类型。

### 3.2 动词语义

| 动词 | 语义 | 数据库写入 | 文件写入 |
|---|---|---:|---:|
| `sync_` | 日常有界增量同步 | 允许，须幂等 | 仅状态/审计输出 |
| `backfill_` | 一次性历史窗口或一次性导入 | 允许，须默认 dry-run + checkpoint + 审批 | 允许 checkpoint/报告 |
| `query_` | 只读查询并输出 stdout | 禁止 | 禁止隐式写文件 |
| `check_` | 只读健康检查/一致性校验 | 禁止 | 仅显式报告 |
| `export_` | 只读来源并生成显式文件产物 | 禁止 | 允许，须 `--output`；覆盖须 `--force` |
| `repair_` | 已知范围的数据修复、清理、重算或归档 | 允许，须默认 dry-run + 审批 | 允许备份/报告 |
| `apply_` | 版本化 DDL/schema/index 变更 | 仅 DDL 与 migration ledger | 仅计划/验证报告 |

以下模糊前缀不再新增：`migrate_`、`merge_`、`fill_`、`init_`、`fix_`、`cleanup_`、`build_`、`retry_`、`archive_`。迁移时按真实副作用分别改成上述动词；例如一次性旧表搬数是 `backfill_*_from_legacy`，重复行清理是 `repair_*_duplicates`，建索引是 `apply_*_index`。

特别约束：

- `backfill_` 只表示一次性历史窗口，绝不用于日常补缺或周期任务；日常补缺进入 sync engine 的 repair queue。
- `apply_` 只表示 schema/DDL/index，不包含 seed、历史搬数、业务数据修正或缓存预热。
- `query_`/`check_` 不写数据库；需要写文件时必须改名为 `export_`，从文件回灌数据库必须归入 `backfills/`。

### 3.3 每个脚本的副作用声明

Python docstring 或 Shell 文件头必须提供同一组可审查字段：

```text
Kind: sync|backfill|query|export|check|repair|apply|deprecated
Reads: source/table/file list
Writes: target table/file list, or none
Target-Layer: core|market|mirror|legacy|none
Network: hosts/sources, or none
Default-Mode: read-only|dry-run|plan
Checkpoint: durable key/path, or n/a
Approval: required|n/a
Idempotency-Key: fields, or n/a
Owner: team/contact
```

目录、文件名前缀和声明三者不一致时，runner 必须拒绝执行。

## 4. 完整迁移映射

“人工确认”只表示未来实施路径迁移前是否需要 owner 决策或调用方确认；“否”不代表脚本已经满足新的运行门槛。所有生产 backfill/repair/apply 执行仍需审批。

一对多目标表示当前脚本混合职责，必须先拆分，不能原样复制两份。目标路径均相对 `services/fin_data/`。

| 现状路径 | 建议目标路径 | 分类 | 人工确认 | 依据/注意事项 |
|---|---|---|:---:|---|
| `scripts/apply_a_share_market.py` | `scripts/apply/apply_20260822_a_share_market_schema.py` | apply | 否 | 执行版本化 A 股市场 DDL |
| `scripts/apply_a_share_phase2.py` | `scripts/apply/apply_20260822_a_share_breadth_metrics_schema.py` | apply | 否 | 为 breadth 增加破净/低价股指标列，去掉长期 `phase2` 歧义 |
| `scripts/apply_ai_pick_feedback.py` | `scripts/apply/apply_20260822_ai_pick_feedback_schema.py` | apply | 否 | 纯 schema runner |
| `scripts/apply_bond_curve_credit.py` | `scripts/apply/apply_20260822_bond_curve_credit_schema.py` | apply | 否 | 建表/补列/注释属于 DDL |
| `scripts/apply_bond_curve_etf.py` | `scripts/apply/apply_20260821_bond_curve_etf_schema.py` | apply | 否 | 纯 schema runner |
| `scripts/apply_bond_snapshot.py` | `scripts/apply/apply_20260821_bond_snapshot_schema.py` | apply | 否 | 纯 schema runner |
| `scripts/apply_fund_market_snapshot.py` | `scripts/apply/apply_20260822_fund_market_snapshot_schema.py` | apply | 否 | 纯 schema runner |
| `scripts/apply_gold_cot.py` | `scripts/apply/apply_20260821_gold_cot_weekly_schema.py` | apply | 否 | 纯 schema runner |
| `scripts/apply_gold_pm.py` | `scripts/apply/apply_20260821_gold_pm_schema.py` | apply | 否 | 纯 schema runner |
| `scripts/apply_gold_pm_metrics.py` | `scripts/apply/apply_20260821_gold_pm_metrics_schema.py` | apply | 否 | 补列属于 DDL |
| `scripts/apply_macro_dashboard.py` | `scripts/apply/apply_20260822_macro_dashboard_schema.py` | apply | 否 | 纯 schema runner |
| `scripts/apply_phase2.py` | `scripts/apply/apply_fundamental_flow_schema.py`<br>`scripts/backfills/backfill_core_industry_classification.py` | apply + backfills | 是 | 当前同时建 schema/表并填充行业分类，必须拆分 |
| `scripts/apply_realtime_quote_cache.py` | `scripts/apply/apply_20260822_realtime_quote_cache_schema.py` | apply | 否 | 纯 schema runner；cache 不能暗示 canonical |
| `scripts/apply_xtick_high_freq.py` | `scripts/apply/apply_20260823_xtick_high_frequency_schema.py` | apply | 否 | 版本化 XTick DDL |
| `scripts/archive_bak_20260819.py` | `scripts/repair/repair_legacy_backup_tables_20260819.py` | repair | 是 | 会建副本、复制数据并 RENAME TABLE，不是普通归档工具 |
| `scripts/backfill_bond_credit.py` | `scripts/backfills/backfill_bond_credit_history.py` | backfills | 否 | 一次性历史窗口；迁移前补 dry-run/checkpoint/审批 |
| `scripts/backfill_bond_curve.py` | `scripts/backfills/backfill_bond_curve_history.py` | backfills | 否 | 一次性债券曲线/ETF 历史回填 |
| `scripts/backfill_cn_curve.py` | `scripts/backfills/backfill_bond_cn_curve_history.py` | backfills | 否 | 用业务域补足 `cn_curve` 的歧义 |
| `scripts/backfill_daily_kline.py` | `scripts/deprecated/backfill_daily_kline.py` | deprecated | 是 | 文件已声明停用且涉及 legacy `daily_kline`；替代路径需写入退役头 |
| `scripts/backfill_etf_hk.sh` | `scripts/backfills/backfill_etf_and_hk_instruments.sh` | backfills | 是 | 组合调用两个 crawler；需确认是否拆成两个独立 run/checkpoint |
| `scripts/backfill_etf_only.py` | `scripts/backfills/backfill_bond_etf_daily.py` | backfills | 否 | 一次性 `bond_etf_daily` 回填 |
| `scripts/backfill_gold_pm_metrics.py` | `scripts/backfills/backfill_gold_pm_metrics_history.py` | backfills | 否 | 一次性历史指标回填 |
| `scripts/backfill_hk_daily.py` | `scripts/backfills/backfill_mirror_hk_daily.py` | backfills | 否 | 当前目标是 mirror，文件名必须显式目标层 |
| `scripts/backfill_mirror.py` | `scripts/backfills/backfill_mirror_market_data.py` | backfills | 否 | 手工镜像历史回填；source 由参数限定 |
| `scripts/backfill_us_daily_google.py` | `scripts/sync/sync_mirror_us_daily_google_fallback.py` | sync | 是 | 当前被日常 cron 调用却每次下载一年；仅作为过渡 fallback，需确认最终 canonical sink |
| `scripts/build_economy_flow_year.py` | `scripts/query/export_economy_flow_year.py` | query/export | 否 | 读 API/文件并写年度 JSON；`export_` 显式文件副作用 |
| `scripts/check_all_conditions.py` | `scripts/query/check_realtime_conditions.py` | query/check | 否 | 只读健康检查 |
| `scripts/cleanup_flow_dragon_tiger_20260824.py` | `scripts/repair/repair_flow_dragon_tiger_20260824.py` | repair | 是 | 固定事故日期、备份后 DELETE；当前缺默认 dry-run/审批门槛 |
| `scripts/cleanup_tables.py` | `scripts/repair/repair_expired_table_rows.py` | repair | 是 | 周期性 retention DELETE/OPTIMIZE，且在应用 cron 注册表中有活跃调用方 |
| `scripts/ensure_flow_date_indexes.py` | `scripts/apply/apply_20260819_flow_date_indexes.py` | apply | 否 | 索引 DDL，必须归入 apply |
| `scripts/fill_hk_us_basic.py` | `scripts/backfills/backfill_core_instruments_hk_us.py` | backfills | 否 | 一次性填充 canonical `core_instruments` |
| `scripts/fix_kline_data.py` | `scripts/repair/repair_legacy_kline_gaps_20260410_20260421.py` | repair | 是 | 固定日期补数并重算统计，且读写 legacy/mirror 边界需先确认 |
| `scripts/fix_yp_topic_dups.py` | `scripts/repair/repair_yp_topic_duplicates.py`<br>`scripts/apply/apply_yp_topic_unique_index.py` | repair + apply | 是 | 当前同时 DELETE 重复/孤儿行和 DROP/CREATE INDEX，必须拆分 |
| `scripts/init_kline_stats.py` | `scripts/deprecated/init_kline_stats.py` | deprecated | 是 | 文件已声明历史入口，仍写 legacy `daily_kline`；文档引用需改到替代链路 |
| `scripts/init_yahoo_cdn.py` | `scripts/apply/apply_yahoo_cdn_cache_schema.py` | apply | 否 | 创建 cache 表，属于 schema 初始化 |
| `scripts/merge_daily_kline_to_market.py` | `scripts/backfills/backfill_market_daily_kline_from_legacy.py` | backfills | 是 | 一次性 legacy → canonical 合并；迁移前必须增加 durable checkpoint 与对账 |
| `scripts/migrate_phase1.py` | `scripts/apply/apply_core_market_base_schema.py`<br>`scripts/backfills/backfill_core_market_from_legacy.py` | apply + backfills | 是 | 同时执行 DDL、备份旧表、搬数和校验，必须拆分并去掉阶段名 |
| `scripts/migrate_phase2.py` | `scripts/backfills/backfill_fundamental_flow_from_legacy.py` | backfills | 是 | 主职责是旧表到 fundamental/flow 的一次性搬数；备份/建表前置需外置 |
| `scripts/migrate_phase3.py` | `scripts/apply/apply_text_ops_base_schema.py`<br>`scripts/backfills/backfill_text_ops_from_legacy.py` | apply + backfills | 是 | 同时建 text/ops schema 并迁移快讯/舆情，必须拆分 |
| `scripts/migrate_phase3_kline.py` | `scripts/apply/apply_market_kline_stats_schema.py`<br>`scripts/backfills/backfill_market_kline_stats_from_legacy.py` | apply + backfills | 是 | 同时建 market 统计表并迁移旧表，必须拆分 |
| `scripts/migrate_sqlite_to_mysql.py` | `scripts/backfills/backfill_mysql_from_sqlite.py`<br>`scripts/apply/apply_mysql_schema_for_sqlite_import.py` | backfills + apply | 是 | 当前数据复制期间会动态 ALTER ADD COLUMN；应先固定 DDL manifest，再搬数 |
| `scripts/phase1_schema.sql` | `scripts/deprecated/phase1_schema.sql` | deprecated | 是 | 与 `migrations/phase1_schema.sql` 字段定义实际不一致；先确定 canonical DDL，再隔离旧副本 |
| `scripts/query_jin10.py` | `scripts/query/query_jin10.py` | query | 否 | stdout 只读查询 |
| `scripts/query_tushare_finance.py` | `scripts/query/query_tushare_finance.py` | query | 否 | stdout 只读查询 |
| `scripts/query_xuangubao_pool.py` | `scripts/query/query_xuangubao_pool.py` | query | 否 | 数据库只读查询 |
| `scripts/query_yp_topic.py` | `scripts/query/query_yp_topic.py` | query | 否 | 数据库只读查询 |
| `scripts/red_k_pick.py` | `scripts/query/export_red_k_pick.py` | query/export | 是 | 读库后写 JSON，且在应用 cron 注册表中有活跃调用方 |
| `scripts/retry_us_daily_yahoo.py` | `scripts/repair/repair_mirror_us_daily_yahoo_gaps.py` | repair | 是 | 当前每 30 分钟运行且重复下载一年；应最终并入 US sync adapter 的 repair queue |
| `scripts/run_xtick_backfill_once.sh` | `scripts/backfills/backfill_xtick_minute_kline_20260821.sh` | backfills | 是 | 固定日期的 minute kline 回填；包装器还隐含环境、直连核验和调用路径 |
| `scripts/run_xtick_fundamental_backfill.sh` | `scripts/backfills/backfill_xtick_fundamentals_history.sh` | backfills | 是 | 近 365 天基本面回填包装器；需确认窗口、checkpoint、审批和调用方更新 |
| `scripts/sync_to_db.py` | `scripts/backfills/backfill_text_news_flash_from_json.py` | backfills | 否 | 文件 replay 到数据库，不是日常 sync；名称需显式 target dataset |
| `scripts/wait_health.sh` | `scripts/query/check_fin_data_health.sh` | query/check | 是 | 只读 readiness probe，但 `deploy.sh`/systemd `ExecStartPost` 直接引用旧路径 |

## 5. 已知实施风险

1. **活跃调用方断裂**：静态引用已确认 `cron/cron_store.py` 调用 `red_k_pick.py`、`cleanup_tables.py`，`deploy.sh` 调用 `wait_health.sh`；生产 root crontab 还调用 US Google/Yahoo 脚本。路径切换必须与调用方更新同批发布。
2. **混合职责被原样搬迁**：`apply_phase2.py`、`migrate_phase*.py`、`migrate_sqlite_to_mysql.py`、`fix_yp_topic_dups.py` 不能只换目录，必须先拆分 DDL 与 DML，否则新目录仍会说谎。
3. **DDL 双真源**：`scripts/phase1_schema.sql` 与 `migrations/phase1_schema.sql` 并非相同副本；字段长度、类型和时间列定义存在差异。未完成 schema diff、生产 introspection 和 owner 决策前不得删除或选定其一执行。
4. **canonical/mirror 误切换**：HK/US 脚本主要写 mirror。重命名只能暴露现状，不能顺带改变 sink；切到 `market_*` 必须另立数据迁移、质量和回滚方案。
5. **长任务不可恢复**：现有若干 backfill 只有“已存在则跳过”或进程内计数，不等价于可审计 checkpoint。先补门槛，再允许路径迁移后的执行。
6. **参数、import 与文档漂移**：脚本互相 import（例如 ETF backfill 复用 bond curve backfill），README/DEPLOY/KLINE_STATS/BOND_PM 等文档也引用旧路径。应以调用关系清单作为迁移验收项。
7. **文件输出路径漂移**：移动 `build_economy_flow_year.py`、`red_k_pick.py` 会改变基于 `__file__` 推导的项目根目录；实施时必须改用稳定配置/仓库根解析并验证输出位置。
8. **明文生产凭据**：两个 XTick Shell 包装器含硬编码数据库连接/认证信息并直接调用数据库 CLI。任何迁移前必须先从脚本移除凭据、改用受控运行时注入，并按安全流程确认是否需要轮换；迁移文档和日志不得复制凭据值。

## 6. 建议分阶段顺序

### 阶段 0：冻结契约与清单

- 批准本文目录、命名和副作用声明格式。
- 对 52 个入口建立 owner、调用方、最近执行时间和目标层清单；记录 root crontab、应用 cron、systemd、文档和脚本间 import。
- 先完成脚本内明文凭据清查、外置与必要的轮换，再处理含凭据包装器的路径。
- 给现有路径加迁移期，不移动文件。

### 阶段 1：先迁只读入口

- 建立 `query/`，优先迁移 `query_*`、`check_*`、`export_*`。
- 对文件导出任务固定 `--output` 行为，并验证 `__file__` 推导路径。
- 旧路径保留短期兼容 wrapper，输出弃用告警；调用方先切新路径。

### 阶段 2：收敛 DDL

- 建立 `apply/`，统一 migration id、plan/apply/verify 和 fail-fast。
- 先解决两份 `phase1_schema.sql` 的差异；DDL 只保留一个 canonical migration 真源。
- 拆分所有 DDL + DML 混合脚本；apply 阶段不搬业务数据。

### 阶段 3：修复与回填加安全门槛

- 建立 `repair/`、`backfills/`，先实现默认 dry-run、持久 checkpoint、resume 参数校验、审批号和批次对账。
- 按“固定事故 repair → 小数据集 backfill → 跨库/大表 backfill”顺序迁移。
- legacy → canonical 搬数先在隔离库验证行数、唯一键、freshness 和 parity，再安排生产窗口。

### 阶段 4：切换活跃 sync 与调度

- 将当前日常 Google/Yahoo 行为先显式标成 mirror/fallback，再合并进统一 US sync/repair queue。
- 对每个活跃任务采用新旧入口影子对比；同一业务只允许一个写入者，避免双调度。
- 原子更新 cron/systemd/应用注册表、监控和 runbook，观察至少一个完整调度周期。

### 阶段 5：隔离 deprecated 并最终下线

- 确认无调用、无最近执行、替代链路质量通过后，移入 `deprecated/`。
- 保留 owner、替代入口、进入日期和删除候选日期；观察期结束后另开审批任务删除，不在本 P2-4 中执行。

## 7. 迁移验收清单

- `scripts/` 根目录除说明文件外无可执行任务，52 个现有入口均有已批准映射或明确拆分决定。
- 目录、前缀、副作用声明一致；`query/check` 无数据库写入，`export` 无隐式文件覆盖，`apply` 无业务 DML。
- 所有 backfill/repair 默认 dry-run，具有 durable checkpoint、resume、审批和幂等对账。
- 所有活跃调用方已切换且不存在双调度；旧 wrapper 在观察期内只告警或转发，不产生第二次执行。
- `core_*`/`market_*` 与 `mirror_*` 的目标层在脚本名、参数、日志和质量结果中一致。
- deprecated 入口不再被 cron、systemd、应用注册表、文档示例或其他脚本引用。
