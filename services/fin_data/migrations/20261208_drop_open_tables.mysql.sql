-- Drop tables that exist only for the open-data platform.
-- Does not drop market_daily_kline, text_announcement, text_research_report,
-- fundamental_financial_statement, flow_*, rate_*, fina_*, or mirror_*.
-- Do not run this file against a live database from the agent. An operator
-- applies it once, on a database that still has these tables.

SET FOREIGN_KEY_CHECKS = 0;

DROP TABLE IF EXISTS open_announcement_archive;
DROP TABLE IF EXISTS open_announcement_catalog_batch;
DROP TABLE IF EXISTS open_announcement_catalog_fact;
DROP TABLE IF EXISTS open_announcement_catalog_scope;
DROP TABLE IF EXISTS open_announcement_chunk;
DROP TABLE IF EXISTS open_announcement_manifest;
DROP TABLE IF EXISTS open_announcement_term;
DROP TABLE IF EXISTS open_base_quarantine;
DROP TABLE IF EXISTS open_base_snapshot;
DROP TABLE IF EXISTS open_cb_batch;
DROP TABLE IF EXISTS open_cb_row;
DROP TABLE IF EXISTS open_chain_snapshot;
DROP TABLE IF EXISTS open_etf_realtime_batch;
DROP TABLE IF EXISTS open_etf_realtime_proof;
DROP TABLE IF EXISTS open_financial_business;
DROP TABLE IF EXISTS open_financial_coverage;
DROP TABLE IF EXISTS open_financial_versions;
DROP TABLE IF EXISTS open_market_record;
DROP TABLE IF EXISTS open_market_snapshot;
DROP TABLE IF EXISTS open_market_snapshot_meta;
DROP TABLE IF EXISTS open_platform_schema;
DROP TABLE IF EXISTS open_product_publication;
DROP TABLE IF EXISTS open_realtime_archive;
DROP TABLE IF EXISTS open_report_text_archive;
DROP TABLE IF EXISTS open_report_text_chunk;
DROP TABLE IF EXISTS open_report_text_manifest;
DROP TABLE IF EXISTS open_report_text_term;
DROP TABLE IF EXISTS open_research_scope;
DROP TABLE IF EXISTS open_research_snapshot;
DROP TABLE IF EXISTS open_stock_flow_generation;
DROP TABLE IF EXISTS open_stock_flow_snapshot;
DROP TABLE IF EXISTS open_supplementary_batch;
DROP TABLE IF EXISTS open_supplementary_fact;
DROP TABLE IF EXISTS open_tail_provider_page;
DROP TABLE IF EXISTS open_tail_source_issue;
DROP TABLE IF EXISTS open_text_news_archive;
DROP TABLE IF EXISTS open_text_news_batch;
DROP TABLE IF EXISTS open_text_research_index;
DROP TABLE IF EXISTS open_tushare_monthly;
DROP TABLE IF EXISTS open_tushare_monthly_window;

SET FOREIGN_KEY_CHECKS = 1;
