-- MySQL 8. Drop open-platform valid_until. Run once, on a database that still has the column.
-- Do not run this against production from the branch that adds it.
-- Stock-flow row hashes include the old column. Run open_products.stock_flow_market.migrate
-- before the open_stock_flow_snapshot statement. That function rewrites the hashes, then drops the column.
-- ix_supplementary_scope includes the column, so the index goes first.

ALTER TABLE open_supplementary_batch DROP INDEX ix_supplementary_scope;
ALTER TABLE open_supplementary_batch DROP COLUMN valid_until;
CREATE INDEX ix_supplementary_scope ON open_supplementary_batch (product_id, scope_kind, scope_key);

ALTER TABLE open_base_snapshot DROP COLUMN valid_until;
ALTER TABLE open_text_news_batch DROP COLUMN valid_until;
ALTER TABLE open_research_snapshot DROP COLUMN valid_until;
ALTER TABLE open_announcement_archive DROP COLUMN valid_until;
ALTER TABLE open_report_text_archive DROP COLUMN valid_until;
ALTER TABLE open_chain_snapshot DROP COLUMN valid_until;
ALTER TABLE open_etf_realtime_batch DROP COLUMN valid_until;
ALTER TABLE open_etf_realtime_proof DROP COLUMN valid_until;
ALTER TABLE open_stock_flow_snapshot DROP COLUMN valid_until;
