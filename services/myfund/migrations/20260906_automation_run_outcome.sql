-- Additive report outcome semantics.  The legacy status column remains
-- unchanged so historical success rows continue to map to success.
ALTER TABLE automation_run
    ADD COLUMN outcome_status VARCHAR(16) NULL,
    ADD COLUMN report_quality_score DOUBLE NULL,
    ADD COLUMN report_quality_band VARCHAR(16) NULL;
