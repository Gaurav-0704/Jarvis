# Phase 3: Google integration (stub)

Status: not started. This file only lists the prerequisites for now. The full brief (goal, scope, out of scope, definition of done, owner actions) is written at Phase 3 Step A, from `docs/master-brief.md` section 10.

## Prerequisites: must be closed before any real Gmail data is handled
Owner decision, 2026-11-22. These are the Phase 0 security follow-ups (label `before-phase-3`):

| Issue | What | Why it blocks Gmail |
|---|---|---|
| #15 | Rate-limit the public auth endpoints | The core gets a real public URL with real data behind it |
| #16 | Account recovery when every passkey is lost (design now in #45) | Lockout would strand connected Google tokens and data |
| #45 | Easier device enrollment: link-device code, clearer Add passkey, recovery codes (takes in #16) | Recovery and safe second-device setup must exist before real data is connected |
| #17 | Bind sessions cryptographically (DPoP or similar), plus an idle timeout | A stolen bearer token would reach real email |
| #18 | Audit log: keyed hashes, a least-privilege DB role, an external head anchor | The activity log must be trustworthy once real actions exist |

Phase 3 Step A must check that all four are closed (merged) before it creates any issue that touches Gmail OAuth or mailbox data. If any is still open, Phase 3 starts with these issues first.
