# Phase 8: Emergency calls

Status: **built; at the gate (owner checks pending).** Step A #223, slice 1 #257, slice 2 #285, no-telephony change #321 (all merged); #258 test gaps open. Track D (security and operations) of the parallel build (`docs/ROADMAP.md`, ADR 0019). The roadmap approval (2026-12-04) is the word to start this phase; **no Phase 8 code starts until the executor merges (Track A, Phase 3 slice 4, ADR 0022) and the owner has answered the decisions below.**
Milestone: `Phase 8 - Emergency Calls` (#9). Step A issue: #217.
Base: `main` at `7eb0df3`.
Release tag at completion: `v0.8.0` (proposed at the gate; the owner tags)

## How this phase is built
- Two slices, one PR each, from the latest `main`, targeting `main`, never stacked. Reports go in the PR description.
- Scope is frozen at Step A (this file). A new idea, or a review finding that isn't a real bug or a security hole, becomes an issue for a later phase.
- **File ownership:** this Step A PR creates this file and ADR 0038. **Slice 1 owns** the Phase 8 migration, this file's Results section and the Phase 8 rows in `docs/security/`. Slice 2 adds no migration.
- **Protected paths:** slice 1 adds an action kind to `services/executor/` (ADR 0022's interface: payload schema, DLP field list, rate-limit key, egress purpose with path rules) and an egress purpose to `packages/guardian/egress.py`. Both PRs say so at the top; the owner reviews. `.github/` is not touched.
- Track D never edits `BUILD_STATE.md`, `CHANGELOG.md`, `OWNER_ACTIONS.md`, `ROADMAP.md`, the master brief or another phase's doc; it asks the coordinator. ADRs from 0035-0039 (0037 is held for Phase 6 backups; this phase uses **0038**).
- **Provider:** the owner has no Twilio number yet (skipped for cost). Everything is built and tested against a **fake provider**; the one live call is an owner step at the gate, with its cost stated first.

## Goal
When something urgent goes unanswered, phone the owner. The call goes only to the owner's own verified number, says a fixed sentence with no details, and is placed by the executor under a passkey-signed standing approval. Agents can never cause a call.

## Coverage: the brief's Phase 8 line, word by word
Master brief section 10, item 8 (quoted in full): "8. Emergency calls."

| Brief item | Slice | Issue | Notes |
|---|---|---|---|
| "Emergency" | 1 | #220 | What counts is fixed in code and decided by the owner (D2): Guardian findings of critical severity, and a recovery used, still unacknowledged after the wait (D4). Never an agent's judgement |
| "calls" | 1, 2 | #218, #219, #221 | A voice call to the owner's own verified number through a telephony provider (D6), placed by the executor (ADR 0022) under a standing approval (D3) |

Other brief text that names this work:
| Brief text | Where | How this phase covers it |
|---|---|---|
| Section 6: "Notifications: push; repeated for approvals; phone call only for emergencies." | Slice 1 | A call comes only after the push for the same event went unacknowledged (D4), with a daily cap; approval reminders stay push-only (Phase 1) |
| Section 3, Hermes Agent row: "telephony skill" | Slice 1 | Borrowed as a pattern only: first-party code, one provider behind an interface (rule 12) |
| Section 3, Claude Duet row: "urgency feedback loop (I rate alerts)" | **Not in the Phase 8 line** | Rating whether a call was warranted would tune the rules; shown to the owner as D9, not built here |
| Section 2 rule 1: "Nothing leaves the system without my approval (… message anyone)" | Slices 1, 2 | A call is an outbound message: the standing approval (D3) is the owner's signed approval; calls to anyone else are not possible (D1) |
| Section 2 rule 7: "Security is enforced in code, not prompts" | All | Triggers, number, caps and the spoken text are code; no model call anywhere in Phase 8 |

## Scope

### Slice 1: the call path (`phase-08/slice-1-call-path`; after the executor merges)
1. **#218 Emergency number enrolment.** The owner adds one phone number (E.164) in Settings, with step-up. It is stored sealed (ADR 0009) with a keyed hash for lookups, never logged; audit entries hold its id only. A **verification call** (through the executor, under a one-off approval) speaks a 6-digit code; the owner types it in the app; 5 tries, 10-minute expiry, the code is hashed and never logged (it is an OTP: DLP rule 9). Only a verified number can be called.
2. **#219 Standing approval (D3).** The owner signs, with a passkey, one canonical rule: `{action: "call.owner_emergency", number_id, number_hash, triggers, wait_minutes, max_per_day, min_gap_minutes, text_id, expires_at}`. It follows ADR 0022's signed-approval format (challenge = hash of the canonical rule). Any change re-signs. Turning it off takes no passkey and takes effect at once.
3. **#219 Call action kind in the executor** (`call.owner_emergency`, ADR 0022's interface): payload `{number_id, text_id}` only. Before every call the executor checks:
   - the standing approval's stored assertion (re-verified, as ADR 0022 D3);
   - that the number is the verified one the approval names;
   - the caps (D4);
   - stop-all outbound (#70);
   - the kill-switch rule decided in D8.
   Then it places the call with no transaction open, and records `execute.*` audit entries (ids and codes only).
4. **#219 Telephony adapter and egress.** One provider behind a `Telephony` interface (`place_call(to, text) -> call_id`, `status(call_id)`), with a **fake provider** used by CI, evals and smoke. The Twilio adapter (D6) goes through a new egress purpose, `telephony`: host `api.twilio.com`, `POST` and `GET` on the account's `Calls` path only. The spoken text is sent inline (fixed TwiML `<Say>`, no `<Gather>`, no URL to fetch). **No inbound webhook:** call status is polled (rule 13: no public endpoint; D5).
5. **#220 Escalation (D2, D4).** A job, one process at a time, reads the Guardian's trusted findings (ADR 0036). It calls when a finding of a calling kind stays unacknowledged in the app for `wait_minutes`. "Acknowledged" means marked as seen (`guardian.finding.ack`, ADR 0036). Each call is an audit entry written by code. A forged finding can't trigger a call and a forged acknowledgement can't silence one: only entries keyed with the audit key count, as in ADR 0036. (Anyone who can write the database can always stop calls, as stop-all does; the guarantee is that they can't start one.)
6. Migration (emergency numbers, verification codes, standing approvals, call records; `owner_id` everywhere, text columns sealed); security evals `evals/security/cases/emergency_calls.json`; ADR 0038 accepted; Phase 8 rows in `docs/security/`; this file's Results.

### Slice 2: the app and the gate (`phase-08/slice-2-settings`)
7. **#221 Settings → Emergency calls:** add or replace the number (step-up), verify it, sign or withdraw the standing approval, see the last calls (time, outcome; no number shown in full), and a **test call** button (step-up; one per hour). Tested in the real web build under `/app` and on the iPhone at the gate.
8. **#221 Docs and the live test:** a short operator page (`docs/emergency-calls.md`) covers provider set-up by variable name only (no secrets) and what a call says. The live test is the owner's step at the gate: one test call to their own phone, with the cost stated before they start.

## Rules check (CLAUDE.md, all 13)
| # | Rule | This phase |
|---|---|---|
| 1 | Approval-first | **Applies: a call is an outbound message.** Every call is placed by the executor under a passkey-signed approval: a one-off approval for the verification call, the standing approval (D3) for emergencies. Calls go only to the owner's own verified number (D1). Whether a standing approval satisfies rule 1 is owner decision D3 |
| 2 | No banks, payments, purchases | Complies. The provider bill is the owner's own account set-up; no payment code |
| 3 | Gmail and Calendar scopes | Not applicable |
| 4 | Scope guard | Complies. Only the fixed action `call.owner_emergency`; no agent can propose a call (D2) |
| 5 | Activity log written by code | Complies. Enrolment, verification, approval, each call and each refusal are audit entries written by code |
| 6 | Provenance | Complies. Each call cites the finding (seq) that caused it |
| 7 | Untrusted content quarantine | Complies. Triggers come only from code-written audit entries; no email or web text can reach the call path or its text |
| 8 | Secrets | Complies. Provider credentials are environment variables (`JARVIS_TWILIO_*`, an API key rather than the account's auth token, D6), never logged. The self-audit (Phase 6) gains a check that they are well-formed |
| 9 | Data-loss filter | Complies. The spoken text is fixed and has no data in it. The verification code is an OTP: hashed, never logged. The phone number is sealed and never logged |
| 10 | Multi-user ready | Complies. Numbers, approvals and calls have `owner_id`; one owner's events never call another owner's number. The provider account is instance-wide (like VAPID) |
| 11 | Protected paths | Executor and guardian egress are touched in slice 1: the PR says so; the owner reviews |
| 12 | No third-party marketplaces | Complies. A first-party adapter over the provider's REST API, through the egress client; no SDK unless the owner prefers one (D6) |
| 13 | No public ports; auth everywhere | Complies **only because** there is no inbound webhook (D5). Call status is polled. New routes need a session; changes need step-up |

## Owner decisions needed
Recommendations first. The build follows them unless the owner says otherwise before slice 1 starts.
| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Who can be called | (a) Only the owner's own verified number. (b) Also emergency contacts (other people). (c) Emergency services | **(a), one number.** Calling other people is a message to them (rule 1) and has no consent of theirs. Calling emergency services is out of scope (a false call is harmful) |
| D2 | What is an emergency | Code rules only. Proposed calling kinds: `audit_check_failed`, `self_audit_failed` (critical), `recovery_used` (possible account takeover). Agents or chat requests never trigger a call | **These three**, settings-driven like D3 of Phase 6. Adding kinds later is a reviewed change |
| D3 | How a call is approved | (a) A **standing approval**: a passkey-signed rule, re-verified by the executor on every call, extending ADR 0022 (which signs one action at a time). (b) A per-call approval (impossible: the call happens because the owner isn't answering) | **(a).** It changes ADR 0022's model, so Track A and the owner agree first. Proposed in ADR 0038 |
| D4 | Timing and caps | Push first; call if still unacknowledged after **10 minutes**; at most **3 calls a day**, at least **15 minutes apart**; any hour of the day (no quiet hours for these kinds) | **The defaults**, all settings. Quiet hours: none for critical kinds |
| D5 | What the call says, and acknowledging it | (a) Fixed text, no keypad: "This is your personal assistant. There is an urgent security alert. Please open the app." The owner acknowledges in the app. (b) Press-1 to acknowledge (needs an inbound webhook through the relay, ADR 0030, with the provider's request signature checked) | **(a).** No public endpoint (rule 13), and no details cross the provider. The assistant name is not spoken (the provider would hear it; it adds nothing) |
| D6 | Provider and credentials | Twilio (already in `OWNER_ACTIONS.md`), Vonage or Telnyx. Credentials: an API key scoped to the account, not the main auth token. REST over the egress client, or the vendor SDK | **Twilio, an API key, plain REST through the egress client** (no new dependency). For the gate, a Twilio **trial account** may be enough: it calls verified numbers only, with trial credit. Its limits and prices are checked on Twilio's site at that step, not assumed here |
| D7 | Cost | A number costs a monthly fee and each call a per-minute charge (amounts confirmed from the provider's pricing page before the owner buys anything). The code caps calls per day (D4) | **Accept**, with the cap. The owner buys nothing until the gate |
| D8 | Kill switch and stop-all | ADR 0022 (recommended there) stops the executor while the kill switch is on. (a) The kill switch also stops emergency calls. (b) The kill switch stops agents, not the owner's own alarm; stop-all outbound (#70) stops calls too | **(b).** The kill switch is pulled when something is wrong, which is exactly when the alarm matters. Calls are code-triggered, never agent-triggered. Stop-all outbound is the owner's "nothing leaves" switch and does stop calls |
| D9 | Urgency feedback (brief section 3, Claude Duet row; not in the Phase 8 line) | Let the owner rate each call (warranted or not) to tune the rules | **Later phase** (an issue), not Phase 8 |

## Out of scope for Phase 8
- Calling anyone but the owner; SMS; voice messages with content; inbound calls; press-to-acknowledge (D5).
- Any agent or model involvement in deciding, wording or placing a call.
- A call while the laptop host is off or asleep (ADR 0017): the server can't call when it isn't running. This is stated in the app and in `docs/emergency-calls.md`. A watchdog outside the laptop (a hosted dead-man's switch) would be a separate phase decision.
- Native apps (Phase 9). The settings page is checked in the web build and as a Home Screen web app.

## Definition of done
Every issue: the ten items of `BUILD_PROMPT.md` section 2a, reported pass / fail / n/a in its slice PR. In addition:

| # | Item | Slice |
|---|---|---|
| 1 | A call needs a verified number and a valid standing approval. Each of these is refused by the executor, with an eval and a positive control: a forged or edited approval (payload changed after signing), a revoked or expired approval, a different number, an unverified number, a cap exceeded, stop-all on | 1 |
| 2 | Only the decided kinds call, and only after the wait unacknowledged; acknowledging in time prevents the call; a forged finding row can't trigger a call and a forged acknowledgement row can't silence one; the executor re-checks the finding at dial time (a call row with no trusted finding, or one acknowledged or over a day old since queueing, doesn't dial) | 1 |
| 3 | No agent path: no route, job or model output can create a call or an approval for one (eval scans code and state) | 1 |
| 4 | The number, the verification code and provider credentials never appear in logs, audit details, push payloads or the provider request beyond the `To` field; the spoken text is the fixed text | 1 |
| 5 | The provider is reached only through the egress purpose (method and path allowlisted); no inbound route exists | 1 |
| 6 | Settings → Emergency calls in the real web build under `/app`, and on the iPhone at the gate (owner) | 2 |
| 7 | Live test call to the owner's phone at the gate (owner), with the cost stated first | 2 (owner) |
| 8 | CI green, full tests and security evals pass with counts, smoke passes (fake provider), a fresh-context review per slice, no attribution lines | 1, 2 |

## Owner actions
1. Decisions D1-D9 above, before slice 1.
2. Agree ADR 0038's standing-approval extension to ADR 0022 (with Track A).
3. At the gate: create a Twilio account (trial first, if its limits suit), an API key and a voice-capable number, and put the variables in the environment (names in `docs/emergency-calls.md`; never in chat). Then make one test call. Cost stated before you buy.
4. Review and merge each slice PR (protected paths: executor, guardian egress).

## Owner decisions (2026-12-05)
- The roadmap (ADR 0019) starts this phase; Track D builds it. The executor (Track A slice 4) comes first; there is no Twilio number yet, so a fake provider is used until the gate (coordinator brief, 2026-12-05).
- **D1-D9: "accept Phase 8 recommendations"** (the owner, relayed by the coordinator, 2026-12-05):
  - D1: only the owner's own verified number;
  - D2: code rules only (`audit_check_failed`, `self_audit_failed`, `recovery_used`), never agents;
  - D3: a passkey-signed standing approval;
  - D4: push first, call after 10 minutes unacknowledged, at most 3 a day, 15 minutes apart, any hour;
  - D5: fixed text, no keypad, no inbound webhook;
  - D6: Twilio, an API key, plain REST through the egress client; a trial account for the gate;
  - D7: cost confirmed on the provider's site before buying, capped in code;
  - D8: the kill switch doesn't stop the owner's alarm, stop-all outbound does;
  - D9: urgency feedback in a later phase.
- **Aligned with ADR 0022 (accepted the same day, Track A slice 4):** the kill switch stops every executor action **except** the owner's own emergency call (D8), and stop-all outbound stops that too. The standing approval (D3) uses ADR 0022's signed-approval format (canonical hashing, WebAuthn assertion, re-verified by the executor). Track A has been told (coordinator).

## Owner decisions (2026-12-06, no telephony)
Relayed by the coordinator, 2026-12-06.
- **No Twilio and no Google Voice for now.** The emergency alarm is **repeated push notifications**:
  - When a trusted finding of a calling kind (D2) stays unacknowledged, the distinct `emergency_alert` push (high urgency, re-alerting) repeats at 5, 15 and 30 minutes after the finding, then every hour.
  - The first push is the monitor's ordinary security alert.
  - It stops when the owner marks the finding as seen, or once the finding is a day old.
  - Caps: at most `JARVIS_EMERGENCY_PUSH_MAX_PER_DAY` repeats a day (default 24), one per pass.
  - The kill switch doesn't stop the repeats (D8); stop-all outbound does, as it stops calls.
  - Each repeat is a keyed audit entry written by code, counted only if trusted.
- **Phone calls stay built but are off by default.** They are on only with `JARVIS_EMERGENCY_CALLS_ENABLED=true`:
  - while off, no route proposes a verification call, test call or standing approval (409 `calls_disabled`);
  - the escalation job queues nothing;
  - the executor refuses any queued or approved call (`calls_disabled`);
  - withdrawing still works.
  - Settings shows "Phone calls: off" and says they can be turned on on request.
- **iPhone Focus modes:** Settings explains how to let alerts through (Settings › Focus › each mode › Apps › add the Home Screen app). Apple's documentation for Home Screen web apps offers no "Time Sensitive" notifications (an option for App Store apps), so allowing the app in each Focus is the way to be sure; checked 2026-12-06 against WebKit's web push announcement and Apple's web push documentation.

## Results

### Slice 1: the call path (gate evidence, Definition of done tables and the review are in its PR)
- **#218:** the number is sealed with a keyed hash and set with step-up. It is verified by a call (a one-off passkey approval) whose six-digit code the executor makes at call time and keeps only hashed (five tries, ten minutes).
- **#219:**
  - the standing approval (`mode = 'standing'`, `StandingCallRule`) is signed once in Approvals and re-verified by the executor before every call;
  - the `call.owner_emergency` and `call.owner_verify` action kinds;
  - `jarvis_executor.alarm` and `jarvis_executor.telephony` (fake and Twilio adapters);
  - the `telephony` egress purpose (create and read a call only).
- **#220:** escalation queues one call per trusted, unacknowledged finding of a calling kind past the wait (10 minutes), under a day old. The executor re-checks the finding when it dials and enforces 3 dial attempts a day (failed and in-flight ones count) and 15 minutes apart, stop-all, and the #70 rate limits. A withdrawal is final (signature cleared, keyed entry). The kill switch doesn't stop it (D8), through the real job runner too. A call stuck in `queued` is swept and reported, and a refusal only the owner can fix raises an `emergency_call_blocked` finding and a push.
- Migration 0032 (`emergency_numbers`, `emergency_codes`, `emergency_calls`, job kind `emergency_call`). Evals `emergency_calls.json`: 26 cases, each with a control, plus 9 edge tests; switch-off runs (signature, caps, trusted rows, stop-all, the finding re-check, the withdrawal entry, attempt counting, the late result, the job runner gate, the queued sweep, the blocked-alarm finding, rotation-tolerant hashes) each fail a test. The live call stays an owner step at the gate.

### Slice 2: the app and the gate (gate evidence and the review are in its PR)
- **#221 Settings → Emergency calls** (`apps/mobile/src/emergency/EmergencyCalls.tsx`) lets the owner:
  - set or replace the number (step-up; only its last two digits are ever shown);
  - approve the verification call with a passkey, then type the code;
  - turn emergency calls on (propose and sign the standing approval) or off (no passkey);
  - ask for a test call (step-up, one an hour) and approve it;
  - see the last calls (time and outcome).

  The approval cards describe each call action in words. Checked in the exported web build under `/app` against a local mock core; on the iPhone at the gate (owner).
- **Test call:**
  - a new action kind `call.owner_test`, which needs a one-off passkey approval;
  - the executor places it only to the owner's verified number, saying fixed test words;
  - the kill switch stops it, because only the alarm passes the kill switch;
  - `POST /emergency/test-call` requires a step-up and allows one request an hour.

  No migration.
- **Laptop host:**
  - `compose.yaml` passes the telephony variables to the core;
  - the Twilio API key secret is a secrets-folder file. `init-secrets.sh` creates it empty and `set-secret.sh twilio_api_key_secret` fills it;
  - `test-laptop-stack.sh` checks the new file and a refused malformed value.
- **Self-audit:** a new check `config.telephony` covers malformed or missing Twilio variables and the fake provider on a deployed server.
- **`docs/emergency-calls.md`:** the operator page. It covers what a call says and when it comes, how to turn calls on, and the provider set-up by variable name only, with the cost to check first.
- **Evals:**
  - `emergency_calls.json` gains `test-call-fixed-words-verified-number` and `test-call-step-up-and-hourly-limit`;
  - `self_audit.json` gains `telephony-malformed` and `deployed-fake-telephony`.

  Each has a control.

### Owner decision 2026-12-06: no telephony (#321)
- **The alarm is repeated push:** the distinct `emergency_alert` push for an unacknowledged trusted finding of a calling kind.
  - **Schedule:** 5, 15 and 30 minutes, then hourly, up to a day.
  - **Caps:** 24 a day by default, and one per pass. After a gap, only the newest due repeat is sent.
  - **Switches:** the kill switch doesn't stop it; stop-all, or a missing settings row, does.
  - **Integrity:** only trusted entries count, and an advisory lock stops two processes from both sending.
- **Phone calls stay built but are off by default** (`JARVIS_EMERGENCY_CALLS_ENABLED`). While off, routes refuse with 409, the app's tick skips escalation, and the executor refuses queued, verify and test calls. Withdrawing still works.
- **Settings › Emergency alerts** shows "Phone calls: off" and explains how to let alerts through iPhone Focus modes. Home Screen web apps get no "Time Sensitive" notifications (per Apple's web push documentation), so the note says to allow the app in each Focus.
- **Evals:** `emergency_calls.json`, 34 cases, each with a control, plus edge tests (50 tests in all). They cover the ladder, acknowledging, the caps and scope, the switches, forged rows, calls off, a gap, and two passes at once. Switching off the trusted-row check, stop-all, the cap or the lock each fails a test.

## Gate (prepared 2026-12-06)

### Definition of done
| # | Item | Status | Evidence |
|---|---|---|---|
| 1 | A call needs a verified number and a valid standing approval; each failure is refused by the executor, with a control | **Pass** | Executor refusal evals (#257, #285); still valid with calls turned on |
| 2 | Only the decided kinds, after the wait, unacknowledged; forged rows can't trigger or silence; the finding is re-checked at dial time | **Pass** | #257 evals. For the push alarm: the ladder, acknowledgement and forged-row evals (#321) |
| 3 | No agent path to a call | **Pass** | Code and state scan eval (#257, #285) |
| 4 | The number, code and credentials never appear in logs, audit details, pushes or the request beyond `To`; the spoken and push text is fixed | **Pass** | No-leak eval; fixed push payload test (#321) |
| 5 | The provider only through the egress purpose; no inbound route | **Pass** | Egress eval (#257) |
| 6 | Settings in the real web build; on the iPhone at the gate | **Web: pass (mock core). iPhone: owner step** | #285, #321; gate step 1 |
| 7 | A live test call at the gate | **Not applicable while calls are off** (owner decision 2026-12-06). If calls are turned on later, it becomes the owner's step then, with the cost first | Owner decision |
| 8 | CI green, tests and evals with counts, smoke, a fresh review per PR, no attribution | **Pass** | Each PR |

### Known gaps
- **#258 (open):**
  - the masked-number test covers only the verify-call card;
  - no eval yet checks that the `emergency_call_blocked` finding sends a real push (Track D, next).
- **The alarm works only while the laptop is on and awake** (ADR 0017). There is no outside watchdog.
- **iPhone delivery:** a repeated push still needs the app allowed in each Focus mode. There is no Time Sensitive option for web apps.
- **Phone calls are untested against real Twilio:** they were built and tested against the fake provider only, and are off by default.

### Gate steps for the owner
1. On the iPhone (the Home Screen app), open Settings › Emergency alerts and check it shows "Phone calls: off" and the Focus note.
2. On the iPhone, allow the app in each Focus you use (Settings › Focus › mode › Apps), as the note says.
3. Optional end-to-end check of the repeated push. It costs one recovery code and signs out your other sessions:
   - sign in once with a recovery code (this raises a `recovery_used` finding, one of the calling kinds);
   - wait 5 minutes without marking it as seen, and check that "Urgent security alert" arrives;
   - then mark it as seen in Settings › Security, and check no further repeats come;
   - make new recovery codes afterwards.

