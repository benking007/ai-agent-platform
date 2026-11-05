-- Explicit offline migration only. Never run by API/startup.
-- New installations; use the idempotent migrate command documented in supplementary-products.md.

CREATE TABLE IF NOT EXISTS open_supplementary_batch(
 batch_id VARCHAR(32) PRIMARY KEY, product_id INTEGER NOT NULL,scope_kind VARCHAR(20) NOT NULL,
 scope_key VARCHAR(128) NOT NULL,window_start VARCHAR(10) NOT NULL,window_end VARCHAR(10) NOT NULL,
 source_name VARCHAR(128) NOT NULL,method_version VARCHAR(128) NOT NULL,evidence_hash VARCHAR(64) NOT NULL,
 units_json LONGTEXT NOT NULL,recorded_at DOUBLE NOT NULL,valid_until DOUBLE NOT NULL,row_count INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS open_supplementary_fact(
 batch_id VARCHAR(32) NOT NULL,record_key VARCHAR(64) NOT NULL,event_date VARCHAR(10),security_code VARCHAR(128),
 indicator_code VARCHAR(64),currency_code VARCHAR(16),industry_code VARCHAR(64),match_text VARCHAR(500),
 payload_json LONGTEXT NOT NULL,payload_hash VARCHAR(64) NOT NULL,PRIMARY KEY(batch_id,record_key));

CREATE INDEX ix_supplementary_scope ON open_supplementary_batch(product_id,scope_kind,scope_key,valid_until);
CREATE INDEX ix_supplementary_fact ON open_supplementary_fact(batch_id,event_date,security_code);
