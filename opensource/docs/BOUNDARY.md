# Open-source boundary

The open-source layer is released in stages so that it never contains half a
data stack or any credential.

| Layer | Contents | Status |
|---|---|---|
| L1 | `invstbot-contracts`, `invstbot-toolbus`, `invstbot-harness` (with `LightChatStrategy` as the example strategy) | in this tree |
| L2 | `selfhost`: API, web UI, demo model, BYOK providers, mock market data, Compose | in this tree |
| L3 | Micro-app runtime bridge and generator | not included |
| Private | Production data-source adapters, operations config, risk rules, commercial connector OAuth clients, research prompts and golden cases | never included |

## Included

- Contract types and JSON Schemas for runs, events, tools, policies and providers.
- The harness lifecycle: identity, state machine, cancellation, events,
  approvals, model resolution, capacity governor, wall-clock budgets, child runs.
- The tool bus: registry, tool policies, approval decisions, argument
  validation, timeouts, redaction, truncation, audit records.
- OpenAI-compatible and scripted LLM adapters.
- A self-hosted API and single-page web UI with accounts, bots, watchlist,
  chat with live events and approvals, and BYOK provider management.
- Fictional instruments with deterministic prices, served in-process or over HTTP.

## Excluded

- Any production market-data source, adapter, token or cached data.
- Any hosted-product backend code, routes, database schema or brand assets.
- Investment research prompts, analysis guides, golden regression cases.
- Routines, webhooks, connectors (catalog or OAuth), micro-apps, mobile push,
  billing and points.
- Third-party connector-catalog integrations.

## How the boundary is enforced

`scripts/check_boundary.py` runs in CI and fails when:

- a package imports outside its layer (contracts → nothing; toolbus →
  contracts; harness → contracts, toolbus, optional `httpx`; selfhost → the
  three packages plus its declared web and database dependencies);
- a file names a private system, internal data source or connector vendor;
- a file contains a credential-shaped string (private keys, cloud and chat
  tokens; API-key-shaped strings are allowed only as obvious fakes in `tests/`).

## Relationship to the hosted product

The hosted product keeps its own implementation and adopts these packages one
boundary at a time. A parity test on the hosted side checks that its run
statuses, tool access kinds and surfaces map onto these contracts, so the two
cannot drift silently. Nothing in this tree depends on the hosted product.
