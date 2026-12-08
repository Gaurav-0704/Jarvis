# ADR 0004: App session storage, the WebAuthn bridge, and CORS

Status: proposed (Phase 1, issue #26). Accepted when the Phase 1 PR merges. Decision 1 is superseded for devices the owner marks "Keep me signed in on this device" by [ADR 0041](0041-keep-signed-in.md).

## Context
The Expo app (web first) signs in with passkeys against the core (ADR 0002) and then sends a bearer session token. Three questions:
- where the app keeps that token on each platform
- how the browser's binary WebAuthn API meets the core's JSON options
- how a web app on another origin may call the core

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **Web: the token is in `sessionStorage`** (per tab, cleared when the tab closes), with an in-memory fallback when storage is blocked. **Never `localStorage`** | `localStorage`; an httpOnly cookie | `localStorage` keeps the token on disk indefinitely. A cookie would bring CSRF and SameSite handling back for a bearer-token API, and a cross-origin setup (option B in phase-01.md) makes cookies harder. Signing in again with a passkey is one tap. XSS can still read the token either way, so the CSP from #33 is the main defence |
| 2 | **Native: `expo-secure-store`** with `WHEN_UNLOCKED_THIS_DEVICE_ONLY` | AsyncStorage | Keychain/Keystore-backed and never included in backups. Native sign-in itself comes in Phase 9 |
| 3 | **The API client owns the token in memory** (`ApiClient.setToken`). The React context only signals state | A React ref read at request time | Simpler, testable, and compatible with React Compiler lint rules |
| 4 | **Own small WebAuthn bridge** (`src/api/webauthn.ts`, `base64url.ts`, unit-tested) instead of a dependency | `@simplewebauthn/browser`; `PublicKeyCredential.parse*FromJSON` | About 100 lines with no extra supply-chain surface. The JSON parse helpers aren't in every supported browser yet. Can be revisited later |
| 5 | **The bootstrap token is never stored.** It's held in component state only while setup runs, then cleared. The input is masked | Remember it | It's a one-time owner secret (ADR 0002 decision 2) |
| 6 | **CORS on the core = exactly `JARVIS_ALLOWED_ORIGINS`** (the same list WebAuthn trusts). No wildcard, `allow_credentials=false`, methods GET/POST/PUT/PATCH/DELETE, headers `Authorization`, `Content-Type`, `X-Bootstrap-Token` | A separate CORS setting; a wildcard | One list for the app's origins means the two can't drift apart. CORS isn't access control: every route still requires a session (rule 13) |
| 7 | **401 anywhere signs the app out** (the token is cleared). **`403 step_up_required` triggers a passkey step-up and one retry,** never a loop | Silent refresh tokens | No refresh tokens exist (ADR 0002). One retry is bounded |

## Consequences
- Closing the browser tab signs you out on web. That's acceptable for an owner-only app with passkeys.
- If the web app gets its own origin (phase-01.md decision 1, option B), add that origin to `JARVIS_ALLOWED_ORIGINS`; CORS follows automatically.
- `EXPO_PUBLIC_API_URL` is compiled into the bundle and must never hold a secret.
