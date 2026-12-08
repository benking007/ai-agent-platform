-- Drop iFund tables that exist only for the open-data product store.
-- Target database: ifund. Do not run this against a live database from the agent.
-- open_fund_base_watermark stays. base-master, base-nav, holdings, dividends,
-- splits, tenures, returns and categories write it in the same transaction as
-- funds, fund_nav, fund_details, fund_holdings, fund_manager_tenure,
-- fund_div_split, fund_types, fund_basic_ext and fund_company.

SET FOREIGN_KEY_CHECKS = 0;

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

SET FOREIGN_KEY_CHECKS = 1;
