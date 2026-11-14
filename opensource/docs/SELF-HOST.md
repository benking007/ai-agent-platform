# Self-hosting InvstBot

The self-hosted stack is one API process (which also serves the web UI), a
database, and a market-data source. It ships with fictional mock data; you
bring your own model key.

## Docker Compose (Postgres + mock data service)

```bash
cd selfhost
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(32))"   # paste as INVSTBOT_SECRET_KEY
docker compose up --build
```

Open <http://localhost:8000>, create an account, and chat with the default
bot. Services:

| Service | Role |
|---|---|
| `api` | `/api/v1` and the web UI. Creates its tables on start. |
| `db` | Postgres 16. Not published on the host. |
| `findata` | Mock market data over HTTP (the data-source contract below). |

## Without Docker (SQLite, in-process mock data)

```bash
pip install packages/invstbot-contracts packages/invstbot-toolbus \
            "packages/invstbot-harness[openai]" selfhost
INVSTBOT_SECRET_KEY=... invstbot-selfhost serve --host 127.0.0.1 --port 8000
```

`INVSTBOT_DEV=1` without a secret uses a throwaway key: sign-ins and stored
provider keys are lost on restart.

## Models

Model resolution order: the model picked for a message, then the bot's model,
then the account default, then the server default (`INVSTBOT_PLATFORM_MODEL`).

- `demo/invest-demo` — a rule-based stand-in for an LLM that calls the real
  tools. Default when nothing else is configured.
- **Your own provider (BYOK)** — *Models & approvals → Add provider*: any
  OpenAI-compatible base URL, an API key and model names. The key is encrypted
  at rest, never returned by the API (only `…last4`), and redacted from tool
  output and errors. Endpoints must be `https` and resolve to public addresses
  unless `INVSTBOT_ALLOW_PRIVATE_PROVIDER_URLS=1` (for a local model server on
  a private machine).
- **Server default** — set `INVSTBOT_PLATFORM_MODEL=platform/<model>` with
  `INVSTBOT_PLATFORM_LLM_BASE_URL` and `INVSTBOT_PLATFORM_LLM_API_KEY`.

## Approvals

Each account (and optionally each bot) has an approval mode:

| Mode | Read tools | Write tools (watchlist changes) |
|---|---|---|
| `auto` (default) | run | ask in chat |
| `ask` | ask | ask |
| `never` | run | run |

Bots created with the `readonly_market` tool policy never see write tools.
While a run waits for approval its status is `waiting_user` and its time budget
is paused.

## Market data contract

Point `INVSTBOT_FINDATA_URL` at any service that implements:

| Route | Response |
|---|---|
| `GET /health` | `{"ok": true}` |
| `GET /v1/instruments?q=&limit=` | `{"items": [{"symbol", "name", "kind", "currency", "source"}]}` |
| `GET /v1/quotes/{symbol}` | `{"symbol", "name", "currency", "price", "prev_close", "change_pct", "as_of", "source"}`; 404 for unknown symbols |
| `GET /v1/history/{symbol}?days=` | `{"items": [{"date", "close"}]}` |

`invstbot-selfhost mock-findata` is the reference implementation. To use a
data source in-process instead, implement the `MarketData` protocol in
`invstbot_selfhost.market` and pass it to `create_app(market=...)`. You are
responsible for the licensing of any real data you connect.

## API

The OpenAPI document is served at `/api/v1/openapi.json` (interactive docs at
`/api/v1/docs`). Every `/api` response carries `InvstBot-Contract: 1`.
Run events stream as Server-Sent Events from `GET /api/v1/runs/{id}/events`;
reconnect with `Last-Event-ID` (or `?after=<seq>`) to resume without gaps.
Event payloads follow `RunEvent` in `invstbot-contracts`.

## Limits of this stack

- Single instance: on start it marks runs left unfinished by a previous process
  as failed. Run one API process per database.
- Tables are created on start; there are no migrations yet.
- No routines, connectors, micro-apps or mobile push. Those remain outside the
  open-source layer for now (see [BOUNDARY.md](BOUNDARY.md)).
