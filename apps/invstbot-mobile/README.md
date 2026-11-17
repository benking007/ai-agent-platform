# InvstBot Mobile

Expo (SDK 58) + Expo Router client for InvstBot. It talks only to the public
`/api/v1` contract served by `services/invstbot` (see
`services/invstbot/README.md`); `tests/contract.test.ts` and
`services/invstbot/tests/test_invstbot_app.py::MobileContractTests` fail if the
app calls anything else.

## Scope (MVP)

| Tab | What it does | API |
|---|---|---|
| 登录 | Email + password + captcha, or email code | `/api/v1/auth/*` |
| 对话 | Bot list, chat history (paged), streaming reply with resume, stop, task approval confirm/cancel, MicroApp cards | `/api/v1/bots/*` |
| 自选 | Default watchlist with quotes, search and add | `/api/v1/watchlist`, `/api/v1/search/local` |
| 例行任务 | Routines per bot: pause/resume, test run | `/api/v1/bots/{id}/schedules/*` |
| 微投研 | Published MicroApps, open (or create) the public share link in an in-app browser | `/api/v1/micro-apps` |
| 设置 | Native push on/off for this device, "all finishes" preference, sign out | `/api/v1/bots/push*` |

Deferred to the web app: connector OAuth, MicroApp generation and acceptance,
bot creation/editing, registration.

## Develop

```bash
npm ci
EXPO_PUBLIC_INVSTBOT_API_URL=http://localhost:8010 npx expo start   # Expo Go / dev build / web (w)
npm run typecheck
npm test
```

The web build talks to the API cross-origin, so add its origin to
`INVSTBOT_CORS_ORIGINS` on the API (e.g. `http://localhost:8081`).

Config (`app.json` → `expo.extra`, overridable with `EXPO_PUBLIC_*`):

- `apiBaseUrl` / `EXPO_PUBLIC_INVSTBOT_API_URL` — API origin (default `https://invstbot.com`).
- `webOrigin` / `EXPO_PUBLIC_INVSTBOT_WEB_ORIGIN` — origin for `/micro-share/*` pages.
- `eas.projectId` / `EXPO_PUBLIC_EAS_PROJECT_ID` — required for push tokens.

## Push

The app registers an Expo push token with `PUT /api/v1/bots/push/device`. The
API forwards run-finished notifications through the Expo Push Service (APNs/FCM)
with the same rules and payload allowlist as Web Push (`bot_id`, `run_id`,
`status`, task title, short summary — never the answer). Tapping a notification
opens that bot's chat.

## Build and internal testing

```bash
npx eas-cli@latest init                       # writes expo.extra.eas.projectId
npx eas-cli@latest credentials                # APNs key / FCM v1 service account
npx eas-cli@latest build --profile preview    # internal distribution (Android APK / iOS ad hoc)
npx eas-cli@latest build --profile production && npx eas-cli@latest submit   # TestFlight / Play internal track
```

`ios/` and `android/` are generated (CNG); configure native behaviour in
`app.json` only. Expo Go cannot receive push; use a development or preview build.
