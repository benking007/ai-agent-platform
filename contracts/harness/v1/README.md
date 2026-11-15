# InvstBot / Agim private contracts v1

This directory is the language-neutral wire contract for the independent Agim
execution service and platform gateway. It does not mount routes, enable a new
engine, deploy a worker, or replace the current product API.

`schema.json` is the single JSON Schema 2020-12 source. Select a named definition
under `$defs`; validating the catalog root itself deliberately fails. `openapi.json`
is OpenAPI 3.1 and references those definitions, rather than maintaining a second
copy in Python or TypeScript. Services must vendor/pin the same contract artifact
and verify its revision before accepting work.

The design is described in
[the implementation specification](../../../services/invstbot/docs/agim-harness-product-and-implementation-spec.md)
and [the protocol](../../../services/invstbot/docs/agim-harness-protocol-v1.md).
These schemas freeze serialization for the following boundary objects:

- Execution admission, snapshots, lease refresh, control, ACK and private events.
- A dedicated service claim and an execution claim. Execution capability `sub` is
  always `agim-harness`; the transport service may be control, runtime or gateway.
- Exact tool/model descriptors, permits, receipts, immutable snapshot bodies,
  private blobs, plans and read-only child dispatch.
- The first model codec, `openai_chat`, including private reasoning and tool-call
  deltas. Other codecs are not advertised as supported.

Snapshots use explicit typed projections, not arbitrary dumps of existing DB
rows or Python `_snapshot()` objects. Plan definitions preserve the existing
`mybot_turn_plan` fields; task-state projections allow initial state version `0`,
while an actual claimed `TaskBinding` requires a positive state version. Policy
and model snapshots contain versioned references and safe model parameters,
never keys, provider headers, personal configuration, or database credentials.

The three model identities are distinct: a logical `model_step_id`, one idempotent
runtime-to-proxy `model_call_id`, and one proxy-to-provider `http_attempt_id` per
real attempt. A model request descriptor includes the complete private payload
and final-projection references before a permit is granted. A permit preflights
the request; actual reservation and metering occur atomically at consumption.

`stage` classifies work. `budget_phase` determines access to protected final
capacity and must be granted by the platform. The schema cannot grant that phase.
Final-phase model requests and attempt receipts permit only `stage=final` or
`stage=context_compaction`; all other model auxiliary work must finish in research.
Compaction still requires the gateway's protected-answer reservation checks. This
model matrix does not forbid dedicated, authorized final artifact tool transactions.
Likewise, runtime `closed/candidate` is not product `succeeded` or accepted TODOs.

W5 adds `ChildExecutionCreate` and `ChildReceipt.result` with platform acceptance.
Children have their own identity domain, session and fence while sharing the
root budget. Their claims also freeze parent execution/fence, task slice and
depth. `POST /child-executions` uses the same private snapshot/event/control/ACK
read paths by execution ID; `child-executions` is an optional handshake feature,
and new dispatch requires it. A leaf only uses stage `child` in research phase.
Only the root may dispatch, join or read children through the Gateway. Child
POSTs use their durable `command_id` as `Idempotency-Key`; replay cannot create
a second execution, and changed parameters conflict. Accepted source references
remain private facts, not an automatic parent task completion or public answer.

## Authentication and content boundaries

Internal HTTP requires a real mTLS peer and `X-Service-Authorization: Bearer …`.
The service subject is bound to the peer certificate and receiver ACL. Calls that
start execution or external work also use `Authorization: Bearer …` for the
execution capability. Control/audit scopes may read or stop a historical execution
without reviving its I/O authorization. Lease refresh transports a replacement
capability in the sensitive `X-Execution-Capability` header. No JWT or certificate
is trusted merely because its JSON fields pass schema validation.

`ExecutionClaims` and `ServiceClaims` specify decoded claims only. Actual Ed25519
signature, dedicated `typ/iss/kid`, certificate binding, clock windows, ACLs,
revocation and live owner/fence checks are the service security layer's job.
Both credentials and authorization headers must be redacted from logs.

Wire envelopes reject unknown fields. Tool arguments/results and catalog tool
parameter schemas are intentionally dynamic business JSON; the gateway must still
validate them against the authorized tool version and sanitize private results.
They do not become trusted context merely by passing this envelope schema.

`ModelStreamEvent.data.wire_data` is a UTF-8 provider chunk string. The codec must
parse it and validate `OpenAIChunk` (or recognize `[DONE]`) before protocol use;
generic JSON Schema validators do not automatically validate JSON inside strings.
Private `reasoning_content` never becomes a public answer/activity event.

## Runtime checks beyond JSON Schema

Services must enforce transport byte limits, canonical payload digests, token
estimates, object ownership, reference scopes, nonce single-use, atomic account
and root reservation, deadlines and current fence. Equality/ordering across
fields and messages also requires code: event ID/sequence consistency, ACK gaps,
snapshot hash, session revision CAS, final reserve relationships, stable retry
IDs and complete tool-call/result protocol pairs. The tests here do not claim to
prove those runtime properties or production compatibility.

The fixtures contain only synthetic IDs, a zero hash and `A` nonce placeholders;
they are not authentic credentials or published execution results. The test gate
validates every registered fixture and rejects malformed states, credentials,
unknown codecs, mismatched event variants and unsafe invoice representations.

```bash
python -m pip install -r contracts/harness/v1/requirements-test.txt
python -m pytest services/invstbot/tests/test_harness_contracts.py -q
```

Change the schema and shared fixtures first. Breaking wire changes require a new
protocol version and migration tests; regeneration must not silently change v1.
