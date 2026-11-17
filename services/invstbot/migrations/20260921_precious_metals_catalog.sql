-- MySQL 8: run once, then register with scripts/migrate_schema.py --mark-applied.
-- Capture SHOW CREATE TABLE security_catalog / watchlist_item before execution.
-- Constraint names match the existing MySQL schema. No business rows are deleted.
ALTER TABLE security_catalog
    DROP CHECK security_catalog_chk_1,
    DROP CHECK security_catalog_chk_2,
    ADD CONSTRAINT security_catalog_chk_1 CHECK (type IN ('stock', 'hk', 'us', 'fund', 'metal')),
    ADD CONSTRAINT security_catalog_chk_2 CHECK (market IN ('CN', 'HK', 'US', 'GLOBAL')),
    ADD COLUMN name_en VARCHAR(128) NULL AFTER name;

ALTER TABLE watchlist_item
    DROP CHECK watchlist_item_chk_1,
    ADD CONSTRAINT watchlist_item_chk_1 CHECK (type IN ('stock', 'hk', 'us', 'fund', 'metal'));
