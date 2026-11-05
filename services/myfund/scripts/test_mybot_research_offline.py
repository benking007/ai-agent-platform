"""Reproducible MyBot regression with a disposable SQLite DB and no network.

Run with the backend's development Python environment. Optional positional
arguments replace the default unittest module list. Failures remain failures;
the two documented legacy date-contract failures are not silently excluded.
"""
from __future__ import annotations

import io
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from unittest.mock import patch

MODULES = [
    "test_mybot_context_metrics",
    "test_mybot_history_working_set",
    "test_mybot_context_working_set",
    "test_mybot_read_replay_pipeline",
    "test_runtime_shutdown", "test_runtime_shutdown_lifespan", "test_ext_watch_shutdown",
    "test_background_tasks", "test_runtime_components", "test_schema_migrations", "test_schema_migration_reconciliation",
    "test_mybot_tool_clearing", "test_mybot_tool_results", "test_mybot_child_result_bypass",
    "test_mybot_transcript_compaction", "test_mybot_transcript_store", "test_mybot_context_pipeline",
    "test_mybot_public_response", "test_mybot_output_badcase", "test_mybot_public_delivery",
    "test_mybot_library_public", "test_mybot_library_diagnostics", "test_mybot_stream_publication", "test_mybot_public_edge_paths",
    "test_mybot_progress", "test_mybot_peer_thread",
    "test_mybot_search", "test_mybot_account_profile",
    "test_mybot_local_catalog", "test_mybot_page_context", "test_mybot_page_session_context",
    "test_mybot_page_context_integration", "test_mybot_library_page_read", "test_mybot_history", "test_mybot_partial_continuity",
    "test_mybot_session", "test_bot_skills", "test_mybot_model_policy", "test_mybot_aux_model_policy",
    "test_mybot_model_stream", "test_mybot_runtime_budget", "test_mybot_request_context",
    "test_agent_runtime", "test_agent_tools", "test_agent_summary", "test_mybot_source_quality", "test_agent_harness", "test_agent_orchestrator",
    "test_chat_orchestration_m2", "test_orchestration_core", "test_report_quality",
    "test_report_output_format", "test_guide_bundle", "test_guides_files", "test_h3_skills",
    "test_skills_files", "test_mybot_research", "test_mybot_research_outcome", "test_mybot_research_state", "test_research_findings",
    "test_mybot_research_historical_scope", "test_mybot_research_main_recovery",
    "test_mybot_research_budget_diagnostics", "test_report_contract_publication",
    "test_mybot_compaction_handoff",
    "test_mybot_large_result_reference", "test_mybot_context_overflow", "test_mybot_context_overflow_recovery",
    "test_research_model", "test_research_evidence", "test_mybot_page_shares", "test_mybot_task_gate",
    "test_mybot_delete", "test_automation_orchestrator", "test_orchestrator_run_isolate",
    "test_mybot_turn_controller", "test_mybot_turn_executor", "test_mybot_turn_integration", "test_mybot_turn_context", "test_mybot_turn_review",
    "test_mybot_run_reliability", "test_mybot_runtime_hotpaths", "test_mybot_legacy_cancel", "test_mybot_cancel_schedule", "test_mybot_event_threads", "test_mybot_user_events", "test_mybot_runs_page", "test_mybot_stream_compaction", "test_mybot_stream_hotpath", "test_mybot_schedule_wake_routing",
]
EXCLUDED = {"test_agent_tools.TestHandlersLocal.test_web_fetch_streams_and_caps_response_bytes"}


def _offline_tests(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _offline_tests(test)
        elif test.id() not in EXCLUDED:
            yield test


def main() -> int:
    backend = Path(__file__).resolve().parents[1]
    for path in (backend, backend / "tests", backend / "app" / "tests"):
        sys.path.insert(0, str(path))
    # Silence routine output without defeating assertLogs regressions.
    logging.getLogger().setLevel(logging.CRITICAL)
    modules = sys.argv[1:] or MODULES
    started = time.monotonic()
    temp_root = "/private/tmp" if Path("/private/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="mybot-offline-review.", dir=temp_root) as directory, ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {
            "TMPDIR": directory, "DB_ENGINE": "sqlite", "DB_PATH": str(Path(directory) / "review.db"),
            "MYFUND_SESSIONS_DIR": str(Path(directory) / "sessions"), "MYFUND_DISABLE_DOTENV": "1",
            "MYFUND_UPLOAD_DIR": str(Path(directory) / "uploads"),
            "MYFUND_ARTIFACTS_ROOT": str(Path(directory) / "workspaces"),
            "MYFUND_ALLOW_DEV_SECRET": "1", "MYFUND_ALLOW_LEGACY_REGISTER": "1",
            "JWT_SECRET": "offline-regression-synthetic-secret-20261031",
            "MYFUND_AGIM_ENABLED": "0", "MYFUND_SCHEDULER_ENABLED": "0", "MYFUND_IFUND_MCP_ENABLED": "0",
            "MYBOT_HISTORY_SUMMARY_LLM": "0",
            # Legacy regression fixtures intentionally retain their V1 path.
            # V2 suites opt in explicitly and exercise both flag states.
            "MYBOT_WORK_TURN_ENABLED": "0",
        }))
        # Also cover libraries consulting tempfile rather than TMPDIR directly.
        stack.enter_context(patch.object(tempfile, "tempdir", directory))
        for target in ("socket.socket.connect", "socket.socket.connect_ex", "socket.socket.bind", "subprocess.Popen"):
            stack.enter_context(patch(target, side_effect=AssertionError("offline regression forbids network/subprocess")))
        suite = unittest.TestSuite(_offline_tests(unittest.defaultTestLoader.loadTestsFromNames(modules)))
        stream = io.StringIO()
        result = unittest.TextTestRunner(stream=stream, verbosity=1).run(suite)
    report = {
        "modules": modules, "tests_run": result.testsRun, "failures": len(result.failures),
        "errors": len(result.errors), "skipped": len(result.skipped),
        "excluded_network_cases": sorted(EXCLUDED), "duration_sec": round(time.monotonic() - started, 3),
        "failure_details": [{"id": test.id(), "trace": trace} for test, trace in result.failures],
        "error_details": [{"id": test.id(), "trace": trace} for test, trace in result.errors],
        "skip_details": [{"id": test.id(), "reason": reason} for test, reason in result.skipped],
        "runner_output": stream.getvalue(),
    }
    print(json.dumps(report, ensure_ascii=False))
    return int(not result.wasSuccessful())


if __name__ == "__main__":
    raise SystemExit(main())
