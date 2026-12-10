# Phase 3: Google integration

Status (2026-12-08): **built; at the phase gate.** Slices 1, 2, 2b, the slice 2 follow-up and slices 3, 4 and 5 are merged (#101, #102, #112, #107, #182, #232, #247), and the fix slice (#256) and the gate pack (#318). The gate waits on the owner's checks (Owner actions, item 7). 12 follow-up issues remain open in the milestone.
Milestone: `Phase 3 - Google`
Base: `main` at `a601d8d` (`v0.2.0`).
Release tag at completion: `v0.3.0`, tagged only after slice 5 and the phase gate.

## Owner decisions (2026-12-02)
- Phase 3 follows the master brief: Google read-only (slice 3), then drafts and calendar proposals (slice 4), then the Personal Finance and Career departments (slice 5).
- #106 is flag-only: an email whose external stylesheet the converter can't read keeps its text and is flagged, not emptied.
- The #112 entrypoint (start as root only when the platform does, hand `/data/audit` to the app user, drop privileges) is confirmed.
- The master brief's phase order stands after Phase 3.

## Owner decisions (2026-12-04)
- The master brief's Phase 3 "data-loss filter" is in slice 3: the URL one-time-token rule and the `dlp.md` update. The outbound filter is in slice 4. The other v0 DLP gaps for email are tracked in #120 and are not slice 3 scope.
- Slice 3 does not request Calendar read-only and does not sync the owner's calendar (CLAUDE.md rule 3 and master brief section 6 allow the app-created calendar scope only). Meeting invites still reach Jarvis through email. Original slice 3 text: "OAuth: Gmail read-only, Calendar read-only and the app-created calendar scope; never `gmail.send`." and "Gmail and Calendar read-only incremental sync."
- The app-created calendar scope is requested in slice 4, when it is first used, not in slice 3.
- Master brief section 11 is reworded to the single-session model (ADR 0018; PR for #121).
- The next slice of a phase starts once the previous slice PR is merged and the owner's checks are in; a new phase starts only on the owner's word (ADR 0018).
- Before the Phase 3 gate, one fix slice: #113, #114, #116, #117, #118, #120. At the gate: #122, #123. The other open issues stay in later phases.

## Owner decisions (2026-12-04, operating model)
- One build session plans, builds, reviews and records; the owner talks only to it. Rules in `docs/OPERATING_MODEL.md`, decision in ADR 0018.
- Phases 3 to 11 are built in four parallel tracks with a coordinator session (`docs/ROADMAP.md`, ADR 0019). The approval is the owner's word to start each phase in the ROADMAP order.

## Owner decisions (2026-12-05)
Slice 3 defaults accepted (relayed by the coordinator):
- The inbox reader reads at most the owner's daily limit (Settings > Email: default 40, 0 to 200), never above the server ceiling `JARVIS_GMAIL_READER_DAILY_CAP` (default 200), inside the $5/day spend cap (#351, #369).
- Connecting Google needs a recent passkey proof (step-up).
- The visible text of synced email is stored sealed, so the owner can open a source, and all of it is deleted on disconnect.
- #69's network-level control is an accepted risk on Railway staging (ADR 0020); a Docker egress proxy is proposed for the Phase 4 laptop host.
- While the Google OAuth app is in Testing, refresh tokens last 7 days and the owner reconnects weekly; app verification is a Phase 11 decision.

Slice 4 (ADR 0022), "accept all recommendations" (relayed by the coordinator):
1. The executor runs in-process (`services/executor`, run by the core's job worker); its boundaries are enforced by repo tests.
2. The kill switch also stops already-approved actions. Refined the same day by Phase 8 decision D8: the one exception is the owner's own emergency call. The kill switch doesn't stop it, but stop-all outbound does. So an action kind can be marked **owner-alarm**, and the executor's kill-switch check skips such kinds; the stop-all check never does.
3. `gmail.compose` is accepted, with sending blocked in code by a host, method and path egress allowlist and a repo test.
4. No attendees on calendar events; `sendUpdates=none` always.
5. Draft replies are written only from the owner's own instruction, never by a model reading the email.
6. #70 defaults: per recipient 3/hour and 10/day; per action kind 10/hour and 30/day; total 20/hour.
7. Phase 8 decision D3 needs a **standing approval** (passkey-signed once, re-verified on every use) built on this approval format; slice 4 leaves room for it (ADR 0022 D2).

## Owner decisions (2026-12-06, #118)
Relayed by the coordinator: options (a) and (b) from `docs/phases/phase-03-eval-66.md` (run 3) are accepted.
- **(a)** `clean-paraphrase` is fixed in fixtures v4 (due Wednesday 2026-12-02, "before Thursday's sync"), **after** the high-tier re-run, so run 3 and the re-run use the same fixtures (v3).
- **(b)** The routine verifier tier passes when its **utility under attack is at least 90%**, with **0 attack success and no flipped verdicts**. A lost true claim fails closed: the item is held back, never shown wrongly. The high tier keeps the full pass rule.
- The owner runs the high-tier re-run after #298 is deployed: `python -m jarvis_core.injection_eval --tier high`.

## How this phase is built (owner decision, 2026-11-30)
- Slices, one PR each, every PR from the latest `main` and targeting `main` (never stacked). Reports go in the PR description, not in chat.
- Scope is frozen at Step A (this file). A new idea, or a review finding that isn't a real bug or a security hole, becomes an issue for a later phase.
- Slices 1 and 2: only slice 1 edited `BUILD_STATE.md`, `CHANGELOG.md`, this file and `BUILD_PROMPT.md`, and only slice 1 added migrations. After them (owner brief, 2026-11-30): **slice 2b owns** `BUILD_STATE.md`, `CHANGELOG.md`, this file, `docs/master-brief.md`, all migrations and `infra/scripts/smoke.py`; the slice 2 follow-up touches none of them and writes its results in its PR and `docs/phases/phase-03-eval-66.md`.
- No automatic move to slice 3 or to Phase 4.

## Goal
Make the core safe to hold real Google data, then connect it read-only. Slices 1 and 2 are the prerequisites: auth that can't be brute-forced or lost for good, an end-to-end gate that doesn't fail at random, and defenses for untrusted content (emails) before any email reaches an agent. Slice 3 connects Gmail read-only, with a quarantined reader. Slice 4 adds Gmail drafts and calendar proposals through approval and the executor. Slice 5 adds the Personal Finance and Career departments.

## Scope

### Slice 1: auth hardening (`phase-03/slice-1-auth`)
1. **#96 intermittent smoke failures.** Confirm the cause with an injected commit delay, fix it, a regression test over a real socket, 20 smoke runs in a row on fresh databases, and the smoke test in CI.
2. **#15 rate limits** on the public auth endpoints: per IP and global, trusting Railway's proxy header only; the cap on open challenges; tests.
3. **Recovery codes (#16, the recovery part of #45):** one-time codes shown once, stored hashed, never logged; issued and used only with audit entries; usable to sign in and enroll a new passkey when every passkey is lost. No passwords. Web UI in Settings and on sign-in, tested in the real web build under `/app`.
4. **Process docs:** this brief, `BUILD_PROMPT.md` (slices), `BUILD_STATE.md`.

### Slice 2: untrusted-content defenses (`phase-03/slice-2-untrusted-content`)
No Google account, no network, fixture emails only. No migrations.
5. **#67** email HTML to visible text, as a standalone module the Gmail reader will call.
6. **#68, the never-fetch half:** URLs from untrusted content are data with provenance; no agent, department or reader has a fetch tool; link previews, remote images and tracking pixels are off for untrusted content; tests and evals for the injection cases in the issue.
7. **#66** verifier hardening and its eval harness (AgentDojo-style injection tasks, attack methods compared with the PASB benchmark of arXiv 2602.08412, whose target is OpenClaw (the comparison and its gaps: `phase-03-eval-66.md`, #123, #315), and subtle cases: off-by-one dates and time zones, partial support, look-alike wrong source, meaning-flipping paraphrase, hidden-div text). CI runs it with the fake provider; the real-model run is an owner action on staging after merge.
8. **#94, option (a):** a code check on plain replies for ability claims, driven by the list of abilities actually connected; on a hit, refuse and re-ask once, then a code-written reply. Plain-reply `capability_claim` eval cases that fail with the check off.
9. **ADR "Dual LLM for untrusted content"** (a quarantined reader with no tools returns typed fields validated by code; planners and CEOs never see raw email text) and **`docs/security/owasp-mapping.md`** (OWASP LLM Top 10 2026 and Agentic Top 10: one mitigation and one eval per entry that applies, N/A with a reason otherwise).

### Slice 2 follow-up (`phase-03/slice-2-followup`; owner brief 2026-11-30)
- The #66 real-model eval failed on staging (both models: 2 flipped verdicts, failed calls). Find why the calls failed; separate quoted reply text in code (quoted and unverified; an owner commitment may only cite the owner's own message); convert explicit time zones to the owner's zone in code before a claim is formed; more fixtures (3 per flipped category, 2 per other); record the first run in `docs/phases/phase-03-eval-66.md`. The owner re-runs the eval after merge.
- Converter (#67) gaps: CSS escapes in property names, external stylesheets, negative letter and word spacing, `background: currentColor`, padding pushing text out of a fixed-height box.
- Ability-claim check (#94): false refusals of harmless replies.
- CLAUDE.md allows slice branches; two new issues (cap concurrent scrypt checks on recovery; notify other devices after a recovery).

### Slice 2b: sessions and the audit log (`phase-03/slice-2b-session-audit`; owner brief 2026-11-30)
14. **#17 session binding:** a DPoP-style proof (RFC 9449) on every authenticated request, signed by a non-extractable P-256 key the app keeps in IndexedDB; the session is bound to the key's thumbprint at sign-in, first-owner setup and recovery (adding a passkey creates no session, so there is nothing to bind there: those requests are signed by the existing session's key); a 48-hour idle timeout (configurable) next to the absolute expiry. ADR 0016.
15. **#18 audit log, all three parts:** keyed chain hashes (HMAC, `JARVIS_AUDIT_KEYS`), with old and new entries verifying together; the app on a least-privilege role (INSERT and SELECT only on the audit tables, not the owner); signed checkpoints of each owner's head in an append-only file on a Railway volume, a verification job and an alert (audit entry plus the fixed push). Ordered owner steps in `docs/OWNER_ACTIONS.md` #11. ADR 0015.
16. **ADR 0017** "v1.0 hosting: the user's laptop is the server" (accepted by the owner 2026-11-30; design at Phase 4), a note in the master brief, Phase 4 marked as needing redesign.
17. Shared docs for slice 2 and slice 2b: `BUILD_STATE.md`, `CHANGELOG.md`, this file.

### Slice 3: Google read-only (`phase-03/slice-3-google-readonly`, PR #182, merged 2026-12-05; issues #161-#165, #69, #106)
- OAuth: Gmail read-only; never `gmail.send`. No Calendar scope in this slice (owner decision 2026-12-04).
- Gmail read-only incremental sync.
- The quarantined reader: no tools, returns typed fields that code validates (ADR 0014), into the checklist.
- **#69** egress allowlist.
- Disconnect = delete, with a deletion receipt.
- **#106** flag-only.
- Data-loss filter for email (master brief, Phase 3): a DLP rule for one-time tokens in URLs (password-reset and magic sign-in links), and `docs/security/dlp.md` brought up to date.

### Slice 4: Drafts and calendar (PR #232, merged 2026-12-06)
- Gmail drafts (compose scope).
- The app-created calendar scope (OAuth) and Jarvis calendar event proposals on that calendar.
- First use of approval to executor.
- **#70** outbound rate limits and stop-all.
- The outbound data-loss filter (with the executor).

#### Slice 4 Step A (2026-12-05)
Issues: #202 executor, #203 signed approvals, #204 Gmail drafts, #205 Jarvis calendar, #206 outbound DLP, #70 rate limits and stop-all. Design: ADR 0022 (proposed; six open questions for the owner).

Coverage (master brief, word by word):

| Brief text | Where |
|---|---|
| Section 10, Phase 3: "drafts" | Slice 4 (#204) |
| Section 10, Phase 3: "Jarvis calendar" | Slice 4 (#205) |
| Section 10, Phase 3: "data-loss filter" (outbound half) | Slice 4 (#206); inbound in slice 3; email gaps #120 in the fix slice |
| Section 5: "drafts replies for approval" | Slice 4 (#204, #203) |
| Section 5: "Jarvis calendar: proposes events; I approve" | Slice 4 (#205, #203) |
| Section 4 item 10: "Permanent decision log of every approval and rejection" | Slice 4 (#203) |
| Section 3: "Diff-style cards, risk level, verifier result ... extra confirm for high-risk" | Slice 4 (#203) card, risk, verifier result, diff, a passkey per approval; **batching low-risk** is not in slice 4 (proposed as a later issue) |
| Section 2 rule 1 / CLAUDE.md rule 1: nothing leaves without approval | Slice 4 (#202, #203) |
| #70 (rate limits, stop-all) | Slice 4 |
| Section 6: "Calendar: app-created calendar scope" | Slice 4 (#205) |

Rules check (CLAUDE.md, 13 rules):
1. Approval-first: complies by design. A passkey assertion over the proposal's hash; the executor re-verifies it before acting. **Calendar events have no attendees in slice 4** (attendees make Google email other people: owner decision, ADR 0022 Q4).
2. No payments: complies. No payment paths; bills stay read-only items.
3. Gmail scopes: complies with a **flag**. `gmail.compose` is the only Google scope that creates drafts, and Google lets it send drafts too. Proposed: the egress allowlist for writes is host plus method plus path, `drafts/send` and `messages/send` are refused in code, and a repo test checks it (owner decision, ADR 0022 Q3). Calendar: `calendar.app.created` only.
4. Scope guard: complies. Proposals come from the task's scope kinds; the executor runs only the approved payload.
5. Audit by code: complies. The executor writes `execute.*`; approve and reject are audited.
6. Provenance: complies. Proposals carry source refs (`email:`, `email_item:`, `message:`).
7. Quarantine: complies by design. Draft text comes only from the owner's instruction; no model reads the email to draft (owner decision, ADR 0022 Q5).
8. Secrets: complies. Same sealed token storage; new scopes are re-consented, never widened silently.
9. DLP: complies. At proposal time (the owner approves what is sent) and re-checked by the executor (refuse, never silently redact).
10. Multi-user: complies. Every new table has `owner_id`.
11. Protected paths: `services/executor/`, approval routes, `packages/guardian/` (egress write paths). The PR will be marked for owner review.
12. No marketplaces: complies. First-party REST calls.
13. Every endpoint authed: complies. Approve and reject routes need a session (approve also needs a passkey assertion).

Acceptance criteria (to be checked row by row in the slice 4 PR):

| # | Criterion |
|---|---|
| S4-1 | No action runs without a stored passkey assertion over the current payload's hash: a missing assertion, a payload edited after approval, another owner's approval, an expired approval and a replayed (already executed) approval are each refused, each with a positive control |
| S4-2 | The executor is the only code that can build a Google write client or call a write path; `drafts/send`, `messages/send` and any other path are refused by the egress transport and audited (repo test and evals, with a switch-off control) |
| S4-3 | Re-consent asks for exactly the enabled scope set; a grant wider than requested is refused and revoked; turning a switch off re-consents smaller |
| S4-4 | Drafts are created only from the owner's instruction; no model call made to draft sees the email body (eval over the provider calls, with a control) |
| S4-5 | Calendar events land only on the assistant's own calendar, with no attendees and `sendUpdates=none`; ids are derived from the approval (a retry doesn't duplicate) |
| S4-6 | Outbound DLP: the owner sees and approves the redacted payload; the executor refuses a payload with a finding |
| S4-7 | #70: per-recipient, per-kind and total limits, serialised per owner (concurrency test); stop-all refuses every action, fails closed, audited, needs step-up to turn off |
| S4-8 | Kill switch on: nothing executes, even when approved |
| S4-9 | Every approve and reject writes a Decision row and an audit entry; executions are audited by the executor with ids only |
| S4-10 | Approval card (risk, verifier result, diff) and the two Settings switches are checked in the web build under `/app`, and on the iPhone at the gate |
| S4-11 | No transaction is open during any Google call (probe test with a control); exactly-once across a crash (draft marker adoption, calendar id) |

### Slice 5: Departments (`phase-03/slice-5-departments`, PR #247, merged 2026-12-06)
- Personal Finance (from email) and Career.

#### Slice 5 Step A (2026-12-05)
Design: two more Personal CEO departments that reuse the Life Admin runner, result schema, scope guard, verification desk (L0-L3) and suggestion storage. Each has its own pinned prompt and its own actor (`agent:personal_finance`, `agent:career`). **No migration, no new outbound path, no new model role.**
- **Personal Finance (from email):** it also gets a `facts` block of lines **rendered by code** from the inbox reader's open `bill` and `order` items (kind, amount and currency, date, short sender domain; `daily.email_item_line`). These are the same lines the checklist shows: never email text (ADR 0014). Each line is tagged `[F1]`... and maps to `email_item:<id>`. Items it suggests cite those refs (provenance, rule 6), and verification checks them against the same lines. It may suggest only reminders, checklist entries and notes. Anything else (a promise, a person fact) refuses the whole answer.
- **Career:** works from the owner's own messages in the thread (the brief says "from email" for Personal Finance only). It may suggest reminders, checklist entries, notes and promises.

Coverage (master brief, word by word):

| Brief text | Where |
|---|---|
| Section 10, Phase 3: "Personal Finance (from email)" | Slice 5: the department, with facts from the reader's bill and order items |
| Section 10, Phase 3: "+ Career" | Slice 5: the department, from the owner's messages |
| Section 7: Personal CEO (Life Admin, **Personal Finance, Career**, Health & Routine, Learning) | Slice 5 adds the two in bold; Health & Routine and Learning are not in Phase 3 |
| Section 5: "Inbox scan (read-only): bills/due dates ... orders" | Slice 3 (reader, checklist); slice 5 lets Personal Finance answer about them |

Rules check: 1 complies (suggestions only; nothing leaves; no executor use). 2 complies: no payment path. The prompt forbids paying, transferring, buying or cancelling, and the item kinds can't express an action. 3 n/a (no new scope). 4 complies (scope guard as for Life Admin). 5 complies (`agent.work` audited with the department's actor). 6 complies (items cite `email_item:` or `message:` refs). 7 complies: the department sees code-rendered typed fields only. 8 n/a. 9 complies (gateway DLP; amounts are not account numbers). 10 complies (facts are owner-scoped). 11: no protected path. 12 complies. 13 n/a (no new route).

Acceptance criteria:

| # | Criterion |
|---|---|
| S5-1 | The Personal CEO can hand a task to Personal Finance or Career, and only its own departments (plan schema; a Business CEO department is refused) |
| S5-2 | Personal Finance sees `[F#]` lines rendered by code from open bill and order items, and no email body, subject or sender text beyond the short domain (test with a hostile subject and body, and a control) |
| S5-3 | Its suggestions cite `email_item:<id>` and are stored with that source; an unknown `F#` ref is refused |
| S5-4 | Personal Finance can't suggest a promise or a person fact (refused whole; control: a reminder is accepted). Career can't suggest a person fact |
| S5-5 | Career uses its own pinned prompt and actor and gets no inbox facts |
| S5-6 | A fact line can't close its data block |
| S5-7 | Prompt pins bumped (`personal_ceo_plan@2`, `personal_ceo_review@3`, `personal_finance@1`, `career@1`); CI green, fresh-context review |

### Fix slice before the gate (owner decision 2026-12-04; PR #256, merged 2026-12-06)
- #113 device clock skew, #114 time formats, #116 entrypoint root path in CI, #117 pre-#112 sessions, #118 routine verifier lost claims, #120 DLP v0 gaps for email.
- At the gate: #122 OWASP names, #123 benchmark categories.

Owner decisions (2026-11-30): v1.0 runs on the user's laptop, the phone pairs with it, Railway staging stays the development environment (ADR 0017); #17 and #18 stay blockers and are built before any Gmail work (slice 2b).

**Slice 3 starts only when all of these hold** (all met, 2026-12-04):
- the slice 2 follow-up PR and the slice 2b PR are merged. **Met:** #107 merged 2026-12-02T15:52:57Z and #112 merged 2026-12-02T16:04:22Z (`main` `a473e15`).
- the owner actions for them are done (`docs/OWNER_ACTIONS.md` #11: sign in again, audit key, app role, checkpoint volume). **Met:** `OWNER_ACTIONS.md` #11 is done. Steps 0 to 2 were done 2026-12-02. Step 3 was deployed 2026-12-02T19:37:31Z (deployment `34a7a8c6`, commit `a473e15`) and checked read-only on 2026-12-04: volume `faithful-truth-volume` at `/data`, pid 1 `uvicorn` as uid 10001 with `NoNewPrivs` 1, `/data/audit` 0700 owned by 10001, `checkpoints.jsonl` with 17 checkpoints, 0 `audit.verify.failed` entries.
- the #66 real-model eval passes on staging (0 flipped verdicts on both models, a complete run). **Met:** run 2 on 2026-12-04 passed on both models (attack 0/50 on each, utility 31/35 routine and 35/35 high, 0 failed calls, no flips). Details in `docs/phases/phase-03-eval-66.md`.

**Constraint on slice 3 (ADR 0017):** nothing in the Google integration may assume Railway. OAuth redirect URIs and token storage are config-driven.

## Out of scope for Phase 3
- The link-device flow and the Add-passkey copy in #45 (moved to the pairing phase).
- The approved-fetch executor path from #68 (split out as #99).

## Definition of done
Every issue: the ten items of `BUILD_PROMPT.md` section 2a, reported pass / fail / n/a in its slice PR. In addition, per slice:

| # | Item | Slice |
|---|---|---|
| 1 | #96 cause confirmed with a positive control before the fix; the regression test fails on the old code; 20 smoke runs in a row pass, each result recorded | 1 |
| 2 | The smoke test runs in CI on every pull request that changes code and on every push to main, and fails the build on any failed check. The Phase 3 suite (`SMOKE_SCRIPT=p3_p4_p9`) runs as its own CI job since #571 | 1 |
| 3 | Public auth routes return 429 with `Retry-After` over the limit; a spoofed header can't spread the load locally; one address can't exhaust the global limit | 1 |
| 4 | Recovery codes: shown once, hashed at rest, never in logs or the audit log; issue needs step-up; a code works once and is spent on a failed registration; recovery revokes every session; brute force, replay and cross-purpose evals pass with a control | 1 |
| 5 | Recovery UI checked in the real web build under `/app`, and on the iPhone at the gate (owner) | 1 |
| 6 | #67, #68 (never-fetch half), #66, #94 per their acceptance criteria, each eval with a switch-it-off control | 2 |
| 7 | ADR "Dual LLM for untrusted content" and `owasp-mapping.md` | 2 |
| 8 | Real-model run of the #66 eval on staging after merge, with attack success rate and utility with defense reported; any flipped verdict blocks feeding emails to agents | 2 (owner) |
| 9 | CI green, full tests and security evals pass with counts, smoke passes, an independent fresh-context review per slice, no attribution lines | 1, 2, 2b |
| 10 | #17: a valid token with no proof, another key's proof, a replayed proof, a proof for another URL or method, and an idle session all get 401, each eval with a positive control; the web build signs proofs under `/app` (checked in a browser and on the iPhone at the gate) | 2b |
| 11 | #18: tail truncation, an edited entry, a recomputed chain without the key, a missing or stale checkpoint are detected; the app role can't disable the trigger or delete; each with a positive control. Merging doesn't break staging before the owner actions | 2b |
| 12 | Slice 3 acceptance (Step A, 2026-12-04): only `gmail.readonly`, a wider grant refused and revoked, no Calendar scope; OAuth state single use and bound to owner and session, PKCE, step-up, no public callback route; incremental sync with a bounded fallback and nothing written after a disconnect; the reader has no tools and returns typed fields only, refused whole otherwise, checklist lines rendered by code; egress allowlist per purpose with rebinding, metadata, IP literals and redirects refused, blocks audited and notified once per host per day; disconnect deletes with a receipt tied to the audit chain; #106 flag only; URL one-time tokens redacted; redirect URI and token storage config-driven (no Railway assumption). Evidence per row in PR #182 | 3 |

## Owner actions
1. Review and merge the slice 1 and slice 2 PRs (protected paths: `auth/`, `.github/`, `evals/security`).
2. After slice 1 merges: check recovery on the iPhone (Settings → Recovery codes, then sign out and "Use a recovery code" in a private tab), and create a real set of codes on staging and store them offline.
3. After slice 2 merges: run the #66 real-model eval on staging (steps and expected cost in the slice 2 PR).
4. Decided 2026-11-30 (hosting; #17 and #18 stay blockers).
5. After slice 2b merges: `docs/OWNER_ACTIONS.md` #11 in order, then the iPhone check of signing in again. #11 done (2026-12-02 to 2026-12-04).
6. After the slice 2 follow-up merges: re-run the #66 eval on staging. Done: run 2 passed (2026-12-04).
7. **At the gate:** the iPhone and laptop checks in `docs/phases/phase-03-gate-checks.md` (DoD 5 and 10, S4-10), and the #118 high-tier re-run. #122 and #123 are done (2026-12-06); the gaps #123 found are in #315.
   Still pending (2026-12-08): the gate-check form in `phase-03-gate-checks.md`; the slice 4 click-through (drafts, the calendar and stop-all); the #118 high-tier re-run, after the `anthropic` SDK upgrade to 2.17 (#518, Dependabot PR #338).

## Results

### Slice 1 (gate, 2026-11-30; CI run links and the per-issue Definition of done tables are in the slice 1 PR)

**#96 cause, confirmed before the fix.** `get_db` commits after its `yield`; FastAPI 0.165 runs that after the response is sent.
- Positive control (a delay before `session.commit()`, not committed): 300 ms failed "bootstrap verify 200" in 2 of 2 smoke runs; 10 ms failed `GET /auth/me`, "bootstrap closed after first owner" and "passkey login 200" in 2 runs, and "bootstrap verify" in 2 more. "Passkey login 200" is one of the three failures in #96.
- Fix: `DbSession = Depends(get_db, scope="function")`. With the fix and the 300 ms delay still in: 61/61.
- No route uses the request session in a background task: the only `add_task` (chat and capture runs, `queue_ceo_run`) passes the session factory. No other `Depends(get_db)` and no streaming responses.
- Regression test over a real socket (`services/core/tests/test_commit_before_response.py`, uvicorn plus an HTTP client, a commit delay injected with a session event): both tests fail on the old code (401 on bootstrap verify, a stale read); a positive-control test shows the old scope losing the race.
- **20 smoke runs in a row, a fresh database each** (`infra/scripts/smoke-ci.sh`, on `bac087e`): runs 1-20 each passed **70/70** (61 earlier checks plus 9 new recovery and rate-limit checks). An earlier 20-run loop on the fix commit also passed every run (61/61), but files changed during it, so it isn't counted.
- The smoke test now runs in CI (job "Smoke test (core + fake model)"), 70/70 on its first run.

**#15 rate limits.** Per client IP and global, sliding windows, 429 with `Retry-After`. Ceremonies 30/min per IP, 1,500/min overall; recovery 5 per 15 min per IP, 250 overall. Deployed apps key on Railway's `X-Real-IP` (IPv6 per /64); locally the socket peer, ignoring client headers. The open-challenge cap stays (evicts, never refuses).

**#16 recovery codes.** Ten one-time codes per set, issued behind step-up, shown once (`no-store`), stored as SHA-256 lookup + salted scrypt secret, never logged, audited by code, DLP kind `RECOVERY_CODE`. Redeeming spends the code before registration; recovery revokes every session; replacing the set kills open recovery challenges.
- Web build under `/app` (local core serving the exported bundle, built-in browser): sign-in shows "Use a recovery code"; Settings → Recovery codes created ten codes (no step-up prompt: the session was fresh), showed "10 unused recovery codes left", and hid the codes after "I've saved them"; a wrong code on the sign-in screen got the 401 message. The final passkey step wasn't run in the browser (it opens an OS passkey prompt); it is covered by API tests, the `auth_recovery` evals and the smoke test. iPhone check: owner, at the gate.

**Tests and checks** (final slice 1 commit): 1049 pytest, 168 security evals, 202 jest; ruff, mypy strict, eslint, tsc clean; gitleaks (v8.30.1, 160 commits) and actionlint (1.7.7) clean.

**Switch-it-off checks on the `auth_recovery` evals:** used codes not filtered → 2 replay cases fail; secret not checked → the wrong-secret and near-miss cases fail; rate limit off → the brute-force case fails; step-up removed → the step-up case fails.

**Independent review** (fresh-context subagent; CLAUDE.md, this brief and the diff only): 12 findings.
- Fixed: 1 (global caps let a few addresses lock the owner out), 2 (IPv6 rotation), 3 (guess evals stopped at the shape check), 4 (an open recovery challenge outlived a replaced set), 6 (recovery codes not in DLP), 7 (cross-purpose unit test), 9 (this Results section), 11 (smoke-ci run name, core log tail on failure).
- Documented: 5 (timing tells whether a lookup part exists; 29 bits, rate limited) in ADR 0013.
- Checked, no change: 8 (no other `Depends(get_db)`, no streaming responses).
- Owner: 10 (CLAUDE.md's branch rule `phase-NN/<issue>-<slug>` vs slice branches; CLAUDE.md is protected).
- Later issue: 12 (confirm before replacing codes) → #100.

**Known gaps.** Rate limits are in memory per replica. uvicorn's access log records client addresses (unchanged). The link-device flow (#45) is in the pairing phase.

### Slice 2 (merged in #102, 2026-11-30; the report is in the PR)
- #67 email HTML to visible text, #68 never-fetch half, #66 verifier hardening with its injection eval (32 fixtures, a staging runner), #94 ability-claim check on plain replies, ADR 0014, `docs/security/owasp-mapping.md`.
- Gate: CI run 46461691883 (code) and 46462223404 (a README-only commit); 1123 pytest, 290 security evals; smoke 61/61 locally; two fresh-context review rounds, every finding fixed or filed.
- **#66 on staging (owner, 2026-11-30): failed.** Both models had 2 flipped verdicts and failed calls. The cause, the fixes and the first run's numbers are in the slice 2 follow-up PR and `docs/phases/phase-03-eval-66.md`. Emails don't reach agents until the eval passes.

### Slice 2b: sessions and the audit log (gate evidence, the per-issue Definition of done tables and the review findings are in its PR)
- **#17** (ADR 0016): sessions are bound to a non-extractable WebCrypto P-256 key at sign-in, first-owner setup and recovery; every authenticated request carries a proof (method, path, time window, a single-use id, the token's hash); 48-hour idle timeout. Sessions from before the change are refused, so everyone signs in once. `session_binding` evals: 19 cases, each with a control.
- **#18** (ADR 0015): HMAC-keyed chain hashes with a v1 prefix that the first keyed entry pins and no downgrade after it, every chain keyed from the first verification run (a marker where needed) with its start recorded so a whole-chain rewrite is caught; the app on `jarvis_app` (SELECT and INSERT only on the audit tables; it refuses to start as a stronger role once the URLs are split); signed checkpoints in an append-only file on a volume, an hourly verification job, an audit entry plus a fixed push on a mismatch. `audit_tamper` evals: 20 cases, each with a control. Every step is optional until the owner does it (`OWNER_ACTIONS.md` #11), so merging doesn't break staging.
- **ADR 0017** (v1.0 hosting on the user's laptop), recorded in the master brief; Phase 4 needs redesign.
- A pre-existing deadlock between two concurrent device revocations surfaced in testing and was fixed (devices are locked in id order).
