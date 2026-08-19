CREATE TABLE IF NOT EXISTS index_valuation_danjuan (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    index_code VARCHAR(20) NOT NULL COMMENT 'NDX or SP500',
    pe_ttm DECIMAL(8,2) NOT NULL,
    pe_percentile DECIMAL(5,1) NOT NULL COMMENT '10年PE分位(0-100)',
    pe_median DECIMAL(8,2),
    pe_opportunity DECIMAL(8,2) COMMENT '机会值',
    pe_danger DECIMAL(8,2) COMMENT '危险值',
    pe_history JSON COMMENT '10年周频PE序列',
    fetched_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_idx (index_code),
    INDEX idx_fetched (fetched_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
