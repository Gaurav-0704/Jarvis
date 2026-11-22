# ADR 0005: The core serves the web app at /app/ (same origin)

Status: proposed (Phase 1, issue #33). Accepted when the Phase 1 PR merges.

## Context
Owner decision (2026-11-22): **option A.** The core serves the web app, so the app and the API share one origin. There's no extra Railway service and no CORS in production.

The owner set three conditions:
- the static bundle holds no secrets and no environment values
- every API path still requires auth
- CORS stays limited to local dev origins plus `JARVIS_ALLOWED_ORIGINS`

Passkeys bind to the page's domain (`rp_id`), and on staging that domain is already the core's (`faithful-truth-staging.up.railway.app`).

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **The app is served under `/app/`** (expo-router `baseUrl`). `GET /` redirects (307) to `/app/` | App at `/`, with the API moved to `/api/`; telling them apart by the `Accept` header | Several app screens share a name with API paths (`/tasks`, `/approvals`, `/settings`). Confining the app to `/app/` removes every collision without moving the API, and with no header guessing. A browser loading `/tasks` gets the API's 401, never the app |
| 2 | **Static files are a public mount; `GET /` is the only new public route** (`WEB_PUBLIC_ROUTES`) | Requiring a session for the HTML shell | The shell must load before sign-in. It holds no data: everything the app shows comes from authenticated API calls. Tests walk every API route with the app mounted and expect 401 |
| 3 | **Fallback to `index.html` only for extension-less paths under `/app/`**. A missing asset is still a 404 | Fall back for every path | Client-side routes (`/app/task/<id>`) work on reload, and broken asset links stay visible |
| 4 | **The bundle is checked at build time** (`apps/mobile/scripts/check-bundle.mjs`, run in the image build and in CI). It fails on: server variable names, any `EXPO_PUBLIC_*` other than `API_URL`, session tokens, private keys, keyring values, database URLs, local paths, source maps, and (for the same-origin build) localhost URLs | Relying on review | Owner condition 1. The bundle is public by nature, so the check is automatic |
| 5 | **Same-origin API calls:** the image builds with `EXPO_PUBLIC_API_URL=same-origin`, and the client then uses relative URLs | Baking the staging host into the bundle | One image works for any domain, and no host is baked in |
| 6 | **Security headers on every response:** a CSP with `default-src 'self'` and `script-src 'self'` (no inline or remote script, no eval); `style-src` allows `'unsafe-inline'`, which React Native Web's inline styles need; `frame-ancestors 'none'`. Plus nosniff, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, COOP, a restrictive Permissions-Policy, and HSTS over HTTPS | No CSP; `'unsafe-inline'` for scripts | Limits the damage of any XSS. The session token lives in `sessionStorage` (ADR 0004), so script injection is the main threat to it |
| 7 | **Caching:** hashed bundles under `_expo/static/` are immutable for a year; the shell, the service worker and the manifest use `no-cache` | Default caching | Updates reach clients right away, including the service worker |
| 8 | **CORS is unchanged:** exactly `JARVIS_ALLOWED_ORIGINS` (ADR 0004). In production that's the app's own origin, so CORS is unused; local dev adds `http://localhost:8081` | Opening CORS for the hosted app | Owner condition 3 |

## Consequences
- The web app deploys with the core: one image, one service, one migration path.
- The image build needs Node (a pinned `node:24-slim` stage). The final image has no Node and no `node_modules`.
- iPhone web push needs the installed Home Screen app: the manifest's `start_url` and `scope` are `/app/`.
- If the app ever moves to its own origin (option B), add that origin to `JARVIS_ALLOWED_ORIGINS` and change `rp_id` to its domain. Existing passkeys would then need re-registering.
