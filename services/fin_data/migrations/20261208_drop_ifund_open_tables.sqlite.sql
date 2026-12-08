-- SQLite twin of 20261208_drop_ifund_open_tables.mysql.sql.
-- Target database: ifund. Do not run this against a live database from the agent.
-- open_fund_base_watermark stays; base collectors write it with the fund master tables.

DROP TABLE IF EXISTS open_fund_concept_dictionary;
DROP TABLE IF EXISTS open_fund_concept_fact;
DROP TABLE IF EXISTS open_fund_concept_fund;
DROP TABLE IF EXISTS open_fund_concept_generation;
DROP TABLE IF EXISTS open_fund_disclosure_eligibility;
DROP TABLE IF EXISTS open_fund_etf_directory;
DROP TABLE IF EXISTS open_fund_etf_generation;
DROP TABLE IF EXISTS open_fund_etf_generation_fact;
DROP TABLE IF EXISTS open_fund_etf_generation_scope;
DROP TABLE IF EXISTS open_fund_manager_directory;
DROP TABLE IF EXISTS open_fund_manager_directory_batch;
DROP TABLE IF EXISTS open_fund_product_batch;
DROP TABLE IF EXISTS open_fund_product_fact;
