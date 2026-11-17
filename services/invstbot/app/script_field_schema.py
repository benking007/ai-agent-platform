"""Script discovery DDL shared by both init_db schema paths."""


def script_field_ddl(mysql: bool) -> str:
    # Field paths and script keys are case sensitive, as in Python dictionaries.
    options = (
        " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin" if mysql else ""
    )
    return f"""
CREATE TABLE IF NOT EXISTS script_field_cache (
    script_key VARCHAR(64) NOT NULL,
    path VARCHAR(128) NOT NULL,
    type VARCHAR(16) NOT NULL,
    sample VARCHAR(200),
    updated_at DOUBLE NOT NULL,
    PRIMARY KEY (script_key, path)
){options};
"""
