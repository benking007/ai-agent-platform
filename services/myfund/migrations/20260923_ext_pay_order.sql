-- Apply explicitly before enabling ext routes; the application never runs DDL.
CREATE TABLE IF NOT EXISTS ext_pay_order (
    out_trade_no VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    trade_no VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
    amount DECIMAL(18, 2) NOT NULL,
    currency CHAR(3) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'CNY',
    resource_id VARCHAR(512) COLLATE utf8mb4_bin NOT NULL,
    goods_name VARCHAR(256) NOT NULL,
    -- Preserve the exact timezone-aware ISO8601 string covered by the signature.
    pay_before VARCHAR(40) CHARACTER SET ascii NOT NULL,
    order_status VARCHAR(24) CHARACTER SET ascii NOT NULL DEFAULT 'PENDING_PAYMENT',
    fulfill_status VARCHAR(24) CHARACTER SET ascii NOT NULL DEFAULT 'UNFULFILLED',
    service_result LONGTEXT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (out_trade_no),
    UNIQUE KEY uq_ext_pay_trade_no (trade_no),
    KEY idx_ext_pay_status_updated (fulfill_status, updated_at),
    KEY idx_ext_pay_order_created (order_status, created_at),
    CONSTRAINT ck_ext_pay_amount CHECK (amount > 0),
    CONSTRAINT ck_ext_pay_currency CHECK (currency = 'CNY'),
    CONSTRAINT ck_ext_pay_order_status CHECK (order_status IN ('PENDING_PAYMENT', 'PAID', 'CANCELLED')),
    CONSTRAINT ck_ext_pay_fulfill_status CHECK (fulfill_status IN ('UNFULFILLED', 'PENDING_CONFIRM', 'FULFILLED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
