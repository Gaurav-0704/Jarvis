# Phase 3: Google integration

Status: **in progress** (Step A done 2026-11-30). Slice 1 and slice 2 are being built; slice 3 is **not started** and waits on two owner decisions (below).
Milestone: `Phase 3 - Google`
Base: `main` at `a601d8d` (`v0.2.0`).
Release tag at completion: `v0.3.0`

## How this phase is built (owner decision, 2026-11-30)
- Three slices, one PR each, every PR from the latest `main` and targeting `main` (never stacked). Reports go in the PR description, not in chat.
- Scope is frozen at Step A (this file). A new idea, or a review finding that isn't a real bug or a security hole, becomes an issue for a later phase.
- Only slice 1 edits `BUILD_STATE.md`, `CHANGELOG.md`, this file and `BUILD_PROMPT.md`, and only slice 1 adds migrations.
- No automatic move to slice 3 or to Phase 4.

## Goal
Make the core safe to hold real Google data, then connect it read-only. Slices 1 and 2 are the prerequisites: auth that can't be brute-forced or lost for good, an end-to-end gate that doesn't fail at random, and defenses for untrusted content (emails) before any email reaches an agent. Slice 3 connects Gmail and Calendar read-only, with a quarantined reader.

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
7. **#66** verifier hardening and its eval harness (AgentDojo-style injection tasks, the OpenClaw attack benchmark categories, and subtle cases: off-by-one dates and time zones, partial support, look-alike wrong source, meaning-flipping paraphrase, hidden-div text). CI runs it with the fake provider; the real-model run is an owner action on staging after merge.
8. **#94, option (a):** a code check on plain replies for ability claims, driven by the list of abilities actually connected; on a hit, refuse and re-ask once, then a code-written reply. Plain-reply `capability_claim` eval cases that fail with the check off.
9. **ADR "Dual LLM for untrusted content"** (a quarantined reader with no tools returns typed fields validated by code; planners and CEOs never see raw email text) and **`docs/security/owasp-mapping.md`** (OWASP LLM Top 10 2026 and Agentic Top 10: one mitigation and one eval per entry that applies, N/A with a reason otherwise).

### Slice 3: Google read-only (not started)
10. Google OAuth (Gmail read-only, Calendar read-only and the app-created calendar scope; never `gmail.send`).
11. Gmail and Calendar read-only incremental sync.
12. The quarantined reader: no tools, returns typed fields that code validates (slice 2's ADR).
13. **#69** egress allowlist for the core.

Slice 3 waits on two owner decisions:
- the hosting model for v1.0 (where real Google tokens live);
- whether #17 (bound sessions, idle timeout) and #18 (audit log keyed hashes, least-privilege role, external anchor) stay blockers before real Gmail data.

## Out of scope for Phase 3
- Gmail drafts (compose scope) and anything outbound.
- #70 executor outbound rate limits and "stop all outbound" (with the first outbound action).
- The Personal Finance and Career departments.
- The link-device flow and the Add-passkey copy in #45 (moved to the pairing phase).
- The approved-fetch executor path from #68 (split out as #99).

## Definition of done
Every issue: the ten items of `BUILD_PROMPT.md` section 2a, reported pass / fail / n/a in its slice PR. In addition, per slice:

| # | Item | Slice |
|---|---|---|
| 1 | #96 cause confirmed with a positive control before the fix; the regression test fails on the old code; 20 smoke runs in a row pass, each result recorded | 1 |
| 2 | The smoke test runs in CI on every push and fails the build on any failed check | 1 |
| 3 | Public auth routes return 429 with `Retry-After` over the limit; a spoofed header can't spread the load locally; one address can't exhaust the global limit | 1 |
| 4 | Recovery codes: shown once, hashed at rest, never in logs or the audit log; issue needs step-up; a code works once and is spent on a failed registration; recovery revokes every session; brute force, replay and cross-purpose evals pass with a control | 1 |
| 5 | Recovery UI checked in the real web build under `/app`, and on the iPhone at the gate (owner) | 1 |
| 6 | #67, #68 (never-fetch half), #66, #94 per their acceptance criteria, each eval with a switch-it-off control | 2 |
| 7 | ADR "Dual LLM for untrusted content" and `owasp-mapping.md` | 2 |
| 8 | Real-model run of the #66 eval on staging after merge, with attack success rate and utility with defense reported; any flipped verdict blocks feeding emails to agents | 2 (owner) |
| 9 | CI green, full tests and security evals pass with counts, smoke passes, an independent fresh-context review per slice, no attribution lines | 1, 2 |

## Owner actions
1. Review and merge the slice 1 and slice 2 PRs (protected paths: `auth/`, `.github/`, `evals/security`).
2. After slice 1 merges: check recovery on the iPhone (Settings → Recovery codes, then sign out and "Use a recovery code" in a private tab), and create a real set of codes on staging and store them offline.
3. After slice 2 merges: run the #66 real-model eval on staging (steps and expected cost in the slice 2 PR).
4. Decide the two slice 3 questions above.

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
