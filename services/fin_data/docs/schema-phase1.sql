-- fin-data 数据同步 Phase 1 基础设施表（MySQL 方言）
--
-- 交付约束：本文件仅供评审和后续人工执行；本批次不得执行建表。
-- 幂等边界：CREATE TABLE IF NOT EXISTS 保证重复执行不会重建已有表；
-- 如已有同名但结构不同的表，本脚本不会自动 ALTER，必须先人工核对。

CREATE TABLE IF NOT EXISTS `sync_run` (
    `run_id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '同步运行 ID',
    `target` VARCHAR(191) NOT NULL COMMENT '同步目标，例如 market_daily_kline:CN',
    `source` VARCHAR(96) NOT NULL COMMENT '数据源，例如 tushare/yahoo/eastmoney',
    `status` VARCHAR(16) NOT NULL DEFAULT 'running'
        COMMENT 'running/success/partial/failed/aborted',
    `started_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '运行开始时间',
    `finished_at` DATETIME(6) NULL COMMENT '运行结束时间；运行中为空',
    `rows_in` BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '进入落库阶段的标准化行数',
    `rows_written` BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '成功写入或幂等更新的逻辑行数',
    `error` TEXT NULL COMMENT '最近或最终错误摘要',
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '记录创建时间',
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '记录最后更新时间',
    PRIMARY KEY (`run_id`),
    KEY `ix_sync_run_target_source_started` (`target`, `source`, `started_at`),
    KEY `ix_sync_run_status_started` (`status`, `started_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='同步运行生命周期、行数与错误摘要';

CREATE TABLE IF NOT EXISTS `watermark` (
    `target` VARCHAR(191) NOT NULL COMMENT '水位所属目标；可包含数据集、市场和标的范围',
    `source` VARCHAR(96) NOT NULL COMMENT '数据源；同一目标的不同来源独立推进',
    `watermark_key` VARCHAR(96) NOT NULL COMMENT '水位维度，例如 last_complete_date/cursor',
    `watermark_value` TEXT NOT NULL COMMENT '已验证并持久化的连续水位值',
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '水位最后推进时间',
    PRIMARY KEY (`target`, `source`, `watermark_key`),
    KEY `ix_watermark_updated` (`updated_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='按同步目标、数据源和维度保存的持久化增量水位';

CREATE TABLE IF NOT EXISTS `quality` (
    `check_id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '质量检查记录 ID',
    `run_id` BIGINT UNSIGNED NULL COMMENT '关联的 sync_run.run_id；不设外键以便独立归档',
    `scope` VARCHAR(191) NOT NULL COMMENT '检查范围，例如 market_daily_kline:CN',
    `metric` VARCHAR(96) NOT NULL COMMENT '指标名，例如 coverage_pct/freshness_sec/gap_count',
    `status` ENUM('ok', 'warn', 'critical') NOT NULL COMMENT '质量状态：ok/warn/critical',
    `value` DECIMAL(30, 10) NULL COMMENT '本次检查的数值；无数值结果时为空',
    `threshold` VARCHAR(255) NULL COMMENT '判定阈值或区间表达式',
    `checked_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '检查完成时间',
    `message` TEXT NULL COMMENT '检查结果说明或异常摘要',
    PRIMARY KEY (`check_id`),
    KEY `ix_quality_scope_metric_checked` (`scope`, `metric`, `checked_at`),
    KEY `ix_quality_status_checked` (`status`, `checked_at`),
    KEY `ix_quality_run_checked` (`run_id`, `checked_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='同步数据质量检查结果与告警级别';
