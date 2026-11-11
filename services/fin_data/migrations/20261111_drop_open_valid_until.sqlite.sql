-- SQLite 3.35 or newer. Same drop as the MySQL file, plus the collector table scope_work.
-- Run once, on a database that still has the column.
-- Stock-flow hashes: run open_products.stock_flow_market.migrate before the snapshot drop.
-- scope_work is the fin_data_runtime SQLite ledger. Its controller also drops the column on startup.

DROP INDEX IF EXISTS ix_supplementary_scope;
ALTER TABLE open_supplementary_batch DROP COLUMN valid_until;
CREATE INDEX IF NOT EXISTS ix_supplementary_scope ON open_supplementary_batch (product_id, scope_kind, scope_key);

ALTER TABLE open_base_snapshot DROP COLUMN valid_until;
ALTER TABLE open_text_news_batch DROP COLUMN valid_until;
ALTER TABLE open_research_snapshot DROP COLUMN valid_until;
ALTER TABLE open_announcement_archive DROP COLUMN valid_until;
ALTER TABLE open_report_text_archive DROP COLUMN valid_until;
ALTER TABLE open_chain_snapshot DROP COLUMN valid_until;
ALTER TABLE open_etf_realtime_batch DROP COLUMN valid_until;
ALTER TABLE open_etf_realtime_proof DROP COLUMN valid_until;
ALTER TABLE open_stock_flow_snapshot DROP COLUMN valid_until;
ALTER TABLE scope_work DROP COLUMN valid_until;
