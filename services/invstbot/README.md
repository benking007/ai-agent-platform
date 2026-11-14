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
| `/api/v1/{health,auth,user,watchlist,instruments,search,connectors,channels,shares,public,artifacts}` | same name under `/api` |

The public schema is at `/api/v1/openapi.json`. Admin and myfund-only
endpoints are not part of v1. The alias table lives in
`services/myfund/app/api_versioning.py`.

## Environment

`INVSTBOT_*` names take precedence over the legacy `MYFUND_*` names where both
exist (currently `CORS_ORIGINS`). `INVSTBOT_BRAND_NAME` (default `InvstBot`)
is used in notification titles and the OAuth client name shown to users.
