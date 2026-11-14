# InvstBot open source

InvstBot is a personal investment research assistant. This directory is its
open-source layer: the agent contracts, the harness core and tool bus (L1), and
a minimal self-hosted stack that runs on mock data (L2).

It is a vertical assistant for personal finance research, not a general agent
platform. It never places trades, and it ships no real market data.

| Path | What it is |
|---|---|
| [`packages/invstbot-contracts`](packages/invstbot-contracts) | Run, event, tool, policy and provider types, plus generated JSON Schemas. Standard library only. |
| [`packages/invstbot-toolbus`](packages/invstbot-toolbus) | Tool registry and the one call path: policy, approvals, argument validation, timeouts, cancellation, redaction, audit. |
| [`packages/invstbot-harness`](packages/invstbot-harness) | Run lifecycle, cancellation, events, approvals, model resolution, capacity, runtime loop, strategies and LLM adapters. |
| [`selfhost`](selfhost) | FastAPI API + web UI on the harness, SQLite or Postgres, a keyless demo model, BYOK model providers, mock market data, Docker Compose. |
| [`docs`](docs) | [Self-hosting](docs/SELF-HOST.md), [open-source boundary](docs/BOUNDARY.md). |
| [`scripts`](scripts) | `check_boundary.py` (no private code, names or secrets), `smoke_selfhost.py` (boots L2 and drives a chat). |

## Quick start

```bash
cd selfhost
cp .env.example .env        # set INVSTBOT_SECRET_KEY
docker compose up --build   # API + web UI on http://localhost:8000
```

Sign up, then ask “ACME.US 最近走势” or “add GOLD.ETF to my watchlist”. The
built-in demo model answers without any key; add your own OpenAI-compatible
provider under **Models & approvals** for real model answers.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e packages/invstbot-contracts -e packages/invstbot-toolbus \
            -e "packages/invstbot-harness[openai]" -e "selfhost[test]"
pytest packages/*/tests selfhost/tests tests
python scripts/check_boundary.py
python scripts/smoke_selfhost.py
python -m invstbot_contracts.schema packages/invstbot-contracts/schemas --check
```

Layering is enforced by `check_boundary.py`: contracts import nothing,
the tool bus imports contracts, the harness imports both (plus optional
`httpx`), and only `selfhost` depends on web and database libraries.

## License

Apache License 2.0, see [LICENSE](LICENSE). Security reports: [SECURITY.md](SECURITY.md).
