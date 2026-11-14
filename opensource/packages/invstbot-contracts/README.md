# invstbot-contracts

Typed, dependency-free contracts shared by the InvstBot harness, tool bus, API
and clients (web, mobile).

| Module | Types |
|---|---|
| `run` | `RunIdentity`, `RunSpec`, `RunDimensions`, `RunResult`, `RunStatus` (+ allowed transitions), `Surface`, `Trigger`, `Usage`, `CONTRACT_VERSION` / `CONTRACT_HEADER` |
| `events` | `RunEvent`, `EventKind` — the normalized event stream (gap-free `seq` per run) |
| `tools` | `ToolDescriptor`, `ToolCall`, `ToolResult`, `ToolAccess`, `ToolErrorCode` |
| `policy` | `ApprovalProfile`/`ApprovalMode`, `ToolPolicy`, `SurfacePolicy`, `PolicySnapshot`, defaults per surface |
| `providers` | `ModelRef` (`<provider>/<model>`), `ProviderPublic` (never carries a key), resolution order |

Every type round-trips through `to_dict()` / `from_dict()`. JSON Schemas for
the root types live in [`schemas/`](schemas/) and are generated from the code:

```bash
python -m invstbot_contracts.schema schemas          # regenerate
python -m invstbot_contracts.schema schemas --check  # fail on drift (CI)
```

Lifecycle: `queued → running → (waiting_user | paused) → finalizing → completed | partial`;
any live state may end in `failed`, `timeout` or `cancelled`.
