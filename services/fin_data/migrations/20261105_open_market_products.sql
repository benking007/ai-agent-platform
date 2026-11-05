-- Explicit operator migration. Never run in a request or service startup.
CREATE TABLE IF NOT EXISTS open_market_snapshot (
 snapshot_id VARCHAR(64) PRIMARY KEY, dataset VARCHAR(64) NOT NULL,
 subject VARCHAR(64) NOT NULL, start_date VARCHAR(10) NOT NULL,
 end_date VARCHAR(10) NOT NULL, captured_at VARCHAR(32) NOT NULL,
 row_count INTEGER NOT NULL, provider VARCHAR(64) NOT NULL,
 INDEX idx_open_market_snapshot_query(dataset,subject,captured_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS open_market_record (
 snapshot_id VARCHAR(64) NOT NULL, record_key VARCHAR(64) NOT NULL,
 payload LONGTEXT NOT NULL, PRIMARY KEY(snapshot_id,record_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS open_market_snapshot_meta (
 snapshot_id VARCHAR(64) PRIMARY KEY, provider_api VARCHAR(64) NOT NULL,
 unit_spec LONGTEXT NOT NULL, coverage_spec LONGTEXT NOT NULL,
 schema_version VARCHAR(32) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
