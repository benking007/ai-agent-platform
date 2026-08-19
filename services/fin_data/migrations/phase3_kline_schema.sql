-- Phase 3 补充：红K kline_stats / hk_kline_stats 新表（幂等）
-- 禁止 DROP/ALTER 任何老表；schema 已存在则只补缺表不重建。

CREATE DATABASE IF NOT EXISTS `market` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `market`.`kline_stats` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `latest_close` DOUBLE DEFAULT NULL,
  `latest_pct_chg` DOUBLE DEFAULT NULL,
  `consecutive_red_days` INT NOT NULL DEFAULT 0,
  `red_days_in_period` INT NOT NULL DEFAULT 0,
  `period_days` INT NOT NULL DEFAULT 30,
  `period_change_pct` DOUBLE DEFAULT 0,
  `volume` DOUBLE DEFAULT NULL,
  `volume_ma5` DOUBLE DEFAULT NULL,
  `volume_ratio` DOUBLE DEFAULT NULL,
  `natural_red_days` INT NOT NULL DEFAULT 0,
  `limit_up_days` INT NOT NULL DEFAULT 0,
  `pseudo_red_days` INT NOT NULL DEFAULT 0,
  `weighted_red_score` DOUBLE DEFAULT 0,
  `created_at` DATETIME DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_kline_stats_inst_date` (`instrument_id`, `trade_date`),
  KEY `idx_kline_stats_trade_date` (`trade_date`),
  KEY `idx_kline_stats_date_consec` (`trade_date`, `consecutive_red_days`),
  KEY `idx_kline_stats_date_red` (`trade_date`, `red_days_in_period`),
  KEY `idx_kline_stats_date_change` (`trade_date`, `period_change_pct`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `market`.`hk_kline_stats` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `instrument_id` BIGINT NOT NULL,
  `trade_date` DATE NOT NULL,
  `latest_close` DOUBLE DEFAULT NULL,
  `latest_pct_chg` DOUBLE DEFAULT NULL,
  `consecutive_red_days` INT NOT NULL DEFAULT 0,
  `red_days_in_period` INT NOT NULL DEFAULT 0,
  `period_days` INT NOT NULL DEFAULT 30,
  `period_change_pct` DOUBLE DEFAULT 0,
  `created_at` DATETIME DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_hk_kline_stats_inst_date` (`instrument_id`, `trade_date`),
  KEY `idx_hk_kline_stats_trade_date` (`trade_date`),
  KEY `idx_hk_kline_stats_date_consec` (`trade_date`, `consecutive_red_days`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
