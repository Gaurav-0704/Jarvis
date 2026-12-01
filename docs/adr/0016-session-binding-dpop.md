# ADR 0016: Sessions bound to a client key (DPoP-style proofs) and an idle timeout

Status: proposed in the Phase 3 PR `phase-03/slice-2b-session-audit` (2026-11-30), for the owner's review. Issue #17. The owner chose a DPoP-style proof (RFC 9449) on every authenticated request (2026-11-30). Supersedes the "bearer token" part of ADR 0002 and ADR 0004 for the web app.

## Context
A session was bound to a device *record*, not to anything the client holds. A token copied out of the browser (an extension, a malicious script for a moment, a log, a screenshot of storage) worked from anywhere until it expired (7 days) or the device was revoked. There was no idle timeout.

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **A per-sign-in P-256 key made with WebCrypto as non-extractable**, kept in IndexedDB (a `CryptoKey` is stored without being exported); its id is kept per tab in `sessionStorage` next to the token (ADR 0004). Each sign-in (login, first-owner setup, recovery) makes a new key and deletes the old one; sign-out deletes it | One long-lived device key; a key in `localStorage` (must be extractable) | Non-extractable means page script can ask the browser to sign but can never read the private key. A fresh key per sign-in limits what one key is worth |
| 2 | **Binding at session creation:** `register/verify`, `login/verify` and `recover/verify` need a proof (no `ath`); the new session stores the key's RFC 7638 thumbprint (`sessions.jkt`). No proof, no session. Adding a passkey creates no session; its requests are authenticated and so carry a proof of the bound key like any other | Binding on the first request after sign-in | The key must be committed to before the token exists, or a stolen token could be bound to the thief's key |
| 3 | **Every authenticated request carries a proof**: a compact JWS, header `{typ: dpop+jwt, alg: ES256, jwk}` (exactly these, public key only), claims `htm` (method), `htu` (URL without query or fragment), `iat`, `jti` (16-128 chars), `ath` (base64url SHA-256 of the token). The core checks the signature, that the key's thumbprint is the session's, the method, the path, `iat` within 60 s before to 30 s after now, `ath`, and records the `jti` (hashed, per key) so a proof works once. Any failure is a 401 with `WWW-Authenticate: DPoP algs="ES256"`. `Authorization: DPoP <token>` (the app) and `Bearer <token>` are both read; the proof is required either way | Server nonces (RFC 9449 section 8); proofs only on writes; mTLS | Nonces cost a round trip per request and the window plus `jti` replay check already stop reuse. Proofs on every request are what the owner asked for. Accepting the Bearer name doesn't weaken anything because the proof is mandatory |
| 4 | **`htu` is matched on the path** against each allowed app origin and the URL the server saw | Exact match against one configured origin | The core sits behind Railway's edge (it sees `http://` internally); the method and the path are what tie a proof to one endpoint |
| 5 | **Replay records commit on their own transaction**, before the route runs, and expire after 2 minutes (`dpop_proofs`, owner-scoped, purged per key) | Recording in the request's transaction | A request that fails and rolls back must still have spent its proof |
| 6 | **Idle timeout**: `sessions.last_seen_at` is updated at most once a minute; a session unused for `JARVIS_SESSION_IDLE_HOURS` (default 48) is refused, alongside the absolute expiry (`JARVIS_SESSION_TTL_HOURS`, default 7 days) | Sliding expiry only | The owner set 48 hours |
| 7 | **Sessions from before this change have no key and are refused**: everyone signs in once after the deploy | Grandfathering them until they expire | A grandfathered token is exactly the stolen-token case |
| 8 | **Native apps (Phase 9) aren't covered yet**: the client without WebCrypto and IndexedDB sends no proof, so the core refuses it. Native needs a key in the platform key store | A bearer fallback for native | No native app exists; a fallback would be a bypass |

## What this does not protect against
- **Script running on the app's own origin while the page is open** (an XSS, a malicious dependency in the bundle) can ask the browser to sign with the key and make any request the app can. The key can't be taken away, so the attack ends when the page closes, but while it is open it is as good as the user. The CSP (`script-src 'self'`, ADR 0005), the bundle check and hash-pinned dependencies are the controls there; step-up still guards the sensitive actions.
- **A compromised browser or device** (malware with the user's privileges, a hostile extension with access to the page) can do the same.
- **A proof captured together with its request** can't be replayed (the `jti`), but the request it was made for already happened.
- **Clock skew**: a device clock more than 60 s behind or 30 s ahead of the core fails every request with 401 (sign-in again won't help). Phones and laptops sync time; if this shows up, add RFC 9449 server nonces.
- **Private browsing** where IndexedDB is unavailable: the key lives in memory, so a reload signs the user out.
- The token alone is no longer enough, but **the token plus the key together** (the same device, signed in) is a full session until revoke, idle timeout or expiry.

## Consequences
- Migration 0024 (`sessions.jkt`, `sessions.last_seen_at`, `dpop_proofs`); every session is signed in again after deploy.
- The app's API client signs every request (`apps/mobile/src/api/dpop.ts`); tests, the soft authenticator and the smoke test sign proofs (`softauthn.ClientKey`, `DPoPAuth`).
- CORS allows the `DPoP` header (local development only; the app is same-origin).
- A pre-existing lock-order deadlock in device revocation (two concurrent revokes) surfaced in testing and was fixed: devices are now locked in id order.
- OWASP Agentic ASI03 Identity and Privilege Abuse (a stolen session token can't be used elsewhere). Evals: `evals/security/cases/session_binding.json` (19 cases: no proof, another key, another session's key, replay, concurrent replay, another URL, method or host, stale and future proofs, another token, no `ath`, tampered claims, `alg: none`, a private key in the header, an unbound session, an idle session, sign-in without a proof), each with a control that the same session with a fresh proof still works.
