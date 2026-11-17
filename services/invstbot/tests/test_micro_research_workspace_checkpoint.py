"""Private workspace takeover retains obligations, never cached green results."""
import asyncio
import copy
import json

import pytest

from app import micro_research_tools as tools
from app.micro_research_requirements import normalize_requirements
from app.micro_research_validation import MicroPolicyError
from micro_p1_fixtures import requirements_plan

MANIFEST = {"schema_version": 1, "title": "Quote", "summary": "Public quote", "entry": "index.html", "layout": "adaptive", "permissions": ["quote"]}
HTML = '<!doctype html><html><head><title>Quote</title></head><body><h1>Quote</h1><p id="price">Loading</p><button id="refresh">Refresh</button></body></html>'
FILES = {"manifest.json": json.dumps(MANIFEST), "index.html": HTML}
ORIGINAL = r"Build a quote panel; explain C:\Users\ben\headers.txt without reading that file."


def workspace(path, *, obligations=True, edit_only=True):
    requirements = normalize_requirements(requirements_plan(), original_request=ORIGINAL) if obligations else None
    ws = tools.MicroWorkspace(path, edit_only=edit_only, requirements=requirements)
    ws.install_saved_package(FILES)
    return ws


def inspect_and_plan(ws):
    for name in FILES:
        assert asyncio.run(ws.execute("invstbot_read_file", {"path": name}))["ok"]
    assert asyncio.run(ws.execute("invstbot_plan_edit", {"diagnosis": "Preserve quote identity and refresh", "steps": ["Adjust layout only"]}))["ok"]


def source_proofs(ws):
    ws.record_source_verification("web_read", {"url": "https://example.com/public"}, {"text": "PRIVATE_EXTERNAL_BODY", "read_only": True})
    ws.record_source_verification("mcp_read", {"server": "approved", "tool": "read", "arguments": {"headers": {"Accept": "application/json"}}},
                                  {"server": "approved", "tool": "read", "read_only": True, "content": [{"type": "text", "text": "PRIVATE_MCP_BODY"}]})


def test_takeover_preserves_requirements_suite_plan_current_assertions_and_source_receipts(tmp_path, monkeypatch):
    original = workspace(tmp_path / "original")
    inspect_and_plan(original)
    source_proofs(original)
    fingerprint = original.fingerprint()
    current = [{"selector": "#price", "text_contains": "expected quote"}]
    original._assertions = {fingerprint: {"test": current}, "a" * 64: {"test": [{"selector": "#old"}]}}
    original._reports = {"test": {"ok": True, "fingerprint": fingerprint}, "visual_qa": {"ok": True, "fingerprint": fingerprint},
                         "visual_review": {"image_url": "data:image/png;base64,PRIVATE_PNG", "screenshot": "PRIVATE_SCREENSHOT"}}
    original.headers = {"Authorization": "PRIVATE_WORKSPACE_HEADER"}
    exported = original.export_session_state()
    serialized = json.dumps(exported)
    assert str(original.root) not in serialized
    for secret in ("PRIVATE_EXTERNAL_BODY", "PRIVATE_MCP_BODY", "PRIVATE_WORKSPACE_HEADER", "PRIVATE_PNG", "PRIVATE_SCREENSHOT", "image_url"):
        assert secret not in serialized
    assert exported["requirements"]["original_request"] == ORIGINAL
    assert exported["verified_sources"][1]["source"]["arguments"]["headers"] == {"Accept": "application/json"}
    restored = workspace(tmp_path / "restored", obligations=False)
    restored._reports["test"] = {"ok": True}
    restored.restore_session_state(exported)
    assert restored.export_session_state() == exported
    assert restored.requirements == original.requirements
    assert restored.acceptance_suite == original.acceptance_suite
    assert restored.edit_plan == original.edit_plan and restored.edit_inspected
    assert restored._assertions == {fingerprint: {"test": current}}
    assert not restored._reports
    with pytest.raises(MicroPolicyError, match="self_test_not_green"):
        restored.assert_green()
    seen = []
    async def browser(*_args, **kwargs):
        seen.append(kwargs["assertions"])
        return {"ok": False, "errors": ["assertion_failed"]}
    monkeypatch.setattr(tools, "run_browser_check", browser)
    result = asyncio.run(restored.execute("invstbot_test", {}))
    assert seen == [current] and not result["ok"]
    exported["requirements"]["goal"] = "mutate caller copy"
    assert restored.requirements["goal"] == original.requirements["goal"]


@pytest.mark.parametrize("mutate", [
    lambda state: state.update(schema_version=True),
    lambda state: state.update(fingerprint="a" * 64),
    lambda state: state.update(workspace="/private/secret"),
    lambda state: state.update(image_url="data:image/png;base64,AAAA"),
    lambda state: state.update(read_paths=["/private/secret"]),
    lambda state: state.update(inspected_paths=["index.html", "index.html"]),
    lambda state: state.update(edit_plan={"diagnosis": "change", "steps": []}),
    lambda state: state.update(verified_sources=[{"method": "web_read", "scope": "write", "source": {"url": "https://example.com"}, "result_fingerprint": "a" * 64}]),
    lambda state: state.update(assertions={"test": [{"selector": "#price", "visible": "yes"}]}),
    lambda state: state.update(assertions={"unknown": []}),
    lambda state: state.update(assertion_quota_exceeded=1),
    lambda state: state["requirements"]["functions"][0].update(description="Silently replace obligation"),
    lambda state: state["acceptance_suite"]["cases"].pop(),
])
def test_restore_rejects_invalid_state_atomically_without_erasing_existing_obligations_or_reports(tmp_path, mutate):
    ws = workspace(tmp_path / "run")
    inspect_and_plan(ws)
    source_proofs(ws)
    before = ws.export_session_state()
    reports = {"test": {"ok": False, "fingerprint": ws.fingerprint(), "errors": ["must fix"]}}
    ws._reports = copy.deepcopy(reports)
    state = copy.deepcopy(before)
    mutate(state)
    with pytest.raises((ValueError, MicroPolicyError, TypeError)):
        ws.restore_session_state(state)
    assert ws.export_session_state() == before
    assert ws._reports == reports


def test_restoring_another_artifact_fails_even_when_filenames_are_identical(tmp_path):
    original = workspace(tmp_path / "original")
    state = original.export_session_state()
    changed = workspace(tmp_path / "changed", edit_only=False)
    assert asyncio.run(changed.execute("invstbot_edit_file", {"path": "index.html", "old_text": "<h1>Quote", "new_text": "<h1>Changed"}))["ok"]
    with pytest.raises(MicroPolicyError, match="artifact_mismatch"):
        changed.restore_session_state(state)


@pytest.mark.parametrize("quota_flag,sentinel", [(True, []), (False, None)])
def test_takeover_preserves_assertion_quota_failures_instead_of_turning_them_into_empty_success(tmp_path, monkeypatch, quota_flag, sentinel):
    original = workspace(tmp_path / "original")
    original._assertions[original.fingerprint()] = {"test": sentinel}
    original._assertion_quota_exceeded = quota_flag
    restored = workspace(tmp_path / "restored", obligations=False)
    restored.restore_session_state(original.export_session_state())
    async def forbidden(*_args, **_kwargs):
        raise AssertionError("Quota failure must not run a reduced browser assertion suite")
    monkeypatch.setattr(tools, "run_browser_check", forbidden)
    result = asyncio.run(restored.execute("invstbot_test", {}))
    assert not result["ok"] and result["errors"] == ["assertion_quota_exceeded"]


def test_checkpoint_size_is_bounded_before_commit_and_export_contains_only_allowlisted_fields(tmp_path):
    ws = workspace(tmp_path / "run")
    before = ws.export_session_state()
    assert set(before) == {"schema_version", "fingerprint", "requirements", "acceptance_suite", "read_paths", "inspected_paths", "edit_plan", "verified_sources", "assertions", "assertion_quota_exceeded"}
    huge = copy.deepcopy(before)
    huge["assertions"] = {"test": [{"selector": "#price", "text_contains": "x" * (256 * 1024)}]}
    with pytest.raises(MicroPolicyError, match="capacity_exceeded"):
        ws.restore_session_state(huge)
    assert ws.export_session_state() == before
    ws._assertions[ws.fingerprint()] = huge["assertions"]
    with pytest.raises(MicroPolicyError, match="capacity_exceeded"):
        ws.export_session_state()


def test_incomplete_new_workspace_can_checkpoint_without_fabricating_saved_files(tmp_path):
    ws = tools.MicroWorkspace(tmp_path / "incomplete")
    assert asyncio.run(ws.execute("invstbot_write_file", {"path": "index.html", "content": HTML}))["ok"]
    state = ws.export_session_state()
    restored = tools.MicroWorkspace(ws.root)
    restored.restore_session_state(state)
    assert restored.export_session_state() == state and not restored._reports
