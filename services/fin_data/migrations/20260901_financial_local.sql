-- 2026-09-01：财务三大表与财务事件本地镜像。
--
-- 本文件只提供 DDL，不在服务启动、抓取脚本或测试中自动执行。
-- 执行前先检查既有表结构：
--   SHOW COLUMNS FROM `fundamental_financial_statement`;
--
-- phase2_schema.sql 已创建 fundamental_financial_statement 空表，并包含
-- instrument_id/end_date/ann_date/statement_type/items_json 等基础列。下面的
-- ALTER 按该空表补充可直接检索的核心字段；如果 SHOW COLUMNS 显示某个 ADD
-- 的列已经存在，请从对应 ALTER 中删去该列后再执行。

-- ------------------------------------------------------------------------
-- 1. fundamental_financial_statement：三大表长表
--    statement_type: income=利润表，bs=资产负债表，cf=现金流量表
-- ------------------------------------------------------------------------

ALTER TABLE `fundamental_financial_statement`
  MODIFY COLUMN `statement_type` VARCHAR(16) NOT NULL
    COMMENT 'income=利润表，bs=资产负债表，cf=现金流量表',
  ADD COLUMN `comp_type` VARCHAR(8) DEFAULT NULL
    COMMENT '1工商业/2银行/3保险/4证券',
  ADD COLUMN `basic_eps` DECIMAL(24,8) DEFAULT NULL,
  ADD COLUMN `diluted_eps` DECIMAL(24,8) DEFAULT NULL,
  ADD COLUMN `revenue` DECIMAL(24,4) DEFAULT NULL
    COMMENT '营业总收入/营业收入',
  ADD COLUMN `total_revenue` DECIMAL(24,4) DEFAULT NULL,
  ADD COLUMN `operate_profit` DECIMAL(24,4) DEFAULT NULL,
  ADD COLUMN `n_income` DECIMAL(24,4) DEFAULT NULL
    COMMENT '净利润',
  ADD COLUMN `net_income` DECIMAL(24,4) DEFAULT NULL,
  ADD COLUMN `net_income_attr` DECIMAL(24,4) DEFAULT NULL
    COMMENT '归属于母公司股东的净利润',
  ADD COLUMN `total_assets` DECIMAL(24,4) DEFAULT NULL
    COMMENT '资产负债表核心字段',
  ADD COLUMN `total_liab` DECIMAL(24,4) DEFAULT NULL,
  ADD COLUMN `total_hldr_eqy_exc_min_int` DECIMAL(24,4) DEFAULT NULL,
  ADD COLUMN `n_cashflow_act` DECIMAL(24,4) DEFAULT NULL
    COMMENT '经营活动产生的现金流量净额',
  ADD COLUMN `n_cashflow_inv_act` DECIMAL(24,4) DEFAULT NULL
    COMMENT '投资活动产生的现金流量净额',
  ADD COLUMN `n_cash_flows_fnc_act` DECIMAL(24,4) DEFAULT NULL
    COMMENT '筹资活动产生的现金流量净额',
  ADD KEY `idx_fin_stmt_ann_date` (`ann_date`),
  ADD KEY `idx_fin_stmt_type_ann` (`statement_type`, `ann_date`);

-- ------------------------------------------------------------------------
-- 2. fina_dividend：分红送股
-- ------------------------------------------------------------------------

-- 新表使用 CREATE IF NOT EXISTS；若目标库已经存在，请先：
--   SHOW COLUMNS FROM `fina_dividend`;
CREATE TABLE IF NOT EXISTS `fina_dividend` (
  `ts_code` VARCHAR(16) NOT NULL,
  `end_date` DATE NOT NULL,
  `ann_date` DATE NOT NULL,
  `record_date` DATE DEFAULT NULL,
  `ex_date` DATE DEFAULT NULL,
  `imp_ann_date` DATE DEFAULT NULL,
  `pay_date` DATE DEFAULT NULL,
  `div_proc` VARCHAR(32) DEFAULT NULL,
  `cash_div` DECIMAL(24,8) DEFAULT NULL,
  `cash_div_tax` DECIMAL(24,8) DEFAULT NULL,
  `stk_div` DECIMAL(24,8) DEFAULT NULL,
  `div_listdate` DATE DEFAULT NULL,
  `base_share` DECIMAL(24,4) DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`, `end_date`, `ann_date`),
  KEY `idx_fina_dividend_ann_date` (`ann_date`),
  KEY `idx_fina_dividend_record_date` (`record_date`),
  KEY `idx_fina_dividend_ex_date` (`ex_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ------------------------------------------------------------------------
-- 3. fina_repurchase：股票回购
-- ------------------------------------------------------------------------

-- 执行前如表已存在，请先：SHOW COLUMNS FROM `fina_repurchase`;
CREATE TABLE IF NOT EXISTS `fina_repurchase` (
  `ts_code` VARCHAR(16) NOT NULL,
  `ann_date` DATE NOT NULL,
  `end_date` DATE DEFAULT NULL,
  `exp_date` DATE DEFAULT NULL,
  `proc` VARCHAR(32) DEFAULT NULL,
  `progress` VARCHAR(64) DEFAULT NULL,
  `vol` DECIMAL(24,4) DEFAULT NULL,
  `amount` DECIMAL(24,4) DEFAULT NULL,
  `price` DECIMAL(24,8) DEFAULT NULL,
  `high_limit` DECIMAL(24,8) DEFAULT NULL,
  `low_limit` DECIMAL(24,8) DEFAULT NULL,
  `completion_date` DATE DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`, `ann_date`),
  KEY `idx_fina_repurchase_ann_date` (`ann_date`),
  KEY `idx_fina_repurchase_end_date` (`end_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ------------------------------------------------------------------------
-- 4. fina_share_float：限售股解禁
-- ------------------------------------------------------------------------

-- 执行前如表已存在，请先：SHOW COLUMNS FROM `fina_share_float`;
CREATE TABLE IF NOT EXISTS `fina_share_float` (
  `ts_code` VARCHAR(16) NOT NULL,
  `float_date` DATE NOT NULL,
  `ann_date` DATE DEFAULT NULL,
  `float_share` DECIMAL(24,4) DEFAULT NULL,
  `float_ratio` DECIMAL(24,8) DEFAULT NULL,
  `holder_name` VARCHAR(255) DEFAULT NULL,
  `share_type` VARCHAR(64) DEFAULT NULL,
  `raw_json` LONGTEXT DEFAULT NULL,
  `collected_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`, `float_date`),
  KEY `idx_fina_share_float_date` (`float_date`),
  KEY `idx_fina_share_float_ann_date` (`ann_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
