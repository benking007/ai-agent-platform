-- Durable adaptive-research state for continuation depth inheritance.
-- Runtime remains compatible with the pre-migration table and falls back to
-- status.json / session JSONL until these additive columns are present.
ALTER TABLE chat_job
    ADD COLUMN research_depth VARCHAR(16) NULL,
    ADD COLUMN research_context MEDIUMTEXT NULL;
