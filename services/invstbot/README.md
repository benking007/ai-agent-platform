# InvstBot API

The InvstBot backend. Code (`app/`, `invstbot_api/`), migrations, task script
templates, skills, `.env`, `.venv`, `data/` and `logs/` all live under
`services/invstbot`; nothing here imports or reads `services/myfund`. It serves:

- InvstBot routes: accounts and BYOK models, bots, watchlist and market data,
  connectors, channels, routines (automations), micro research, shares, and
  the agent-runtime admin endpoints.
- The public, versioned contract under `/api/v1` (see below).
- CORS limited to `invstbot.com` (`INVSTBOT_CORS_ORIGINS`).
- In the `combined` role, the `apps/mybot-web` SPA and `/share/{token}` pages.

The routes are `INVSTBOT_ROUTES` in `services/invstbot/app/main.py`.
`tests/test_invstbot_app.py` fails if `apps/mybot-web` calls a route that
InvstBot does not serve.

myfund-only routes (myfund-web workbench, homepage chat, holdings, strategies,
knowledge, ext CLI and SkillPay) are not part of InvstBot. `services/myfund`
mounts them on top of this app with `build_app(extra_routes=...)` and registers
its watch engine with `app.service_role.register_control_component`; the
dependency only points from myfund to InvstBot.

## Independent Agim service

The [architecture specification](docs/agim-harness-product-and-implementation-spec.md)
defines Web/App → InvstBot API → Agim execution service → platform Gateway.
See the [deployment guide](docs/agim-harness-deployment.md) for the complete
signing-key, TLS, runtime-pool and rollout configuration. Verified increments
and remaining acceptance scope are in the
[delivery tracker](docs/agim-harness-delivery-tracker.md),
[local validation record](docs/agim-harness-validation-20261115.md),
[W5 child execution validation](docs/agim-harness-w5-validation-20261115.md),
[W6 native micro-app validation](docs/agim-harness-w6-validation-20261115.md), and
[W7 fault, retention and capacity validation](docs/agim-harness-w7-validation-20261116.md).

## Deployment roles

| `INVSTBOT_SERVICE_ROLE` | Responsibility | Process entrypoint |
|---|---|---|
| `combined` (default) | Public app plus all producers/workers in one process | `invstbot_api.asgi:app` |
| `api` | Public InvstBot HTTP, durable admission and SQL-backed events; no model/tool execution or global cleanup | `invstbot_api.asgi:app` |
| `control` | One queue/scheduler/recovery owner and remote Harness supervisor; no public listener | `python -m invstbot_api.control` |
| `gateway` | Private mTLS model/tool/approval gateway; no public app or scheduler | `python -m invstbot_api.gateway` |

There must be **one combined/control owner per database**. A database advisory
lock enforces this between these new entrypoints. Older myfund binaries do not
honor that lock, so explicitly drain and stop them before split cutover. API
replicas and the private Gateway may run independently. Split API/Control refuse
extra (myfund) routes; they do not initialize or repair schema at startup.
This does not claim that multiple legacy Control/scheduler instances are safe.

The split API serves watchlist quotes (`/api/watchlist/quotes`) by refreshing
`quote_cache` inline from fin-data `/api/v1/realtime/quotes`, and fund NAV
(`/api/watchlist/funds`) inline from iFund. Neither needs Control. 52-week
high/low and fund estimates are only refreshed by combined-role background
work. Set `FIN_DATA_BASE_URL` and `FIN_DATA_TOKEN` (or `FIN_DATA_TOKEN_FILE`),
and `MYFUND_IFUND_BASE` and `MYFUND_IFUND_TOKEN`, in `services/invstbot/.env`.
Watchlist search reads `security_catalog`, filled by
`services/invstbot/scripts/sync_security_catalog.py` from fin-data `/api/v1/instruments`.

Every role uses `services/invstbot/.venv` and `services/invstbot/.env`, with
optional `INVSTBOT_VENV_DIR` and absolute `INVSTBOT_ENV_FILE` overrides, and
`PYTHONPATH=services/invstbot`.

```bash
cd services/invstbot
INVSTBOT_SERVICE_ROLE=api bash deploy.sh install

# Use an operator credential for this explicit migration command, then a
# restricted runtime credential for serving. Existing product schema must
# already be migrated by the platform migration tooling.
PYTHONPATH=. .venv/bin/python -m invstbot_api.migrate --apply
PYTHONPATH=. .venv/bin/python -m invstbot_api.migrate --check

INVSTBOT_SERVICE_ROLE=control bash deploy.sh systemd-install
INVSTBOT_SERVICE_ROLE=gateway bash deploy.sh systemd-install
INVSTBOT_SERVICE_ROLE=api bash deploy.sh systemd-install
```

`migrate --apply` only applies the nine packaged additive migration units
(binding, accounting ledger, Gateway, engine outbox/inbox and service commands
with user events, child authority/private delivery, micro-app domain/workspace,
and safe retention proofs/tombstones). MySQL DDL autocommits; inspect an interrupted migration and
rerun the idempotent command. `--check` performs read-only column/privilege
checks and does not create even a migration ledger. Serving processes never run
these migrations. Existing incompatible tables are rejected rather than silently
rewritten.

`deploy.sh` supports `install`, `install-micro-browser`, `start`, `stop`,
`restart`, `status`, `health` and `systemd-install` for each role. Each split role has its own PID/log/unit;
control readiness is a process-owned ready file, API health is `/api/health`.
Split `cutover`/`rollback` refuse the old automatic legacy switch: drain first
and follow the deployment guide. The combined role switches the shared port
between `invstbot-api` and `myfund.service` (the myfund entrypoint, which runs
this app plus the myfund routes); only one of them may run against a database:

```bash
bash deploy.sh systemd-install
bash deploy.sh cutover
bash deploy.sh rollback
```

Gateway is private (default `127.0.0.1:8092`); do not expose its port through the
public API reverse proxy. Startup requires these explicit settings:

- `INVSTBOT_GATEWAY_TLS_CERT`, `INVSTBOT_GATEWAY_TLS_KEY`,
  `INVSTBOT_GATEWAY_TLS_CLIENT_CA` and `INVSTBOT_GATEWAY_TRUST_FILE`.
- The trust JSON uses `audience: "gateway"`, `service_issuer`,
  `execution_issuer`, `services` and `execution_keys`. Each service entry has
  public `keys`, `certificate_sha256` and allowed `scopes`. It contains no
  provider credential or private signing key. The TLS stack verifies client
  chains; the JWT verifier also matches the actual peer certificate fingerprint.
- `gateway --check` (and `deploy.sh health`) makes a real mTLS readiness request.
  Supply `INVSTBOT_GATEWAY_CHECK_CA`, `INVSTBOT_GATEWAY_CHECK_CERT` and
  `INVSTBOT_GATEWAY_CHECK_KEY` for a dedicated health client; optional
  `INVSTBOT_GATEWAY_CHECK_URL` selects a private HTTPS origin with a matching
  server certificate. Plain HTTP and certificate headers are never trusted.

Agim routing remains opt-in: `INVSTBOT_HARNESS_BACKEND=legacy` is the default;
Agim requires explicit pools and Bot IDs. An empty rollout admits no new remote
runs. Existing pinned executions still require their matching pool to remain
configured until they have drained; switching new admission off never migrates
an active run back to the legacy executor. See the deployment guide for the
complete runtime-pool and short-lived-token configuration.

Gateway must use the same public `INVSTBOT_HARNESS_BACKEND`, pool identities,
runtime pins and Bot rollout IDs as API/Control. It installs only the admission
policy, so an authorized `send_to_bot` or wake tool atomically queues the target
run with the correct backend. Gateway does not run a Bot worker, scheduler,
skill-review consumer or Control signing-key loader. Do not mount the Control
signing file into Gateway. TLS client path references in the public pool map
are not opened by this admission-only adapter.
Without explicit routing configuration, Gateway may still serve authorized
read/model calls; deriving a peer/wake/build task fails closed and does not
silently choose legacy. `INVSTBOT_HARNESS_BACKEND=legacy` explicitly selects
legacy admission when that is intended.

## Moving an existing host off `services/myfund`

Before this split the backend ran from `services/myfund`. On an existing host,
stop the service, then move the runtime state once:

```bash
cd services
for d in data/jobs data/uploads data/tasks data/workspaces data/observability \
         data/sessions data/micro_research data/snapshots data/scripts logs; do
  [ -e "myfund/$d" ] && mkdir -p "invstbot/$(dirname "$d")" && mv "myfund/$d" "invstbot/$d"
done
[ -f invstbot/.env ] || mv myfund/.env invstbot/.env
cd invstbot && bash deploy.sh install && bash deploy.sh systemd-install
```

Alternatively keep the old files where they are and point `INVSTBOT_ENV_FILE`,
`DB_PATH`, `MYFUND_TASKS_ROOT` and the other path variables at them. Reinstall
`deploy/micro-golden.service` (its paths now point at `services/invstbot`).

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
`services/invstbot/app/api_versioning.py`.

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

The tables come from `services/invstbot/migrations/20261114_routine_webhook.sql`.

## Environment

`INVSTBOT_*` names take precedence over the legacy `MYFUND_*` names where both
exist (currently `CORS_ORIGINS`). `INVSTBOT_BRAND_NAME` (default `InvstBot`)
is used in notification titles and the OAuth client name shown to users.
