# fin-data 数据同步 Phase 1 基础设施表

状态：设计稿与幂等 DDL 已产出，**尚未执行**。DDL 文件为
[`docs/schema-phase1.sql`](schema-phase1.sql)，必须经人工评审后另行执行。本批次没有连接
MySQL、没有读取生产凭据，也没有修改现有表或业务代码。

## 设计摘要

### `sync_run`

一行对应一次同步运行。`run_id` 是自增主键；`target` 标识逻辑同步目标；`source` 标识数据源；
`started_at`、`finished_at`、`status` 描述生命周期；`rows_in`、`rows_written` 和 `error` 保存
最小可观测结果；`created_at`、`updated_at` 用于审计和识别长时间未更新的运行。

`rows_in` 建议统一定义为进入 sink 前、已完成标准化的逻辑行数；`rows_written` 是成功写入或
幂等更新的逻辑行数，不应直接使用 MySQL `ON DUPLICATE KEY UPDATE` 可能返回 0/1/2 的原始
affected-rows 语义。索引支持按目标与数据源查看最近运行，以及按状态扫描异常或未完成运行。

### `watermark`

一行保存一个目标、一个数据源、一个水位维度的已提交值，复合主键为
`(target, source, watermark_key)`。`watermark_value` 使用文本承载日期、游标或版本值；具体格式
由 `watermark_key` 的契约决定。`updated_at` 自动记录最近推进时间，并有独立索引用于扫描陈旧水位。

`target` 应使用稳定、可解析的命名，至少覆盖数据集、市场和标的范围，例如
`market_daily_kline:CN:000001.SZ`；`source` 区分 `tushare`、`yahoo` 等来源；
`watermark_key` 可使用 `last_complete_date`、`cursor` 或 `calendar_version`。水位只表示已经校验并
持久化的**连续**进度，不能因发起请求、上游空响应或部分写入而提前推进。

### `quality`

一行对应一个质量指标的检查结果。`check_id` 是自增主键；可空 `run_id` 关联产生该结果的同步运行；
`scope` 和 `metric` 标识检查对象与指标；`status` 只允许 `ok`、`warn`、`critical`；`value`、
`threshold` 保存数值与判定条件；`checked_at`、`message` 保存检查时间与说明。

`run_id` 有意不设外键，与 ifund 的运行关联设计一致：质量结果可以独立保留或归档，不因运行表的
归档策略受到阻塞。索引支持按范围/指标查看趋势、按状态扫描告警，以及汇总单次运行的质量结果。

## 与 ifund Phase 1 的对齐关系

参考文件为 ifund 的 `backend/docs/phase1-schema.sql` 和 `phase1-schema.md`。本设计沿用以下约定：

- 使用 MySQL `CREATE TABLE IF NOT EXISTS`、InnoDB、`utf8mb4_unicode_ci`、反引号、显式主键和
  内联索引；时间字段使用微秒精度 `DATETIME(6)`。
- `sync_run` 沿用自增 `BIGINT UNSIGNED` 主键、运行生命周期、汇总计数和按目标/状态查看最近运行的
  设计；fin-data 按多数据域、多数据源需求使用 `target/source/rows_in/rows_written`，并按本任务约定
  使用 `finished_at`。
- `watermark` 对应 ifund 的 `fund_sync_state`：两者都把已提交的连续水位独立于事实表持久化，并通过
  复合主键保证幂等。ifund 使用基金专用的 `(fund_code, task_kind)`；fin-data 泛化为
  `(target, source, watermark_key)`，以覆盖 A/HK/US 和多来源游标。
- `quality` 是 fin-data 面向跨市场覆盖率、新鲜度、缺口和源站退化的第三张基础设施表，不与 ifund
  的 `sync_item` 做字段级一一映射；它通过可空 `run_id`、不设外键的方式沿用 ifund 的松耦合追溯原则。

fin-data 当前已有 `ops_jobs`、`ops_quality_checks`、`ops_quality_results` 和 `ops_quality_alerts`。
本 DDL 不修改、不迁移也不切换这些表；三张新表是后续同步引擎的最小契约。Phase 2 接入前应明确
旧 `ops_*` 的只读兼容、影子写入或迁移策略，避免两个状态面被同时当作唯一事实来源。

## Phase 2 增量水位接入建议

1. 在现有 `jobs/handlers.py` 的 A 股 `daily`、`daily_basic`、`adj_factor` 写入边界接入；后续抽取到
   规划中的 `sync/orchestrator.py`、`sync/checkpoint.py` 和对应 sink 模块。
2. 作业开始时插入 `sync_run(status='running')`；读取
   `(target, source, watermark_key='last_complete_date')` 规划 `watermark + 1` 到目标交易日的窗口，
   并额外保留 T-3 修正窗口和中间缺口扫描。
3. 首次没有水位时，只读 canonical 事实表计算一次初始化候选值；确认不存在中间缺口后写入水位，
   此后不再依赖全局 `MAX(trade_date)` 跳过标的级缺口。
4. 抓取与标准化应在数据库事务之外完成；事实表幂等 upsert、批次校验和 watermark 推进应在同一短
   事务内完成。事务失败、质量达到 `critical` 或上游返回非预期空结果时，保留原水位。
5. 批次完成后写入 `quality`，再汇总更新 `sync_run.rows_in/rows_written/status/finished_at`。Phase 2
   应先影子运行并对账，再决定 `ops_jobs/ops_quality_*` 的兼容或迁移路径。

## 幂等与执行注意事项

- 三张表均使用 `CREATE TABLE IF NOT EXISTS`；索引内联在建表语句中，重复执行不会重复创建索引。
- `IF NOT EXISTS` 不会校验或修复已有同名表的字段差异。正式执行前必须只读核对
  `SHOW CREATE TABLE`/`information_schema`，如有冲突，应单独编写并评审 `ALTER TABLE`。
- 本脚本没有 `USE`、`DROP`、`ALTER`、`DELETE`、`UPDATE` 或数据写入语句。本交付只产出文件，
  未执行建表，未连接任何 MySQL。
