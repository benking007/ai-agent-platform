# InvstBot API

The InvstBot backend deployment unit. It serves the InvstBot profile of the
FastAPI app whose handlers still live in `services/myfund/app`:

- InvstBot routes: accounts and BYOK models, bots, watchlist and market data,
  connectors, channels, routines (automations), micro research, shares, and
  the agent-runtime admin endpoints.
- The public, versioned contract under `/api/v1` (see below).
- CORS limited to `invstbot.com` (`INVSTBOT_CORS_ORIGINS`).
- While myfund is being retired, the myfund-only routes (myfund-web SPA,
  homepage chat, holdings, strategies, knowledge, ext CLI). Set
  `INVSTBOT_MOUNT_MYFUND_LEGACY=0` to drop them once myfund is off.

The route split is defined by `INVSTBOT_ROUTES` and `MYFUND_LEGACY_ROUTES` in
`services/myfund/app/main.py`. `tests/test_invstbot_app.py` fails if
`apps/mybot-web` calls a route that only the myfund profile serves.

## Planned independent Agim service

The [product requirements and implementation specification](docs/agim-harness-product-and-implementation-spec.md)
defines the proposed Web/App → InvstBot API → independent Agim execution service →
platform gateway architecture. Its supporting documents cover the
[internal protocol](docs/agim-harness-protocol-v1.md),
[budget, billing and recovery](docs/agim-harness-reliability-and-billing.md), and
[migration and acceptance](docs/agim-harness-migration-and-acceptance.md).
These are design requirements, not implemented deployment instructions. The current
deployment and one-instance-per-database restriction below remain in effect.

## One instance per database

Startup recovery finalizes every running automation run and chat job it finds,
on the assumption that it is the only instance. Run **either** `myfund`
(`app.main:app`) **or** `invstbot-api` (`invstbot_api.asgi:app`) against a
database, never both. `deploy.sh start` refuses to start while myfund is
running, and the systemd unit declares `Conflicts=myfund.service`.

## Deploy (same host)

The unit reuses `services/myfund/.venv`, `services/myfund/.env` and the same
port (`INVSTBOT_PORT`, falling back to `MYFUND_PORT`, default 80), so Nginx
upstreams do not change. Optional overrides go in `services/invstbot/.env`.

```bash
cd services/invstbot
bash deploy.sh systemd-install   # writes /etc/systemd/system/invstbot-api.service
bash deploy.sh cutover           # stop + disable myfund, start invstbot-api, health check
bash deploy.sh rollback          # back to myfund.service
```

`cutover` rolls back automatically if `/api/health` does not answer.

## API versioning

`/api/v1/<name>/...` is served by the same handlers as the legacy paths, which
stay mounted as aliases. v1 responses carry `X-InvstBot-API-Version: 1`.

| v1 | legacy |
|---|---|
| `/api/v1/bots` | `/api/mybots` |
| `/api/v1/micro-apps` | `/api/mybot/micro-apps` |
| `/api/v1/bot-search` | `/api/mybot-search` |
| `/api/v1/bot-shares` | `/api/mybot-shares` |
| `/api/v1/routines` | `/api/automations` |
| `/api/v1/hooks` | `/api/hooks` |
| `/api/v1/{health,auth,user,watchlist,instruments,search,connectors,channels,shares,public,artifacts}` | same name under `/api` |

The public schema is at `/api/v1/openapi.json`. Admin and myfund-only
endpoints are not part of v1. The alias table lives in
`services/myfund/app/api_versioning.py`.

## Routine webhooks

A bot routine can be triggered by an external system. Create a webhook for a routine
with `POST /api/v1/bots/{bot}/routines/{task}/webhook`. The response contains the URL
(`/api/v1/hooks/routines/{hook_id}`) and the signing secret. The secret is shown only
in that response; calling the same endpoint again rotates it. Each delivery must carry
these headers:

- `X-InvstBot-Timestamp`: Unix seconds, within 300 s of server time.
- `X-InvstBot-Signature`: `sha256=` followed by the hex HMAC-SHA256 of `timestamp + "." + body`, keyed with the secret.
- `X-InvstBot-Delivery` (optional): `[A-Za-z0-9._-]{1,64}`. A delivery is accepted once; without this header the timestamp and body identify it.

Bodies are limited to 64 KiB. The server answers:

- 202 when the run starts.
- 200 with `duplicate: true` for a replayed delivery.
- 409 when the routine is already running. Retry later; the delivery id is released.
- 401 for a bad or expired signature.

The run has `origin=webhook` and is unattended. The payload is passed to the bot as
quoted reference data, not as user instructions. Webhook runs cannot create tasks,
message other bots or send IM/email on their own; routine notifications still use the
task's notify channel.

The tables come from `services/myfund/migrations/20261114_routine_webhook.sql`.

## Environment

`INVSTBOT_*` names take precedence over the legacy `MYFUND_*` names where both
exist (currently `CORS_ORIGINS`). `INVSTBOT_BRAND_NAME` (default `InvstBot`)
is used in notification titles and the OAuth client name shown to users.
