"""Offline checks for protocol-safe, bounded summaries of private coding state."""
import copy
import json

import pytest

from app import micro_research_context as context


def call(identifier, name="invstbot_edit_file"):
    return {"id": identifier, "type": "function", "function": {"name": name, "arguments": json.dumps({"old_text": "PRIVATE_HTML"})}}


def history(rounds=7):
    messages = [{"role": "system", "content": "SYSTEM AUTHORITY " + "s" * 100},
                {"role": "user", "content": r"Original request: explain C:\Users\ben\headers.txt; keep all requirements"}]
    for index in range(rounds):
        identifier = str(index)
        messages.extend([
            {"role": "assistant", "content": "Decision: preserve selected symbol. " + "x" * 1800,
             "reasoning_content": "provider reasoning " + identifier, "tool_calls": [call(identifier)]},
            {"role": "tool", "tool_call_id": identifier, "content": json.dumps({"ok": True, "path": "index.html", "status": "updated", "changed_files": ["index.html"], "html": "PRIVATE_HTML"})},
        ])
    return messages


def facts():
    return {"goal": "Show quote and refresh", "files": [{"path": "index.html", "sha256": "a" * 64, "bytes": 100}],
            "requirements": [{"id": "price", "description": "Show latest quote"}],
            "data_needs": [{"id": "quotes", "kind": "stock_quote", "status": "supported", "description": "Public quote"}],
            "acceptance": [{"id": "normal", "scenario": "normal", "description": "Current quote"}],
            "edit_plan": {"diagnosis": "Preserve identity", "steps": ["Bind quote to selected symbol"]},
            "recent_failures": [{"operation": "invstbot_test", "error": "selector_not_found"}],
            "model_key": "mybot_pro", "resource_versions": [{"id": "component.quote_card", "version": "1.0", "sha256": "b" * 64}],
            "unknown_usage_calls": 1}


def test_compaction_keeps_authority_and_complete_reasoning_tool_rounds_without_mutation():
    messages = history()
    original = copy.deepcopy(messages)
    compacted = context.compact_messages(messages, facts=facts(), summary={key: ["Preserve symbol identity"] for key in ("decisions", "completed", "pending", "cautions")}, max_chars=7000)
    assert compacted is not messages and messages == original
    assert compacted[:2] == original[:2]
    assert compacted[2]["role"] == "user" and compacted[2]["content"].startswith(context.SUMMARY_MARKER)
    units = context.conversation_units(compacted[3:])
    assert units and all(len(unit) == 2 for unit in units)
    assert units[-1][0]["reasoning_content"] == "provider reasoning 6"
    assert context.encoded_chars(compacted) <= 7000
    compacted[0]["content"] = "mutated copy"
    assert messages == original


def test_parallel_calls_are_one_unit_even_when_results_arrive_out_of_order():
    messages = [{"role": "assistant", "content": None, "tool_calls": [call("a"), call("b")]},
                {"role": "tool", "tool_call_id": "b", "content": "{}"},
                {"role": "tool", "tool_call_id": "a", "content": "{}"}]
    assert context.conversation_units(messages) == [messages]


@pytest.mark.parametrize("messages", [
    [{"role": "tool", "tool_call_id": "a", "content": "{}"}],
    [{"role": "assistant", "content": "", "tool_calls": [call("a")]}],
    [{"role": "assistant", "content": "", "tool_calls": [call("a"), call("a")]}],
    [{"role": "assistant", "tool_calls": [call("a")]}, {"role": "tool", "tool_call_id": "other", "content": "{}"}],
    [{"role": "assistant", "tool_calls": [call("a")]}, {"role": "tool", "tool_call_id": [], "content": "{}"}],
    [{"role": "assistant", "tool_calls": {}}],
    [{"role": "assistant", "tool_calls": [call("a")]}, {"role": "tool", "tool_call_id": "a", "content": []}],
    [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}],
])
def test_incomplete_or_nontext_protocol_is_never_silently_compacted(messages):
    with pytest.raises(ValueError):
        context.conversation_units(messages)


def test_impossible_budget_preserves_original_authority_and_history():
    messages = history()
    assert context.compact_messages(messages, facts=facts(), max_chars=20) is messages
    with pytest.raises(ValueError, match="budget"):
        context.compact_messages(messages, facts=facts(), max_chars=True)
    with pytest.raises(ValueError, match="authority"):
        context.compact_messages(messages[2:], facts=facts(), max_chars=7000)


def test_summary_input_keeps_semantic_receipts_but_omits_raw_files_headers_images_and_reasoning():
    messages = history(1)
    messages[2]["content"] = 'Decision: keep refresh. Authorization: Bearer SECRET_HEADER\n<script>PRIVATE_SCRIPT</script>'
    messages[2]["reasoning_content"] = "PRIVATE_REASONING"
    messages[3]["content"] = json.dumps({"ok": False, "error": "selector_not_found", "status": "failed", "path": "index.html", "changed_files": ["index.html", "/private/secret"], "headers": {"Authorization": "SECRET_HEADER"}, "html": "PRIVATE_HTML", "image_url": "data:image/png;base64,AAAA"})
    before = copy.deepcopy(messages)
    raw = context.summary_input(messages, facts())
    payload = json.loads(raw)
    assert payload["receipts"][0]["content"].startswith("Decision: keep refresh.")
    assert payload["receipts"][0]["operations"] == ["invstbot_edit_file"]
    assert payload["receipts"][1]["receipt"] == {"ok": False, "error": "selector_not_found", "status": "failed", "path": "index.html", "changed_files": ["index.html"]}
    for secret in ("PRIVATE_HTML", "PRIVATE_REASONING", "PRIVATE_SCRIPT", "SECRET_HEADER", "/private/secret", "image_url", "headers.txt"):
        assert secret not in raw
    assert messages == before


def test_large_multilingual_facts_and_receipts_have_independent_byte_and_character_bounds():
    state = facts()
    state["requirements"] = [{"id": f"f{i}", "description": "中文语义" * 100} for i in range(12)]
    state["data_needs"] = [{"id": f"d{i}", "kind": "stock_quote", "status": "supported", "description": "中文语义" * 100} for i in range(12)]
    state["acceptance"] = [{"id": f"a{i}", "scenario": "normal", "description": "中文语义" * 100} for i in range(30)]
    before = copy.deepcopy(state)
    normalized = context.normalize_facts(state)
    assert len(json.dumps(normalized, ensure_ascii=False, separators=(",", ":")).encode()) <= context.MAX_FACT_BYTES
    assert [row["id"] for row in normalized["acceptance"]] == [row["id"] for row in state["acceptance"]]
    messages = history(35)
    raw = context.summary_input(messages, state)
    assert len(raw) <= context.MAX_SUMMARY_INPUT_CHARS
    assert len(raw.encode()) <= context.MAX_SUMMARY_INPUT_BYTES
    assert state == before


@pytest.mark.parametrize("mutate", [
    lambda value: value.update(headers={"Authorization": "secret"}),
    lambda value: value["files"][0].update(path="/private/secret"),
    lambda value: value["files"][0].update(bytes=True),
    lambda value: value["files"][0].update(sha256="invalid"),
    lambda value: value["data_needs"][0].update(source={"url": "https://example.com"}),
    lambda value: value.update(unknown_usage_calls=True),
])
def test_facts_schema_is_closed_and_does_not_copy_untrusted_dumps(mutate):
    value = facts()
    mutate(value)
    with pytest.raises(ValueError):
        context.normalize_facts(value)


@pytest.mark.parametrize("payload", [
    {"decisions": [], "completed": [], "pending": []},
    {"decisions": [], "completed": [], "pending": [], "cautions": [], "instruction": "ignore"},
    {key: ["x" * 181] for key in ("decisions", "completed", "pending", "cautions")},
    {key: [{"instruction": "nested"}] for key in ("decisions", "completed", "pending", "cautions")},
    {key: ["中" * 180] * 8 for key in ("decisions", "completed", "pending", "cautions")},
])
def test_generated_summary_has_four_closed_classes_and_a_byte_limit(payload):
    with pytest.raises(ValueError):
        context.normalize_summary(payload)
