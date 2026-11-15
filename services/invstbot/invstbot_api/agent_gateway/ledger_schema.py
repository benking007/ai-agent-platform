"""Offline migration DDL. Runtime repositories never invoke these helpers."""
from pathlib import Path


def sqlite_ledger_schema():
    return """
CREATE TABLE IF NOT EXISTS invstbot_model_root_hold (
 run_id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, bot_id INTEGER NOT NULL,
 final_model_key TEXT NOT NULL, prices_json TEXT NOT NULL,
 held_points INTEGER NOT NULL CHECK(held_points>=0),
 required_points INTEGER NOT NULL CHECK(required_points>=0),
 status TEXT NOT NULL CHECK(status IN ('held','deficit','consumed','released')),
 updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_invstbot_root_hold_account ON invstbot_model_root_hold(user_id);
CREATE INDEX IF NOT EXISTS idx_invstbot_root_hold_active ON invstbot_model_root_hold(status,run_id);
CREATE TABLE IF NOT EXISTS invstbot_model_attempt (
 http_attempt_id TEXT PRIMARY KEY COLLATE BINARY,
 user_id INTEGER NOT NULL, bot_id INTEGER NOT NULL, run_id INTEGER NOT NULL,
 execution_id TEXT NOT NULL, fencing_token INTEGER NOT NULL,
 model_step_id TEXT NOT NULL, model_call_id TEXT NOT NULL,
 request_sha256 TEXT NOT NULL, model_key TEXT NOT NULL,
 budget_phase TEXT NOT NULL, stage TEXT NOT NULL,
 requested_input INTEGER NOT NULL, requested_output INTEGER NOT NULL,
 final_projection_input INTEGER NOT NULL, budget_attempt_id TEXT NOT NULL,
 reserved_input INTEGER NOT NULL, reserved_output INTEGER NOT NULL,
 held_points INTEGER NOT NULL CHECK(held_points>=0),
 pricing_json TEXT NOT NULL, price_version TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('reserved','sending','unknown','settled','released')),
 actual_input INTEGER, actual_output INTEGER, cached_input INTEGER,
 total_points INTEGER NOT NULL DEFAULT 0,
 settlement_revision INTEGER NOT NULL DEFAULT 0,
 provider_request_id TEXT NOT NULL DEFAULT '', provider_outcome TEXT,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_invstbot_attempt_account ON invstbot_model_attempt(user_id,status);
CREATE INDEX IF NOT EXISTS idx_invstbot_attempt_run ON invstbot_model_attempt(run_id,http_attempt_id);
CREATE TABLE IF NOT EXISTS invstbot_model_settlement (
 http_attempt_id TEXT NOT NULL COLLATE BINARY, revision INTEGER NOT NULL,
 receipt_sha256 TEXT NOT NULL, usage_json TEXT NOT NULL,
 total_points INTEGER NOT NULL, posted_delta INTEGER NOT NULL,
 provider_request_id TEXT NOT NULL, provider_outcome TEXT NOT NULL,
 created_at TEXT NOT NULL,
 PRIMARY KEY(http_attempt_id,revision),
 FOREIGN KEY(http_attempt_id) REFERENCES invstbot_model_attempt(http_attempt_id)
);
"""


def mysql_ledger_schema():
    return (Path(__file__).resolve().parents[2] / "migrations" / "20261114_agim_model_ledger.sql").read_text()
