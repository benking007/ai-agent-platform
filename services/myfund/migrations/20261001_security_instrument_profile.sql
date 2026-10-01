-- MySQL 8 / MariaDB 10.11：执行一次，再登记
--   python3 scripts/migrate_schema.py --mark-applied 20261001_security_instrument_profile.sql
-- 不改 security_catalog 的 type/market CHECK（仍是 stock|hk|us|fund 与 CN|HK|US）。
-- 港股 ETF/指数继续用 type=hk，粗类写在可空的 instrument_type，避免无痕迹地当成股票。
-- 不删除业务行。

ALTER TABLE security_master
    ADD COLUMN instrument_type VARCHAR(16) NULL,
    ADD COLUMN governance_flag VARCHAR(16) NULL;

ALTER TABLE security_catalog
    ADD COLUMN instrument_type VARCHAR(16) NULL,
    ADD COLUMN governance_flag VARCHAR(16) NULL;
