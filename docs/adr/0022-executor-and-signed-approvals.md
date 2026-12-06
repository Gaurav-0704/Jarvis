# ADR 0022: The executor and signed approvals

Status: **accepted by the owner, 2026-12-05** ("accept all recommendations"; refinements below, recorded in `docs/phases/phase-03.md`). Protected paths: `services/executor/`, approval code, `packages/guardian/` (egress paths). Issues: see the slice 4 list in `docs/phases/phase-03.md`.

## Context
Slice 4 is the first time anything leaves the system on the owner's behalf: Gmail drafts (compose scope) and events on the assistant's own Google calendar (app-created calendar scope). CLAUDE.md rule 1: nothing leaves without an explicit, *signed* user approval; agents only create proposals; only `services/executor` runs approved actions and verifies the approval first. Rule 5: the executor writes the audit entry. Tracks B (Phase 7) and D (Phase 8) wait on this executor, so its interface must serve later action kinds too.

Today `approvals` rows exist (Phase 1, read-only), there is no approve endpoint, and nothing executes.

## Proposed decisions (each needs the owner's yes)

### D1. Where the executor runs
**Recommendation: a separate package `services/executor/src/jarvis_executor`, run in-process by the core's job worker, with code boundaries enforced by repo tests.**
- Only the executor package may build a `google_write` egress client (a new egress purpose, D6), and only the `execute` job handler may import the executor. Both are checked by repo tests, the same way the model and egress boundaries are checked today.
- Alternative: a separate process with its own database role, the only one able to decrypt write tokens. This is stronger isolation, but on the v1.0 laptop host (ADR 0017) both processes would share the same machine and keyring, so it adds operating cost for little gain now. Revisit at Phase 4.

### D2. What a signed approval is
- **The proposal is canonical data, not text.** It is `{approval_id, owner_id, action, payload, expires_at}`, where `payload` is the exact typed request the executor will send (draft: to, subject, body, in-reply-to; event: title, start, end, time zone, no attendees). It is serialised canonically (sorted-key JSON) and hashed: `payload_hash = SHA-256`. The payload is stored sealed.
- **Approving is a passkey assertion over that hash.** `POST /approvals/{id}/approve/options` returns a WebAuthn challenge equal to `SHA-256("jarvis/approval/v1" || canonical proposal)`, with user verification required. `POST /approvals/{id}/approve/verify` checks the assertion like a sign-in (signature, origin, RP id, counter), then stores the assertion (authenticator data, client data, signature, credential id). The approval is then marked approved and an `execute` job is queued.
- **Rejecting needs a session only, no passkey.** Saying no must be easy.
- Every approve and reject also writes a `Decision` row (master brief section 4 item 10, permanent decision log) and an audit entry.
- **Standing approvals (room left for Phase 8 decision D3):** the canonical proposal carries a `mode` field, `once` (slice 4) or `standing`. A standing approval signs a *template*: the action kind, fixed parameters and limits (for example, "call this number, at most N times a day"), not one payload. Each use is checked against the template, and the stored assertion is re-verified on every use exactly as in D3. Only `once` is built in slice 4. The hash input is versioned (`jarvis/approval/v1`), so `standing` can be added without changing existing approvals.
- **Batching:** none in slice 4. One passkey per approval. The research note in the brief (owners approve 93% of prompts) argues for diff-style cards and an extra confirm for high risk; slice 4 ships the card with risk, verifier result and a diff, and leaves batching to a later issue.

### D3. What the executor checks, every time, before acting
In one locked transaction, with no network call inside it:
1. The approval belongs to the owner, is `approved`, not expired, and not already executed.
2. **It re-verifies the stored assertion itself:** the ECDSA or EdDSA signature over `authData || SHA-256(clientDataJSON)` with the passkey's stored public key, and that `clientData.challenge` equals the hash recomputed from the payload stored *now*. A payload edited after approval fails here. It does not re-check the counter: that was checked once at approval.
3. Stop-all outbound is off (#70; read fresh, failing closed), for every action kind without exception. **The kill switch also stops the executor** (owner decision): nothing runs, even what was already approved. **The one exception is action kinds marked `owner_alarm`** (Phase 8 decision D8: the owner's own emergency call). The kill-switch check skips them; stop-all does not.
4. The rate limits allow it (#70, per owner, serialised like the spend guard).
5. The outbound DLP filter finds nothing in the payload (D5).

Then it marks the approval `executing`, commits, calls Google with no transaction open, and records `executed` or `failed` with the Google object id (draft id, event id) in a new transaction. The audit entry is written by the executor: `execute.started`, then `execute.done` or `execute.refused` (reason code) or `execute.failed`. Ids and codes only.

### D4. Exactly once
- **Calendar:** the event id is derived from the approval id (Calendar allows a client-chosen base32hex id), so a retry after a crash gets "already exists" and is treated as done.
- **Gmail drafts:** Gmail has no idempotency key. After a crash between the call and the `executed` write, the retry first lists drafts for a marker header (`X-Jarvis-Approval: <approval id>`, set by code) and adopts the draft it finds. A duplicate *draft* is the worst case; drafts are never sent.
- `executing` rows older than the lease are swept to `failed`, never re-run automatically. The owner chooses to retry, which needs a new approval.

### D5. Outbound DLP
The DLP filter runs **when the proposal is created**, so the owner approves the redacted text they actually see. The executor runs it again before acting and refuses (it does not silently redact) if anything is found, because a payload that changes after approval is a bug or an attack. The URL-token rule (#165) applies too.

### D6. Google scopes and the egress allowlist for writes
- **Rule 3 nuance (owner decision needed):** Google's `gmail.compose` scope ("Manage drafts and send emails") also lets the holder *send* drafts (`drafts.send`). Rule 3 allows compose and forbids `gmail.send`, so compose is within the rule. But the *capability* to send exists at Google. **Proposed mitigation, enforced in code:** a new egress purpose `google_write` whose allowlist is **host plus method plus path**: `POST /gmail/v1/users/me/drafts`, `GET /gmail/v1/users/me/drafts` (the D4 lookup), and the Calendar paths below. `drafts/send`, `messages/send` and every other path are refused by the transport and audited like any egress block. A repo test fails CI if the string `send` appears in a Gmail write path anywhere in the executor.
- **Calendar:** `https://www.googleapis.com/auth/calendar.app.created` only. The executor creates the assistant's calendar once (named from the assistant-name setting), stores its id, and only ever touches events on that calendar. Allowed paths: `POST /calendar/v3/calendars` (create once), `POST /calendar/v3/calendars/{that id}/events`, `GET` on the same.
- **No attendees on events in slice 4**, and `sendUpdates=none` is always set by code. An event with attendees makes Google email other people, which is a message to someone (rule 1). That needs its own approval design (recommendation: Phase 10 or later).
- **Consent is incremental and opt-in:** Settings gets separate switches, "Let the assistant create Gmail drafts" and "Let the assistant add events to its own calendar". Each one re-consents with the *exact* scope set (readonly plus whatever is enabled). Slice 3's check is generalised from "exactly gmail.readonly" to "exactly the set requested". `include_granted_scopes` stays off. Turning a switch off re-consents with the smaller set and revokes the old grant.

### D7. Who proposes, and quarantine (rule 7)
- **Calendar proposals:** from the reader's `meeting` items (typed fields only), proposals are rendered by code ("Meeting invite from x.com, 2026-12-08 15:30, 60 min"). Chat requests ("put the dentist on my calendar Tuesday 3pm") go through the existing router and Life Admin path, which already handles owner text and is not untrusted.
- **Draft replies (owner decision needed):** a draft written by a model that reads the email would break quarantine. **Recommendation:** a draft is composed only from the **owner's own instruction** in chat ("reply to the power company that I'll pay Friday"). The reply's addressing (To, Subject `Re:`, In-Reply-To, thread) is filled in by code from the stored email. The drafting model sees the owner's words and the reader's typed fields, never the email text. The cost is that replies can't quote or answer the email's specifics without the owner saying them. The alternative is a quarantined drafter whose output is free text, which reopens the injection channel ADR 0014 closed.

### D8. #70 rate limits and stop-all
As specified in #70. The defaults (owner to confirm) are: per recipient 3/hour and 10/day; per action kind 10/hour and 30/day; total 20/hour. Raising a limit needs step-up. Stop-all is a Settings switch plus an authed route. Turning it on needs no step-up; turning it off needs step-up. Both are audited and shown in the app while on.

**As built (slice 4, #232):** the #70 limits are the code defaults above, with **no way to raise them**: there is no owner setting yet, so "raising a limit needs step-up" has nothing to guard today. Owner overrides (lower freely, raise with step-up, audited) and the once-per-window notice are #227. Also as built: an interrupted run (crash, lost lease, failed final write) is never resumed. The executor's own check marks it `failed` (`interrupted`) when its job runs again, and a sweep in the app's background loop does the same for rows stuck in `executing` past the job deadline. Drafts carry the `X-Jarvis-Approval` marker and a Message-ID derived from the approval; the Message-ID is what a retry searches for.

## Consequences
- The first executor touches four protected areas (executor, approval routes, guardian egress, CI tests). The slice 4 PR is marked for owner review.
- Tracks B and D get a stable interface: an action kind registers a payload schema, a DLP field list, a rate-limit key function and an egress purpose with path rules. Adding a kind is a reviewed change to the protected package.
- Existing Gmail connections must re-consent before drafts or calendar work. The app asks.

## Open questions for the owner
1. D1: executor in-process (recommended) or a separate process now?
2. D3: should the kill switch also stop already-approved actions? (Recommended: yes.)
3. D6: accept `gmail.compose` with the code-enforced path allowlist? (It is the only Google scope that creates drafts.)
4. D6: no attendees on calendar events in slice 4? (Recommended: yes.)
5. D7: drafts only from the owner's own instruction, never from a model reading the email? (Recommended: yes.)
6. D8: the rate-limit defaults.
