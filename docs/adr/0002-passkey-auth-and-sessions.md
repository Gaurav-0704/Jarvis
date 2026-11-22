# ADR 0002: Passkey auth, device-bound sessions, and the public-route exceptions

Status: proposed (Phase 0, issue #6). Accepted when the Phase 0 PR merges.

## Context
Phase 0 needs owner login with no passwords (brief, task 5). CLAUDE.md rule 13 says every endpoint requires auth, even on localhost, and rule 10 says every table has `owner_id`. A login ceremony can't require a session that doesn't exist yet, and a login challenge is issued before anyone is known.

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **Passkeys only** (WebAuthn, `py_webauthn` by Duo Labs). Discoverable credentials, user verification required, `none` attestation | Passwords + TOTP; magic links | No shared secret to phish or leak. A well-known, maintained library |
| 2 | **First-owner bootstrap needs `JARVIS_BOOTSTRAP_TOKEN`** and works only while no user exists. It's serialised with an advisory lock and re-checked in the transaction | Open registration; a CLI-only bootstrap | No open signup window on a public URL. Works from the app without shell access to Railway |
| 3 | **Opaque random session tokens** (`jvs_` + 256 bits). Only SHA-256 hashes are stored. Each session row references one device. Revoking a device revokes all its sessions | JWTs | Revocation is immediate and simple. A database leak doesn't expose usable tokens |
| 4 | **Public routes:** `GET /health` and `POST /auth/{register,login}/{options,verify}`. Registration also needs the bootstrap token. Everything else sits behind a router-level `require_principal` dependency. A test walks every route and checks for 401 | A per-endpoint decorator | One place to get wrong, and the test catches any new route missing the dependency. This is the only exception to rule 13, and it can't be avoided |
| 5 | **`auth_challenges.owner_id` is nullable.** It's NULL for login challenges (owner unknown); registration challenges carry the prospective owner id | A sentinel UUID; stateless signed challenges | The column still exists on every table (rule 10). NULL is honest. Storing challenges server-side keeps them strictly single-use |
| 6 | **Challenges are single-use and short-lived** (default 300 s). They're consumed by an atomic `UPDATE ... WHERE used_at IS NULL AND expires_at > now()`. A failed attempt still consumes the challenge, because routes commit before returning 401 | Delete-on-use; leave the challenge reusable after a failure | Stops replay and repeated guessing against one challenge |
| 7 | **Owner self-service security actions don't go through the policy gate** (logout, list/add/revoke device, and later the kill switch toggle) | Gate everything | The kill switch makes the gate deny everything. Gating these would stop the owner revoking a stolen device during an emergency. The gate governs agent and executor actions |
| 8 | Security events are **audit-logged by service code**: bootstrap, login, failed login on a known device, logout, device add, device revoke | Log only | Rule 5 |
| 9 | **Step-up for sensitive actions.** Adding a passkey, revoking a device, and turning the kill switch **off** need a passkey proof within `JARVIS_STEP_UP_WINDOW_SECONDS` (default 300). Sessions store `authenticated_at`, set at login/bootstrap and refreshed by `POST /auth/step-up/{options,verify}`. Without a recent proof the answer is `403 step_up_required`. Turning the kill switch **on** never needs step-up | Bearer token alone | Added after the Phase 0 independent review. A stolen session token can't add the attacker's passkey, lock the owner out, or re-enable agents |
| 10 | **The last active device can't be revoked** (`409 cannot_revoke_last_device`) | Allow it | There's no account recovery yet (#16), so this would be a permanent lockout |
| 11 | **Outstanding login challenges are bounded** (`JARVIS_MAX_OPEN_LOGIN_CHALLENGES`, default 1000). At the cap, the **oldest unused ones are evicted**; nobody gets a 429 | No cap; refusing with 429 (tried first, rejected in the second review) | Bounds table growth from a `login/options` flood without letting the flood lock the owner out. A very fast flood can still evict a pending challenge, so per-IP limiting (#15) is still required before Phase 3 |
| 12 | **Revoking a device locks all the owner's active devices before counting them** | Lock only the target device | Two concurrent revokes can't both pass the last-device check |

## Consequences and known gaps (follow-up issues)
- **No per-IP rate limiting** on the public auth endpoints yet (#15, required before Phase 3). Eviction keeps the table bounded and logins possible, but a flood faster than about the cap per login attempt can evict the owner's pending challenge.
- **"Device-bound" means bound to the device record,** not cryptographically bound to the client (no DPoP). A stolen token works from anywhere until it expires or the device is revoked. Default TTL is 7 days.
- **No idle timeout,** only an absolute expiry.
- The `rp_id` and `allowed_origins` settings must match the deployed app domain. Mismatches fail closed: verification is rejected.
- **No account recovery** if every passkey is lost. The current path is to reset the database or re-bootstrap. A recovery-code design is needed before the public release (Phase 11).
