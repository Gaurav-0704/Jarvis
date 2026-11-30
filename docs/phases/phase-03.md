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

### Must fix before Phase 3 starts (owner decision, 2026-11-30)
| Issue | What | Why |
|---|---|---|
| #96 | The local smoke test fails intermittently on an auth or session check | The smoke test is the end-to-end gate; an unexplained auth failure can't go into a phase that holds real Google tokens |

### Untrusted-content and outbound hardening (owner decisions, 2026-11-25)
Created during Phase 2 from known incidents (milestone "Phase 3 - Google"). Each must be done before the work it names:

| Issue | What | Before |
|---|---|---|
| #66 | Verifier prompt-injection hardening and an eval for untrusted sources | Any email reaches an agent or the verifier |
| #67 | Email HTML to visible text only; hidden text dropped and flagged (ShadowLeak, Gemini sidebar injection) | Any email body reaches an agent, the verifier or a summary |
| #68 | Never fetch a URL from untrusted content without the owner's approval | Any agent can cause a fetch |
| #69 | Egress allowlist for the core service | The core talks to Google |
| #70 | Executor outbound rate limits per recipient and per hour, and a "stop all outbound" control | The executor runs its first outbound action |

Phase 3 Step A must check that all four are closed (merged) before it creates any issue that touches Gmail OAuth or mailbox data. If any is still open, Phase 3 starts with these issues first.
