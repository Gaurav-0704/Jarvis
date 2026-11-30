# ADR 0013: Auth rate limits, recovery codes, and the commit before the response

Status: proposed in the Phase 3 slice 1 PR (2026-11-30), for the owner's review. Issues #15, #16 (recovery part of #45), #96.

## Context
Phase 3 connects real Google data, so the owner decided (2026-11-22, 2026-11-30) that before it:
- the public auth routes need rate limits (#15);
- losing every passkey must not mean losing the account and its data (#16, designed in #45 without passwords);
- the smoke test, the end-to-end gate, must stop failing at random on an auth or session check (#96).

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **The request's commit lands before its response is sent:** `DbSession = Depends(get_db, scope="function")` | Committing at the end of every route; middleware | FastAPI 0.165 runs `yield` dependencies' exit code after the response by default. `get_db` commits there, so a client's next request could read before the commit. A 10 ms injected delay reproduced the smoke failures (bootstrap verify, `/auth/me`, "passkey login 200"); the fix holds with a 300 ms delay. One line covers every route. No route hands the request session to a background task (chat and capture runs open their own) |
| 2 | **Rate limits in process memory**, a sliding window per bucket: per client IP and global. Ceremonies (login, bootstrap, recovery verify): 30/min per IP, 1,500/min overall. Recovery-code redemption: 5 per 15 min per IP, 250 overall. The global caps are backstops at 50 addresses' worth, so fewer than 50 flooding addresses can't lock the owner out (independent review, round 1) | A Postgres table of hits; Railway or a CDN in front | Railway runs one replica. A table adds a write per public request and stores client addresses. Memory is bounded (10,000 keys, least recently used out). During a deploy overlap the limit is at most doubled for a minute, which is acceptable |
| 3 | **A hit refused by its IP's limit does not count against the global one** | Count every hit globally | Otherwise one address could use up the global budget and lock the owner out |
| 4 | **Client IP: `X-Real-IP` in staging and production, the socket peer locally.** IPv6 clients are keyed by their /64 (one host usually holds a whole /64). A missing or unparseable header → one shared "unknown" key | uvicorn `--proxy-headers` with `X-Forwarded-For` | Railway staff (Central Station answers, 2026) say the public edge overwrites `X-Real-IP` and `X-Forwarded-For` on every request and recommend reading `X-Real-IP` directly over uvicorn's wildcard proxy trust. This is staff guidance, not a versioned contract; the global limit bounds the damage if it changes. Private-network callers (`*.railway.internal`) could set the header, but nothing else in the project talks to the core that way |
| 5 | **The cap on open unauthenticated challenges stays** (evict oldest, never refuse) | Refuse at the cap | Unchanged from Phase 0: refusing would let a flood lock the owner out |
| 6 | **Ten one-time recovery codes per set**, each 20 characters from a 30-letter alphabet without look-alikes (`ABCD-EFGH-JKMN-PQRS-TVWX`): a 6-letter lookup part (about 29 bits) and a 14-letter secret part (about 69 bits) | One long secret checked against every row; passwords; SMS or email codes | The lookup finds candidate rows without a scan; the secret is what is checked. 69 bits behind a strict rate limit can't be guessed. No passwords, SMS or email (#45) |
| 7 | **Stored hashed only:** SHA-256 of the lookup part; a 16-byte salt plus scrypt (N=2^14, r=8, p=1) of the secret part. Shown once with `Cache-Control: no-store`; never logged or audited | Storing them encrypted | The codes are never needed again after they are shown. Unknown and malformed codes still run one scrypt. Not perfectly uniform: a right lookup with a wrong secret also writes an audit entry, so its timing can tell an attacker the lookup part exists (29 bits, rate limited); the secret part still protects the code |
| 8 | **Issuing needs a passkey step-up** and replaces the previous set | Issuing without step-up | A stolen session token alone must not mint a way back in |
| 9 | **Redeeming spends the code at once**, before the passkey registration; a failed or abandoned registration doesn't give it back. Concurrent redeems of one code: exactly one wins (an atomic `UPDATE ... WHERE used_at IS NULL`) | Spending it only on success | #45 asks for it: it stops replaying one code through repeated failed registrations |
| 9b | **A recovery challenge dies with its set:** issuing a new set deletes the owner's open recovery challenges, and finishing a recovery re-checks that its code still exists | A code redeemed (perhaps by a thief) before the owner replaced the set could otherwise still finish until the challenge expired |
| 10 | **Recovery revokes every existing session of the owner** and signs in on the new passkey. Devices are not revoked | Revoking every device too | The owner may find a lost device; revoking a device is one passkey-checked action in Settings afterwards. Sessions on a lost device are what matter |
| 11 | **Every step is an audit entry by code** with ids and counts only: `auth.recovery_codes.issue`, `auth.recovery.redeem`, `auth.recovery.failed` (right lookup, wrong secret), `auth.recovery.complete` | — | Rule 5. There is no Guardian monitor yet (Phase 6); the audit entries are the security event it will read |

## Consequences
- Public routes are `register/*`, `login/*` and `recover/*`; all are rate limited. Every other route still needs a session.
- New table `recovery_codes` (migration 0023): `owner_id` with cascade, hashes only, no text columns.
- The app has a Recovery codes card in Settings and "Use a recovery code" on the sign-in screen.
- The smoke test checks recovery and the login flood limit, and runs in CI on every push.
- Not built here (moved to the pairing phase, owner decision 2026-11-30): the link-device code flow and the Add-passkey copy in #45.
- Recovery codes are also a DLP kind (`RECOVERY_CODE`, guardian change in its own commit), so a code pasted into chat never reaches a model, a log or the audit log (rule 9).
- uvicorn's own access log still records the client address of each request (it did before this change); the limiter adds none.
