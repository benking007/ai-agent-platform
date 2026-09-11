-- Phase 3: import-spread table only. Does not ALTER the five phase-2 tables.
-- observed_at is UTC; valuation_date is the nominal calendar date (asynchronous legs).
CREATE TABLE IF NOT EXISTS metal_import_spread (
  source VARCHAR(64) NOT NULL,
  valuation_date DATE NOT NULL,
  metal CHAR(2) NOT NULL,
  benchmark VARCHAR(32) NOT NULL,
  domestic_price DECIMAL(22,8) NULL,
  foreign_usd_oz DECIMAL(22,8) NULL,
  usdcny DECIMAL(22,8) NULL,
  cost DECIMAL(22,8) NULL,
  profit DECIMAL(22,8) NULL,
  profit_rate DECIMAL(22,8) NULL,
  vat_rate DECIMAL(6,4) NULL,
  fee DECIMAL(12,4) NULL,
  domestic_at DATETIME(6) NULL,
  foreign_at DATETIME(6) NULL,
  fx_at DATETIME(6) NULL,
  fx_pair VARCHAR(12) NULL,
  method VARCHAR(32) NOT NULL,
  observed_at DATETIME(6) NOT NULL,
  quality_flags JSON NOT NULL,
  raw_hash CHAR(64) NOT NULL,
  PRIMARY KEY (source,valuation_date,metal,benchmark),
  KEY ix_spread_date (metal,valuation_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
