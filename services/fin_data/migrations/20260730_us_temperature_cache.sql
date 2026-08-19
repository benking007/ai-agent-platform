-- Cache tables for /api/v1/composite/us-temperature.

CREATE TABLE IF NOT EXISTS us_temperature_snapshots (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    index_code VARCHAR(10) NOT NULL COMMENT 'SPX or NDX',
    date DATE NOT NULL,
    temperature DECIMAL(5,1) NOT NULL,
    zone_label VARCHAR(10) NOT NULL,
    quality_grade VARCHAR(5) NOT NULL,
    is_stale TINYINT NOT NULL DEFAULT 0,
    factors JSON NOT NULL COMMENT '5 factor scores/source/quality',
    sentiment JSON COMMENT '6 sentiment items',
    source_as_of_map JSON COMMENT 'per-source dates',
    generated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_idx_date (index_code, date),
    INDEX idx_date (date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS us_breadth_snapshots (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    index_code VARCHAR(10) NOT NULL DEFAULT 'SPX',
    date DATE NOT NULL,
    breadth_score DECIMAL(5,1) NOT NULL,
    sample_size INT NOT NULL,
    target_size INT NOT NULL,
    coverage_pct DECIMAL(5,1) NOT NULL,
    source VARCHAR(100) NOT NULL,
    quality VARCHAR(5) NOT NULL DEFAULT 'A-',
    generated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_idx_date (index_code, date),
    INDEX idx_date (date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS us_pe_percentile (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    as_of_month DATE NOT NULL COMMENT '月末日期',
    pe_value DECIMAL(8,2) NOT NULL,
    percentile_10y DECIMAL(5,1) NOT NULL COMMENT '10年分位',
    eps_value DECIMAL(8,2) COMMENT 'TTM EPS',
    source VARCHAR(100) NOT NULL DEFAULT 'multpl+yahoo',
    generated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_month (as_of_month)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS us_vix_percentile (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    date DATE NOT NULL,
    vix_value DECIMAL(8,2) NOT NULL,
    percentile_5y DECIMAL(5,1) NOT NULL COMMENT '5年分位',
    source VARCHAR(100) NOT NULL DEFAULT 'fred+yahoo',
    generated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_date (date),
    INDEX idx_date (date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
