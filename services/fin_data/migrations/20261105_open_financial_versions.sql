-- Explicit operator migration only. GET endpoints never execute DDL or writes.
CREATE TABLE IF NOT EXISTS open_financial_versions (
 payload_hash VARCHAR(64) PRIMARY KEY,
 symbol VARCHAR(32) NOT NULL,
 kind VARCHAR(20) NOT NULL,
 period_end DATE NOT NULL,
 publish_date DATE NOT NULL,
 observed_at DATETIME NOT NULL,
 source VARCHAR(32) NOT NULL,
 payload_json LONGTEXT NOT NULL,
 INDEX ix_open_financial_symbol_period (symbol,period_end,kind,publish_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS open_financial_coverage (
 symbol VARCHAR(32) NOT NULL,kind VARCHAR(20) NOT NULL,window_start DATE NOT NULL,window_end DATE NOT NULL,
 window_basis VARCHAR(32) NOT NULL,status VARCHAR(20) NOT NULL,row_count INT NOT NULL,
 observed_at DATETIME NOT NULL,method_version VARCHAR(40) NOT NULL,
 PRIMARY KEY(symbol,kind,window_start,window_end)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS open_financial_business (
 payload_hash VARCHAR(64) PRIMARY KEY,symbol VARCHAR(32) NOT NULL,period_end DATE NOT NULL,
 observed_at DATETIME NOT NULL,currency VARCHAR(12) NOT NULL,payload_json TEXT NOT NULL,
 INDEX ix_open_financial_business(symbol,period_end)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
