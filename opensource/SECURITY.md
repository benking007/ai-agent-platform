# Security policy

## Reporting a vulnerability

Please do not open a public issue for security problems. Use GitHub's
private vulnerability reporting on this repository. Include the affected
component, version or commit, steps to reproduce, and impact.

## Scope

In scope: the packages under `packages/`, the self-hosted stack under
`selfhost/`, and the scripts under `scripts/`. Of particular interest:

- leaks of provider API keys (in API responses, events, logs or tool results);
- tool calls that bypass the tool policy, approval decision or trigger rules;
- one account reading or using another account's bots, runs or providers;
- server-side request forgery through user-supplied model endpoints.

Out of scope: the fictional mock market data, deployments that disable the
built-in guards (for example `INVSTBOT_ALLOW_PRIVATE_PROVIDER_URLS=1` on a
shared server), and general agent-platform feature requests. InvstBot is a
vertical personal-finance research assistant.

## Operating the self-hosted stack safely

- Set a long random `INVSTBOT_SECRET_KEY`; consider a separate
  `INVSTBOT_ENCRYPTION_KEY` for stored provider keys.
- Close registration (`INVSTBOT_ALLOW_REGISTRATION=0`) once your accounts exist.
- Put the API behind TLS. The stack is single-instance: run one API process per database.
