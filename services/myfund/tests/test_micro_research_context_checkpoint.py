"""Short histories compact before the durable protocol count cap is reached.

One synthesized checkpoint replaces hundreds of model/database iterations. The
real generation loop, SQLite checkpoint transaction and worker takeover run;
model callbacks are deterministic and no browser or provider is contacted.
"""
import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import config, micro_research_generation as generation
from app import micro_research_store as store
from app.db import get_conn
from app.micro_research_config import MicroResearchLimits
from app.micro_research_context import (
    COMPACT_MESSAGE_THRESHOLD, MAX_CONTEXT_MESSAGES, SUMMARY_MARKER,
    SUMMARY_SYSTEM, conversation_units,
)
from app.micro_research_session import validate_checkpoint_messages
from app.micro_research_tools import MicroWorkspace


def short_history(rounds):
    result = [{"role": "system", "content": "Trusted system policy"},
              {"role": "user", "content": "Original authoritative research request"}]
    for index in range(rounds):
        identifier = f"read-{index}"
        result.extend([
            {"role": "assistant", "content": "", "reasoning_content": f"decision-{index}",
             "tool_calls": [{"id": identifier, "type": "function", "function": {
                 "name": "invstbot_session_state", "arguments": '{"section":"files"}'}}]},
            {"role": "tool", "tool_call_id": identifier, "content": '{"ok":true}'},
        ])
    return result


@pytest.mark.parametrize("rounds", [749, 997])
def test_low_character_history_compacts_in_generator_and_survives_durable_takeover(tmp_path, monkeypatch, rounds):
    monkeypatch.setattr(config, "DB_ENGINE", "sqlite")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "session.db"))
    monkeypatch.setattr(config, "MICRO_RESEARCH_DIR", tmp_path / "work", raising=False)
    limits = MicroResearchLimits(max_calls=1000)
    monkeypatch.setattr(store, "get_micro_research_limits", lambda: limits)
    monkeypatch.setattr("app.micro_research_quality_config.get_micro_research_quality", lambda: {"vision_mode": "off"})
    monkeypatch.setattr("app.micro_research_validation.browser_preflight", lambda: {"ok": True})
    monkeypatch.setattr("app.agent_runtime._resolve_max_tokens", lambda _key: 2048)
    monkeypatch.setattr(generation, "resolve_mybot_model", lambda *_args, **_kwargs: SimpleNamespace(key="mybot_flash"))
    monkeypatch.setattr(generation, "gate_generation", lambda *_args: None)
    with get_conn() as conn:
        conn.executescript("CREATE TABLE user(id INTEGER PRIMARY KEY); INSERT INTO user VALUES(1);")
    app = store.create_app(1, "Research", "Original authoritative research request")
    run = store.create_run(1, app["id"])
    first = store.claim_coding_session(1, app["id"], run["id"])
    ws = MicroWorkspace(Path(first["workspace"]), run_id=run["id"])
    ws._write("index.html", "committed source bytes")
    original = short_history(rounds)
    original_copy = copy.deepcopy(original)
    assert COMPACT_MESSAGE_THRESHOLD <= len(original) < MAX_CONTEXT_MESSAGES
    assert len(json.dumps(original, ensure_ascii=False)) < int(limits.max_context_chars * 0.75)
    validate_checkpoint_messages(original)
    # The independent ledger must remain authoritative across both compaction
    # and takeover. The long transcript is inserted in one checkpoint.
    booking = store.reserve_model_call(1, app["id"], run["id"], first["worker"], {
        "input_estimate": 100, "max_output_tokens": 1000, "kind": "coding", "model_key": "mybot_flash"})
    store.complete_model_call(1, app["id"], run["id"], first["worker"], booking["call_index"],
                              {"input_tokens": 100, "output_tokens": 50, "cached_input_tokens": 0})
    store.checkpoint_coding_session(1, app["id"], run["id"], first["worker"], state={
        "schema_version": 1, "messages": original, "workspace_state": ws.export_session_state(),
        "model_key": "mybot_flash", "calls_used": 0, "usage": {},
    }, workspace=ws)
    assert store.release_coding_session(1, app["id"], run["id"], first["worker"])
    claim = store.claim_coding_session(1, app["id"], run["id"])
    assert claim["resumed"] and claim["state"]["calls_used"] == 1
    calls = []

    async def model(_model, messages, **kwargs):
        calls.append((copy.deepcopy(messages), copy.deepcopy(kwargs)))
        if messages[0]["content"] == SUMMARY_SYSTEM:
            return {"content": json.dumps({"decisions": ["Keep the original research request"],
                    "completed": ["Inspect current files"], "pending": ["Finish implementation"], "cautions": []}),
                    "usage": {"input_tokens": 10, "output_tokens": 10, "cached_input_tokens": 0}}
        # Interrupt only after the real generator has committed the compacted
        # state and made its next coding call. Takeover must recover that state.
        validate_checkpoint_messages(messages)
        assert len(messages) < COMPACT_MESSAGE_THRESHOLD
        raise asyncio.CancelledError

    monkeypatch.setattr(generation, "chat_completion", model)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(generation._generate_claimed_app(1, app["id"], run["id"], claim))
    assert len(calls) == 2
    assert calls[0][0][0]["content"] == SUMMARY_SYSTEM
    compacted = calls[1][0]
    assert compacted[:2] == original[:2]
    assert compacted[2]["role"] == "user" and compacted[2]["content"].startswith(SUMMARY_MARKER)
    assert all(len(unit) == 2 for unit in conversation_units(compacted[3:]))
    assert compacted[-2]["reasoning_content"] == f"decision-{rounds - 1}"
    assert original == original_copy
    recovered = store.claim_coding_session(1, app["id"], run["id"])
    assert recovered["resumed"] and recovered["deadline"] == first["deadline"]
    assert recovered["state"]["messages"] == compacted
    assert recovered["state"]["compaction"]["count"] == 1
    assert recovered["state"]["calls_used"] == 3  # old call, summary, interrupted coding
    assert recovered["state"]["usage"] == {"input_tokens": 110, "output_tokens": 60, "cached_input_tokens": 0}
    assert recovered["reserved"]["input_tokens"] > 0 and recovered["reserved"]["output_tokens"] == 2048
    validate_checkpoint_messages(recovered["state"]["messages"])
    resumed_ws = MicroWorkspace(Path(recovered["workspace"]), run_id=run["id"])
    resumed_ws.restore_session_state(recovered["state"]["workspace_state"])
    assert resumed_ws._files() == {"index.html": "committed source bytes"}
    assert not resumed_ws._reports


def test_count_threshold_leaves_room_for_a_full_maximum_tool_round():
    # At most 32 tool results and their assistant call can be added after the
    # last iteration that was below the trigger; its checkpoint remains valid.
    below = short_history((COMPACT_MESSAGE_THRESHOLD - 3) // 2)
    calls = [{"id": f"parallel-{index}", "type": "function", "function": {
        "name": "invstbot_session_state", "arguments": '{"section":"files"}'}} for index in range(32)]
    full_round = [{"role": "assistant", "content": "", "tool_calls": calls},
                  *[{"role": "tool", "tool_call_id": call["id"], "content": '{}'} for call in calls]]
    assert len(below) < COMPACT_MESSAGE_THRESHOLD
    after = [*below, *full_round]
    assert COMPACT_MESSAGE_THRESHOLD <= len(after) <= MAX_CONTEXT_MESSAGES
    validate_checkpoint_messages(after)
    assert len(conversation_units(after)[-1]) == 33
