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

### Slice 1 (filled at the slice gate; see the slice 1 PR for the full report)
To be completed before the PR is opened.
