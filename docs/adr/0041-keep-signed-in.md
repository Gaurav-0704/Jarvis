# ADR 0041: Keep me signed in on this device (7 days, absolute)

Status: proposed (Phase 11, issue #397), for the owner's review. Owner decision 2026-12-06 ("Accept all three"): the iPhone Home Screen app keeps the owner signed in for 7 days per device. **Supersedes ADR 0004 decision 1** (web: the token only in `sessionStorage`) for devices the owner marks, and the per-tab key id of ADR 0016 decision 1 for those devices. Everything else in ADR 0004 and ADR 0016 stands. Protected path (auth, rule 11).

## Context
- On web, the session token and the id of its DPoP key are kept per tab in `sessionStorage` (ADR 0004, ADR 0016).
- iOS ends a Home Screen app's page when it is swiped away or evicted. On the next cold launch the token is gone, so the owner signs in with a passkey again: several times a day on the phone.
- The server side was already a 7-day absolute session (`JARVIS_SESSION_TTL_HOURS`, default 168) with a 48-hour idle timeout (ADR 0016 decision 6). It is DPoP-bound (a token without its key is refused), and revocation is checked on every request.
- So what's missing is that the *client* forgets, plus the idle timeout for a phone left unused for a weekend.

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **"Keep me signed in on this device" is a per-sign-in choice** sent with sign-in (`keep: true` on `login/verify`, `register/verify` and the link claim). It is stored on the session (`sessions.kept`, migration). Recovery sessions are never kept | A server-wide setting; keep every session | It is the owner's choice per device. Recovery means something went wrong, so it starts a normal session |
| 2 | **A kept session lasts 7 days from sign-in, absolute**: its `expires_at` is the session TTL capped at 168 hours (so a longer `JARVIS_SESSION_TTL_HOURS` never lengthens it), and it never slides. Its idle limit is at most that same 7 days (`JARVIS_SESSION_KEPT_IDLE_HOURS`, default 168, at most 168). An unkept session keeps the 48-hour idle limit. After expiry a passkey sign-in is needed | A sliding session; refresh tokens | Sliding with no end is what the owner ruled out. A phone left unused over a weekend should still be signed in on Monday, but never past day 7 |
| 3 | **Where it is kept (web)**: for a kept session the app also stores `{token, key id, expires_at}` in IndexedDB, in the same database as the non-extractable DPoP key (ADR 0016). On a cold start it is copied back into the tab's session storage. Nothing goes in `localStorage` | `localStorage`; an httpOnly cookie | IndexedDB already holds the key, which can sign but can't be exported, so the token on disk is useless without it. `localStorage` stays forbidden for bearer secrets. A cookie brings back CSRF (ADR 0004) |
| 4 | **Default: on for the Home Screen app, off in a browser tab.** The app checks `display-mode: standalone` or `navigator.standalone`. The owner can change it on the sign-in screen each time | Always on; always off | See "What the default protects against" |
| 5 | **It ends at once, server-side.** These already revoke and are checked on every request: sign-out (`auth.logout`), Settings → Devices → Revoke (every session of that device), recovery (every other session). New: **turning the kill switch on, or turning "Stop all outbound" on, revokes every kept session of the owner except the one that pressed it**, and that one becomes unkept (48-hour idle limit; the app drops its stored copy straight after the toggle). Pressing either again ends sessions kept since | Leave the switches out | Both are "something is wrong" buttons. A kept session on a lost phone is exactly what they should end. Ending the caller's own session too would sign the owner out mid-emergency, and turning the switch off needs a passkey anyway |
| 6 | **Nothing else changes for kept sessions**: every approval is still signed by a passkey over the exact proposal (ADR 0022), and `require_recent_auth` still guards sensitive settings (step-up, default 5 minutes). A kept session has `authenticated_at` from its sign-in, so after 5 minutes it steps up like any other | A longer step-up window for kept sessions | Being signed in is not consent to act. Only reading and proposing are covered by the kept session |
| 7 | **The app forgets the stored copy** on sign-out, on any 401 (a revoked, expired or idle session), when it is past `expires_at`, and when the server says the session isn't kept | Only on sign-out | The server is the authority. The stored copy never outlives what the server accepts |

## What the default protects against, and what it doesn't
**On for the Home Screen app.** It is installed on a phone the owner carries, behind the phone's lock, used many times a day.
- Protects against: a token copied off the phone (a log, a backup of browser storage, a screenshot of storage, another app) is useless, because the DPoP key can't be exported and every request needs a fresh proof from it. A lost phone is handled by Revoke or the kill switch from another device, effective on the next request.
- Doesn't protect against: someone who unlocks the phone, or malware running as the owner on it, has a signed-in app for up to 7 days. They can read everything the app shows, but they can't approve anything (each approval needs the passkey, so Face ID or the device PIN) or change sensitive settings without a passkey check.

**Off in a browser tab.** Desktop browsers are more often shared, profiles are synced and backed up, and closing the tab ending the session is what people expect there (ADR 0004).
- With it off, a browser tab behaves exactly as before: the session ends with the tab.
- If the owner turns it on in a desktop browser, the same limits apply as on the phone: anyone using that browser profile is signed in until revoke, the kill switch, sign-out or day 7.

**Not covered in either case:**
- Script on the app's own origin while the page is open (ADR 0016, "What this does not protect against"). A kept session makes the window longer: it is open whenever the app is open in the 7 days, not only in one tab's lifetime. The CSP and the bundle checks remain the control.
- Private browsing, or a browser that blocks IndexedDB: nothing is kept, and it behaves as before.

## Consequences
- Migration (number from the coordinator): `sessions.kept boolean NOT NULL DEFAULT false`. Existing sessions are unkept.
- `authenticate` takes the idle limit per session (`kept` → `session_kept_idle_hours`).
- The kill-switch route revokes the owner's other kept sessions and unkeeps the caller's (audited: `auth.sessions.revoked`, with `reason: kill_switch` and a count).
- The app gains a checkbox on the sign-in, setup and link screens, and an IndexedDB session record (`apps/mobile/src/auth/tokenStore.ts`, `apps/mobile/src/api/dpop.ts`).
- Tests:
  - a kept session survives a reload or cold start;
  - it is refused at 7 days;
  - unkept sessions still end after 48 hours idle;
  - a revoked device and a kill switch end a kept session on the next request;
  - a kept token without its key is refused;
  - an approval from a kept session still needs the passkey.
- Evals: session_binding cases for a kept session (no proof, another key, after revoke, after the kill switch, after stop-all, after 7 days).
- On a cold start the app restores the kept session only into a tab that has no DPoP key of its own yet (a device link in progress keeps its key); an expired record is deleted with its key.
- A device has one kept record, shared by its tabs. A tab deletes it only when it holds that same session (same token), so another tab signing in unkept, signing out or learning its own session isn't kept never ends a session kept elsewhere or leaves that session's key orphaned.
- Turning the kill switch or "Stop all outbound" **on** needs no step-up (stopping must be easy). So someone holding any live session of the owner can end the owner's kept sessions on other devices. That is a nuisance (the owner signs in again with a passkey), not an escalation: it grants no access, and turning either switch off still needs a fresh passkey.
- `authenticate()` takes both idle limits as required arguments, so a new caller can't silently apply the 48-hour limit to kept sessions.
- The audit records the keep choice on every sign-in path: `auth.login`, `auth.owner.bootstrap` and `auth.link.claim` carry `{"kept": …}`.
