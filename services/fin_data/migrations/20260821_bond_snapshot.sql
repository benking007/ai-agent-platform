-- 债券每日快照（幂等 CREATE IF NOT EXISTS）
-- 2026-08-21：问财额度受限时看板/晨报读库回退；PE / 信用债 AA+ 不在本批

CREATE TABLE IF NOT EXISTS `bond_daily_snapshot` (
  `trade_date` DATE NOT NULL COMMENT '数据日期（优先中债10Y date）',
  `cn_1y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债即期 1Y %',
  `cn_2y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债即期 2Y %',
  `cn_5y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债即期 5Y %',
  `cn_10y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债即期 10Y %',
  `cn_30y` DECIMAL(6,4) DEFAULT NULL COMMENT '中债即期 30Y %',
  `us_y2` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 2Y %',
  `us_y5` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 5Y %',
  `us_y10` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 10Y %',
  `us_y30` DECIMAL(6,4) DEFAULT NULL COMMENT '美债 30Y %',
  `us_tips_10y` DECIMAL(6,4) DEFAULT NULL COMMENT '美 10Y TIPS %',
  `dr007` DECIMAL(6,4) DEFAULT NULL COMMENT 'DR007 %',
  `policy_rate` DECIMAL(6,4) DEFAULT NULL COMMENT '7天逆回购利率 %',
  `drift_bp` DECIMAL(6,2) DEFAULT NULL COMMENT 'DR007-政策利率 bp',
  `shibor_on` DECIMAL(6,4) DEFAULT NULL COMMENT 'Shibor ON %',
  `shibor_3m` DECIMAL(6,4) DEFAULT NULL COMMENT 'Shibor 3M %',
  `lpr_1y` DECIMAL(6,3) DEFAULT NULL COMMENT 'LPR 1Y %',
  `lpr_5y` DECIMAL(6,3) DEFAULT NULL COMMENT 'LPR 5Y %',
  `fut_t` DECIMAL(10,3) DEFAULT NULL COMMENT '国债期货 T 主力收盘',
  `fut_tf` DECIMAL(10,3) DEFAULT NULL COMMENT '国债期货 TF 主力收盘',
  `fut_ts` DECIMAL(10,3) DEFAULT NULL COMMENT '国债期货 TS 主力收盘',
  `dxy` DECIMAL(8,3) DEFAULT NULL COMMENT '美元指数',
  `cn_us_spread` DECIMAL(6,4) DEFAULT NULL COMMENT '中美10Y利差 cn_10y-us_y10',
  `collected_at` DATETIME NOT NULL,
  `source` VARCHAR(64) NOT NULL DEFAULT '',
  PRIMARY KEY (`trade_date`),
  KEY `idx_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='债券每日快照（中债/美债/资金/期货/DXY）';
