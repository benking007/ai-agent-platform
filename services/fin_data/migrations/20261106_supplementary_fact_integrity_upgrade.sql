-- ONLY for an existing pre-integrity supplementary table missing payload_hash.
-- Operator should inspect columns before running; prefer the idempotent CLI migrate.
-- NULL on old rows is intentional: never trust/backfill a hash over unverified old bytes.
-- Recollect each previously published source window after this migration.
ALTER TABLE open_supplementary_fact ADD COLUMN payload_hash VARCHAR(64) NULL;
