"""Offline v1 wire-contract tests; no service, DB, provider or user credentials.

Run with the dependency set in contracts/harness/v1/requirements-test.txt.
These tests validate serialization and shape, not runtime authorization.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator, FormatChecker
import pytest
from referencing import Registry, Resource


ROOT = Path(__file__).resolve().parents[3]
CONTRACT = ROOT / "contracts/harness/v1"
SCHEMA = json.loads((CONTRACT / "schema.json").read_text())
OPENAPI = json.loads((CONTRACT / "openapi.json").read_text())
MANIFEST = json.loads((CONTRACT / "fixtures/manifest.json").read_text())["fixtures"]
REGISTRY = Registry().with_resource(SCHEMA["$id"], Resource.from_contents(SCHEMA))
FORMATS = FormatChecker()


@FORMATS.checks("date-time", raises=ValueError)
def utc_milliseconds(value):
    # jsonschema's RFC3339 checker is optional. The wire contract deliberately
    # accepts only UTC milliseconds; never silently skip calendar validation.
    if not isinstance(value, str):
        return True
    datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
    return True


FIXTURES = {
    item["path"].removesuffix(".json"): (
        item["schema"], json.loads((CONTRACT / "fixtures" / item["path"]).read_text())
    )
    for item in MANIFEST
}


def validator(name):
    return Draft202012Validator(
        {"$ref": f'{SCHEMA["$id"]}#/$defs/{name}'},
        registry=REGISTRY,
        format_checker=FORMATS,
    )


def fixture(name):
    return deepcopy(FIXTURES[name][1])


def rejects(name, value):
    assert not validator(name).is_valid(value), f"{name} accepted invalid wire data"


def walk(value):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def test_schema_is_valid_2020_12_and_catalog_requires_named_definition():
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    # Accidentally validating the catalog itself must not silently accept anything.
    assert not Draft202012Validator(SCHEMA).is_valid({"anything": True})


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_positive_fixtures(name):
    schema_name, value = FIXTURES[name]
    validator(schema_name).validate(value)


def test_retirement_is_an_explicit_conditional_control_with_checkpoint_cas():
    original = fixture('execution.control')
    validator('Control').validate(original)
    retired = fixture('execution.control.retire')
    validator('Control').validate(retired)
    missing = deepcopy(retired); missing.pop('session_retirement')
    rejects('Control', missing)
    original['session_retirement'] = retired['session_retirement']
    rejects('Control', original)
    for key in ('session_id', 'expected_session_revision', 'expected_checkpoint'):
        missing = deepcopy(retired); missing['session_retirement'].pop(key)
        rejects('Control', missing)
    retired['session_retirement']['expected_checkpoint'] = None
    validator('Control').validate(retired)


def test_retirement_is_feature_negotiated_and_does_not_require_old_pools_to_offer_it():
    old = fixture('execution.capabilities')
    validator('Capabilities').validate(old)
    new = deepcopy(old); new['features'].append('session-retirement')
    validator('Capabilities').validate(new)
    new['features'].append('arbitrary-retirement')
    rejects('Capabilities', new)


@pytest.mark.parametrize('code', ['session-retired', 'object-retired', 'retention-blocked'])
def test_retention_errors_cannot_expose_raw_context(code):
    value = fixture('error.' + code)
    validator('Error').validate(value)
    value['error']['details'] = {'raw_context': 'private'}
    rejects('Error', value)


def test_fixture_manifest_has_no_unvalidated_files_or_duplicate_paths():
    paths = [item["path"] for item in MANIFEST]
    assert len(set(paths)) == len(paths)
    assert set(paths) == {
        p.name for p in (CONTRACT / "fixtures").glob("*.json") if p.name != "manifest.json"
    }
    assert all(item["schema"] in SCHEMA["$defs"] for item in MANIFEST)


@pytest.mark.parametrize("name", sorted(FIXTURES))
@pytest.mark.parametrize("secret", ["api_key", "authorization", "provider_url", "cookie"])
def test_wire_envelopes_reject_unknown_credential_and_transport_fields(name, secret):
    schema_name, value = deepcopy(FIXTURES[name])
    value[secret] = "test-only-injection"
    rejects(schema_name, value)


@pytest.mark.parametrize("name", [
    "execution.create", "execution.control", "execution.authorization", "claims.execution",
    "tool.call", "model.call", "model.receipt", "model.payload", "plan.result",
])
def test_required_fields_are_not_implicitly_optional(name):
    schema_name, value = FIXTURES[name]
    for field in SCHEMA["$defs"][schema_name]["required"]:
        broken = deepcopy(value)
        del broken[field]
        rejects(schema_name, broken)


@pytest.mark.parametrize("schema_name,value", [
    ("DecimalId", 901), ("DecimalId", "0"), ("DecimalId", "01"),
    ("DecimalId", "-1"), ("Id", "../../other-user"), ("Id", "https://example.test/key"),
    ("Id", ""), ("UUID", "execution-1"), ("SHA256", "A" * 64),
    ("Nonce", "short"), ("Nonce", "A" * 42),
    ("Timestamp", "2026-11-14 06:00:00"), ("Timestamp", "2026-11-14T06:00:00Z"),
    ("Timestamp", "2026-02-30T06:00:00.000Z"),
])
def test_identifier_date_digest_nonce_boundaries(schema_name, value):
    rejects(schema_name, value)


@pytest.mark.parametrize("field,value", [
    ("aud", "web"), ("sub", "invstbot-control"), ("user_id", 17),
    ("fencing_token", 0), ("fencing_token", True), ("goal_revision", 0),
    ("exp", "1794640300"), ("execution_id", "run:901"),
])
def test_execution_claims_cannot_be_user_jwt_or_service_identity(field, value):
    claim = fixture("claims.execution")
    claim[field] = value
    rejects("ExecutionClaims", claim)


def test_child_claims_are_a_complete_bound_set():
    child = fixture("claims.child")
    child_fields = ["parent_run_id", "parent_execution_id", "parent_fencing_token",
                    "child_id", "root_budget_ref", "task_slice_ref", "depth"]
    for field in child_fields:
        broken = deepcopy(child)
        del broken[field]
        rejects("ExecutionClaims", broken)
    child["depth"] = 2
    rejects("ExecutionClaims", child)


@pytest.mark.parametrize("field,value", [
    ("sub", "web-user"), ("aud", ["harness", "gateway"]), ("scopes", []),
    ("scopes", ["gateway.call", "gateway.call"]), ("scopes", ["*"]),
    ("scopes", ["gateway call"]), ("scopes", ["Gateway.call"]),
])
def test_service_claims_are_receiver_scoped_and_not_wildcard(field, value):
    claim = fixture("claims.service.agim-harness")
    claim[field] = value
    rejects("ServiceClaims", claim)


@pytest.mark.parametrize("field,value", [
    ("status", "succeeded"), ("outcome", "completed"),
    ("engine_outcome", "closed"), ("terminal_candidate", fixture("execution.candidate")),
])
def test_execution_state_is_not_business_success(field, value):
    snapshot = fixture("execution.accepted")
    snapshot[field] = value
    rejects("ExecutionSnapshot", snapshot)


def test_closed_candidate_requires_a_typed_candidate():
    snapshot = fixture("execution.closed")
    snapshot["terminal_candidate"] = None
    rejects("ExecutionSnapshot", snapshot)
    snapshot["outcome"] = "suspended"
    validator("ExecutionSnapshot").validate(snapshot)


def test_large_candidate_uses_a_private_blob_reference_without_requiring_full_event_text():
    candidate = fixture("execution.candidate")
    candidate["answer_text"] = ""
    candidate["answer_ref"] = {"object_id": "answer_901", "sha256": "0" * 64, "bytes": 200000}
    validator("TerminalCandidate").validate(candidate)
    event = fixture("event.execution.closed")
    event["data"]["candidate"] = candidate
    validator("HarnessEvent").validate(event)
    candidate["answer_ref"]["url"] = "https://example.test/arbitrary"
    rejects("TerminalCandidate", candidate)


@pytest.mark.parametrize("name", [name for name in FIXTURES if name.startswith("event.")])
def test_event_discriminator_rejects_unknown_event_and_mismatched_data(name):
    event = fixture(name)
    event["type"] = "reasoning.delta"
    rejects("HarnessEvent", event)
    event = fixture(name)
    event["data"]["thinking"] = "private reasoning cannot be an activity field"
    rejects("HarnessEvent", event)


def test_suspended_closed_event_cannot_claim_candidate_success():
    event = fixture("event.execution.closed")
    event["data"]["outcome"] = "suspended"
    rejects("HarnessEvent", event)


@pytest.mark.parametrize("codec", ["openai_responses", "anthropic_messages", "gemini_generate"])
def test_first_release_does_not_claim_unimplemented_model_codecs(codec):
    call = fixture("model.call")
    call["protocol"] = codec
    rejects("ModelCall", call)
    caps = fixture("execution.capabilities")
    caps["model_protocols"] = [codec]
    rejects("Capabilities", caps)


def test_step_call_and_attempt_are_separate_required_dimensions():
    call = fixture("model.call")
    del call["model_step_id"]
    call["http_attempt_id"] = "http_901_6"
    rejects("ModelCall", call)
    receipt = fixture("model.receipt")
    del receipt["attempts"][0]["http_attempt_id"]
    receipt["attempts"][0]["model_call_id"] = "model_901_5"
    rejects("ModelReceipt", receipt)


def test_exact_model_descriptor_and_final_projection_are_required_before_permit():
    permit = fixture("model.permit")
    del permit["call"]["final_projection_ref"]
    rejects("PermitRequest", permit)
    permit = fixture("model.permit")
    permit["call"]["nonce"] = "A" * 43
    rejects("PermitRequest", permit)
    permit = fixture("tool.permit")
    permit["kind"] = "model"
    rejects("PermitRequest", permit)


@pytest.mark.parametrize("field,value", [
    ("input_tokens", 0), ("output_tokens", 0), ("cached_input_tokens", 0),
    ("settlement", "settled"),
])
def test_unknown_usage_is_not_zero_or_a_settled_invoice(field, value):
    receipt = fixture("model.unknown")
    receipt["attempts"][0][field] = value
    rejects("ModelReceipt", receipt)


def test_estimated_usage_cannot_be_settled_as_provider_fact():
    receipt = fixture("model.receipt")
    receipt["attempts"][0]["usage_source"] = "estimate"
    rejects("ModelReceipt", receipt)


def test_existing_max_reasoning_policy_is_preserved_as_max():
    binding = fixture("snapshot.model_binding")
    binding["body"]["parameters"]["reasoning_effort"] = "max"
    validator("ImmutableSnapshot").validate(binding)
    request = fixture("model.payload")
    request["request"]["reasoning_effort"] = "max"
    validator("ModelPayload").validate(request)


def test_tool_approval_and_unknown_side_effect_are_not_executed_success():
    for name in ("tool.approval", "tool.uncertain"):
        receipt = fixture(name)
        receipt["executed"] = True
        rejects("ToolReceipt", receipt)
    approval = fixture("tool.approval")
    approval["approval_id"] = None
    rejects("ToolReceipt", approval)


@pytest.mark.parametrize("field", ["api_key", "base_url", "headers", "model", "url", "thinking"])
def test_runtime_request_cannot_override_proxy_model_credentials_or_policy(field):
    payload = fixture("model.payload")
    payload["request"][field] = "injected"
    rejects("ModelPayload", payload)


@pytest.mark.parametrize("field,value", [("tools", []), ("tool_choice", "none")])
def test_final_projection_is_a_complete_tool_free_request(field, value):
    projection = fixture("model.final-projection")
    projection["request"][field] = value
    rejects("FinalProjection", projection)


@pytest.mark.parametrize("schema_name,fixture_name", [
    ("ModelCall", "model.call"),
    ("ModelDescriptor", "model.permit"),
    ("ModelAttemptReceipt", "model.receipt"),
])
@pytest.mark.parametrize("stage", ["planner", "main", "vision", "humanizer", "history_summary", "child"])
def test_final_model_capacity_cannot_be_claimed_by_auxiliary_stages(schema_name, fixture_name, stage):
    value = fixture(fixture_name)
    if schema_name == "ModelDescriptor":
        value = value["call"]
    elif schema_name == "ModelAttemptReceipt":
        value = value["attempts"][0]
    value.update(budget_phase="final", stage=stage)
    rejects(schema_name, value)


@pytest.mark.parametrize("schema_name,fixture_name", [
    ("ModelCall", "model.call"),
    ("ModelDescriptor", "model.permit"),
    ("ModelAttemptReceipt", "model.receipt"),
])
@pytest.mark.parametrize("stage", ["final", "context_compaction"])
def test_final_model_phase_has_only_the_two_negotiated_stages(schema_name, fixture_name, stage):
    value = fixture(fixture_name)
    if schema_name == "ModelDescriptor":
        value = value["call"]
    elif schema_name == "ModelAttemptReceipt":
        value = value["attempts"][0]
    value.update(budget_phase="final", stage=stage)
    validator(schema_name).validate(value)


def test_final_stage_rule_is_enforced_inside_permit_and_receipt_envelopes():
    permit = fixture("model.permit")
    permit["call"].update(budget_phase="final", stage="humanizer")
    rejects("PermitRequest", permit)
    receipt = fixture("model.receipt")
    receipt["attempts"][0].update(budget_phase="final", stage="humanizer")
    rejects("ModelReceipt", receipt)


def test_final_tool_transactions_are_not_accidentally_limited_by_model_stage_matrix():
    call = fixture("tool.call")
    call.update(budget_phase="final", stage="main")
    validator("ToolCall").validate(call)


def test_openai_request_rejects_dual_output_caps_and_arbitrary_image_urls():
    payload = fixture("model.payload")
    payload["request"]["max_completion_tokens"] = 1000
    rejects("ModelPayload", payload)
    payload = fixture("model.payload")
    payload["request"]["messages"][1]["content"] = [
        {"type": "image_url", "image_url": {"url": "https://example.test/private"}}
    ]
    rejects("ModelPayload", payload)


def test_private_reasoning_is_allowed_only_in_assistant_protocol_not_user_or_activity():
    payload = fixture("model.payload")
    payload["request"]["messages"].append({
        "role": "assistant", "content": "Public candidate", "reasoning_content": "Private protocol"
    })
    validator("ModelPayload").validate(payload)
    payload["request"]["messages"][-1]["role"] = "user"
    rejects("ModelPayload", payload)


def test_tool_result_requires_tool_call_id_and_assistant_null_requires_calls():
    payload = fixture("model.payload")
    payload["request"]["messages"].append({"role": "tool", "content": "{}"})
    rejects("ModelPayload", payload)
    payload["request"]["messages"][-1] = {"role": "assistant", "content": None}
    rejects("ModelPayload", payload)


@pytest.mark.parametrize("kind", ["input", "plan", "capabilities", "policy", "limits", "model_binding"])
def test_snapshot_bodies_do_not_accept_untyped_context_or_keys(kind):
    snapshot = fixture("snapshot." + kind)
    snapshot["body"]["provider_key"] = "test-only-injection"
    rejects("ImmutableSnapshot", snapshot)


def test_unsafe_tool_cannot_be_advertised_as_parallel_read():
    snapshot = fixture("snapshot.capabilities")
    snapshot["body"]["tools"][0]["read_only"] = False
    rejects("ImmutableSnapshot", snapshot)


def test_plan_proposal_cannot_mark_tasks_complete_or_acquire_identity():
    command = fixture("plan.revise")
    command["payload"]["definition"]["tasks"][0]["status"] = "completed"
    rejects("PlanCommand", command)
    command = fixture("plan.revise")
    command["payload"]["definition"]["user_id"] = "18"
    rejects("PlanCommand", command)


def test_private_model_delta_wire_json_uses_the_negotiated_codec():
    event = fixture("model.delta")
    chunk = json.loads(event["data"]["wire_data"])
    validator("OpenAIChunk").validate(chunk)
    chunk["choices"][0]["delta"]["reasoning_content"] = "private"
    validator("OpenAIChunk").validate(chunk)
    chunk["choices"][0]["delta"]["api_key"] = "not-a-credential"
    rejects("OpenAIChunk", chunk)


def test_errors_cannot_echo_arbitrary_provider_details():
    error = fixture("error.fence")
    error["error"]["details"]["provider_body"] = "must not be public"
    rejects("Error", error)
    error["error"]["code"] = "SOME_NEW_UNNEGOTIATED_CODE"
    rejects("Error", error)


def test_openapi_has_single_schema_source_and_only_internal_paths():
    assert OPENAPI["openapi"] == "3.1.0"
    assert set(OPENAPI["components"]["schemas"]) == set(SCHEMA["$defs"])
    for name, entry in OPENAPI["components"]["schemas"].items():
        assert entry == {"$ref": f"schema.json#/$defs/{name}"}
    for value in walk(SCHEMA):
        if isinstance(value, dict) and "$ref" in value:
            assert value["$ref"].startswith("#/$defs/")
            assert value["$ref"].removeprefix("#/$defs/") in SCHEMA["$defs"]
    for value in walk(OPENAPI):
        if not isinstance(value, dict) or "$ref" not in value:
            continue
        ref = value["$ref"]
        if ref.startswith("schema.json#/$defs/"):
            assert ref.removeprefix("schema.json#/$defs/") in SCHEMA["$defs"]
        else:
            assert ref.startswith("#/components/")
            node = OPENAPI
            for part in ref[2:].split("/"):
                node = node[part]


def test_every_route_uses_service_identity_and_declares_its_parameters():
    operation_ids = []
    for path, item in OPENAPI["paths"].items():
        assert path.startswith(("/internal/harness/v1/", "/internal/agent-gateway/v1/"))
        for method, operation in item.items():
            operation_ids.append(operation["operationId"])
            assert operation["security"]
            assert all({"mutualTLS", "serviceJWT"}.issubset(option) for option in operation["security"])
            names = {p["name"] for p in operation["parameters"] if p.get("in") == "path"}
            assert set(re.findall(r"{(.*?)}", path)) == names
            if method in {"post", "put", "patch", "delete"}:
                assert {"$ref": "#/components/parameters/IdempotencyKey"} in operation["parameters"]
    assert len(operation_ids) == len(set(operation_ids)) == 22


def test_only_audit_receipt_reads_have_dual_live_or_service_only_security():
    dual = []
    for path, item in OPENAPI["paths"].items():
        for method, operation in item.items():
            if len(operation["security"]) == 2:
                dual.append((method, path))
    assert set(dual) == {
        ("get", "/internal/agent-gateway/v1/model-calls/{model_call_id}"),
        ("get", "/internal/agent-gateway/v1/tool-calls/{action_id}"),
    }
    for path in ("/internal/agent-gateway/v1/model-calls", "/internal/agent-gateway/v1/tool-calls",
                 "/internal/agent-gateway/v1/permits", "/internal/harness/v1/executions"):
        assert OPENAPI["paths"][path]["post"]["security"] == [
            {"mutualTLS": [], "serviceJWT": [], "executionCapability": []}
        ]


def test_model_gap_uses_call_cursor_and_never_an_arbitrary_snapshot_url():
    error = fixture("error.gap")
    error["error"]["details"] = {
        "model_call_id": "model_901_5", "replay_floor_seq": 2,
        "snapshot_through_seq": 10, "response_ref": None,
    }
    validator("Error").validate(error)
    error["error"]["details"]["snapshot_url"] = "https://example.test/private"
    rejects("Error", error)


@pytest.mark.parametrize("code", ["AUTHORITY_UNAVAILABLE", "RUN_NOT_EXECUTABLE"])
def test_structured_authority_errors_do_not_need_sensitive_details(code):
    error = {"error": {"code": code, "message": "Execution unavailable.",
                       "retryable": code == "AUTHORITY_UNAVAILABLE", "request_id": "req_1", "details": {}}}
    validator("Error").validate(error)


def test_documented_private_examples_remain_valid_contract_fixtures():
    doc = (ROOT / "services/invstbot/docs/agim-harness-protocol-v1.md").read_text()
    validated = 0
    for block in re.findall(r"^```json\n(.*?)^```", doc, re.M | re.S):
        value = json.loads(block)
        if "protocol_version" in value:
            name = "ExecutionCreate"
        elif "operation" in value:
            name = "Control"
        elif "tool_call_id" in value:
            name = "ToolCall"
        elif "attempts" in value:
            name = "ModelReceipt"
        else:
            assert value.get("type") == "tool_approval"  # Public product card, not a private contract.
            continue
        validator(name).validate(value)
        validated += 1
    for line in doc.splitlines():
        if line.startswith("data: "):
            validator("HarnessEvent").validate(json.loads(line[6:]))
            validated += 1
    assert validated == 5


@pytest.mark.parametrize("name,value", [
    ("DiscoverToolsArguments", {"query": "", "limit": 1}),
    ("DiscoverToolsArguments", {"query": "fund nav", "limit": 10}),
    ("LoadToolsArguments", {"names": ["fin_data_query", "read_run_file"]}),
])
def test_progressive_discovery_arguments_come_from_frozen_contract(name, value):
    validator(name).validate(value)


@pytest.mark.parametrize("name,value", [
    ("DiscoverToolsArguments", {"query": "x" * 257, "limit": 1}),
    ("DiscoverToolsArguments", {"query": "stock", "limit": 11}),
    ("DiscoverToolsArguments", {"query": "stock", "limit": 0}),
    ("DiscoverToolsArguments", {"query": "stock", "limit": 1, "user_id": "17"}),
    ("LoadToolsArguments", {"names": []}),
    ("LoadToolsArguments", {"names": ["tool_1"] * 2}),
    ("LoadToolsArguments", {"names": [f"tool_{i}" for i in range(9)]}),
    ("LoadToolsArguments", {"names": ["tool_1"], "parameters": {}}),
])
def test_progressive_discovery_cannot_enlarge_schema_or_authority(name, value):
    rejects(name, value)


@pytest.mark.parametrize("kind,mime", [("image", "image/png"), ("text", "text/plain"), ("pdf", "application/pdf")])
def test_attachments_keep_original_and_extracted_content_as_distinct_authorized_refs(kind, mime):
    ref = {"object_id": "input_blob", "sha256": "a" * 64, "bytes": 123}
    value = {"source_id": "a" * 32, "name": "reference", "mime": mime, "kind": kind,
             "original_ref": ref, "content_ref": None if kind == "image" else ref, "truncated": False, "historical": False}
    validator("AttachmentRef").validate(value)
    if kind == "image":
        value["mime"] = "image/svg+xml"
    else:
        value["content_ref"] = None
    rejects("AttachmentRef", value)


@pytest.mark.parametrize("name,value", [
    ("AskUserArguments", {"question": "Which market do you mean?"}),
    ("ReadAttachmentArguments", {"source_id": "a" * 32, "offset": 7000, "limit": 12000}),
    ("ReadObservationArguments", {"observation_id": "a" * 64, "offset": 0, "limit": 12000}),
])
def test_local_control_arguments_have_no_business_authority_fields(name, value):
    validator(name).validate(value)
    value["execution_id"] = "injected"
    rejects(name, value)


@pytest.mark.parametrize("name,value", [
    ("AskUserArguments", {"question": ""}),
    ("AskUserArguments", {"question": "x" * 4001}),
    ("ReadAttachmentArguments", {"source_id": "a" * 32, "offset": -1, "limit": 100}),
    ("ReadAttachmentArguments", {"source_id": "a" * 32, "offset": 0, "limit": 12001}),
    ("ReadAttachmentArguments", {"source_id": "arbitrary_blob_id", "offset": 0, "limit": 100}),
    ("ReadObservationArguments", {"observation_id": "tool_call_reused", "offset": 0, "limit": 100}),
    ("ReadObservationArguments", {"observation_id": "a" * 64, "offset": 0, "limit": 12001}),
])
def test_local_control_arguments_are_bounded_and_source_scoped(name, value):
    rejects(name, value)


def test_microapp_context_preserves_existing_administrator_repair_limit():
    value = fixture("microapp.context")
    value["max_repairs"] = 30
    validator("MicroappContext").validate(value)
    value["max_repairs"] = 31
    rejects("MicroappContext", value)


@pytest.mark.parametrize("field", ["request_ref", "capture_id"])
def test_ready_visual_review_requires_platform_prepared_refs(field):
    value = fixture("microapp.visual.request")
    value[field] = None
    rejects("MicroappVisualReviewRequest", value)


@pytest.mark.parametrize("status", ["unavailable", "off"])
def test_unavailable_visual_review_cannot_carry_an_executable_request(status):
    value = fixture("microapp.visual.request")
    value.update(status=status, reason_code="visual_model_not_configured")
    rejects("MicroappVisualReviewRequest", value)
    value.update(request_ref=None, capture_id=None)
    validator("MicroappVisualReviewRequest").validate(value)


def test_microapp_manifest_cannot_smuggle_a_self_certified_verdict():
    value = fixture("microapp.candidate")
    value["self_test"] = {"status": "passed", "published": True}
    rejects("MicroappCandidate", value)
