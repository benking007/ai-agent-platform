-- New tables only. observed_at is UTC; dates retain the provider's date labels.
CREATE TABLE IF NOT EXISTS metal_futures_daily (
  source VARCHAR(64) NOT NULL,
  trade_date DATE NOT NULL,
  ts_code VARCHAR(24) NOT NULL,
  contract_code VARCHAR(24) NULL,
  metal CHAR(2) NOT NULL,
  open DECIMAL(20,6) NULL,
  high DECIMAL(20,6) NULL,
  low DECIMAL(20,6) NULL,
  close DECIMAL(20,6) NULL,
  settle DECIMAL(20,6) NULL,
  vol BIGINT NULL,
  oi BIGINT NULL,
  price_unit VARCHAR(16) NOT NULL,
  observed_at DATETIME(6) NOT NULL,
  quality_flags JSON NOT NULL,
  raw_hash CHAR(64) NOT NULL,
  PRIMARY KEY (source,ts_code,trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS metal_member_position (
  source VARCHAR(64) NOT NULL,
  trade_date DATE NOT NULL,
  contract_code VARCHAR(24) NOT NULL,
  metal CHAR(2) NOT NULL,
  broker VARCHAR(128) NOT NULL,
  vol BIGINT NULL,
  long_hld BIGINT NULL,
  short_hld BIGINT NULL,
  long_chg BIGINT NULL,
  short_chg BIGINT NULL,
  long_rank SMALLINT NULL,
  short_rank SMALLINT NULL,
  aggregation_level VARCHAR(16) NOT NULL,
  observed_at DATETIME(6) NOT NULL,
  quality_flags JSON NOT NULL,
  raw_hash CHAR(64) NOT NULL,
  PRIMARY KEY (source,trade_date,contract_code,aggregation_level,broker)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS metal_warehouse_daily (
  source VARCHAR(64) NOT NULL,
  trade_date DATE NOT NULL,
  metal CHAR(2) NOT NULL,
  warehouse_id VARCHAR(64) NOT NULL,
  warehouse_name VARCHAR(128) NULL,
  metric VARCHAR(32) NOT NULL,
  quantity DECIMAL(22,6) NULL,
  change_qty DECIMAL(22,6) NULL,
  unit VARCHAR(16) NOT NULL,
  observed_at DATETIME(6) NOT NULL,
  quality_flags JSON NOT NULL,
  raw_hash CHAR(64) NOT NULL,
  PRIMARY KEY (source,trade_date,metal,warehouse_id,metric)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Stable instrument IDs: 1=GLD, 2=GLDM, 3=IAU, 4=SLV (US fund level).
CREATE TABLE IF NOT EXISTS global_metal_etp_holdings (
  source VARCHAR(64) NOT NULL,
  instrument_id BIGINT NOT NULL,
  ticker VARCHAR(24) NOT NULL,
  metal CHAR(2) NOT NULL,
  as_of DATE NOT NULL,
  frequency VARCHAR(8) NOT NULL,
  tons DECIMAL(24,8) NULL,
  ounces DECIMAL(24,8) NULL,
  shares DECIMAL(24,8) NULL,
  nav_usd DECIMAL(26,6) NULL,
  nav_per_share DECIMAL(20,8) NULL,
  metal_price_usd_oz DECIMAL(20,8) NULL,
  revision INT NOT NULL,
  observed_at DATETIME(6) NOT NULL,
  quality_flags JSON NOT NULL,
  raw_hash CHAR(64) NOT NULL,
  PRIMARY KEY (source,instrument_id,as_of,revision),
  KEY ix_etp_date (ticker,as_of)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS global_metal_etp_flow (
  source VARCHAR(64) NOT NULL,
  instrument_id BIGINT NOT NULL,
  ticker VARCHAR(24) NOT NULL,
  as_of DATE NOT NULL,
  previous_as_of DATE NULL,
  method VARCHAR(32) NOT NULL,
  delta_tons DECIMAL(24,8) NULL,
  delta_shares DECIMAL(24,8) NULL,
  flow_usd DECIMAL(26,6) NULL,
  split_factor DECIMAL(20,8) NULL,
  metal_price_usd_oz DECIMAL(20,8) NULL,
  nav_per_share DECIMAL(20,8) NULL,
  holdings_revision INT NOT NULL,
  previous_revision INT NULL,
  is_estimate BOOLEAN NOT NULL,
  observed_at DATETIME(6) NOT NULL,
  quality_flags JSON NOT NULL,
  raw_hash CHAR(64) NOT NULL,
  PRIMARY KEY (source,instrument_id,as_of,method)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
