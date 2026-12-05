# Phase 3 plan and process (agreed 2026-11-30)

Read after claude/REVIEW-HANDOFF.md. This replaces the per-issue review loop used in Phase 2.

## Why the process changed
- The project took 9 days to v0.2.0 (first commit 2026-11-21 21:05, tag 2026-11-30 08:00). Phases 0 and 1 took about a day each. Phase 2 took 7 days: 2.5 days build, 1 day of click-through fixes, 3.6 days with PR #82 open and no commits.
- Causes in Phase 2: scope roughly doubled mid-phase through review rounds (14 planned issues, 17 migrations); the UI was checked only after the gate (#74, #76, #78, #81, #92); one 30,000-line PR (#64); the smoke test was not in CI.

## Process from Phase 3
- A phase is built as 2-3 slices. Each slice is one PR to main. Claude Code works through a slice on its own and reports in the PR, not in chat.
- This chat reads PRs from GitHub directly (the repo is attached to the session). Gaurav types "review PR #N". No copy-paste of Claude Code output.
- Scope is frozen at Step A. Later ideas, including reviewer findings that are not a real bug or security hole, become issues for a later phase.
- The smoke test and web UI tests run in CI. Gaurav does a short iPhone click-through per slice on staging after merge.
- Parallel slice PRs: only one of them edits BUILD_STATE.md, CHANGELOG.md, phase-03.md and migrations.

## Phase 3 slices
| Slice | Content | Status |
|---|---|---|
| 1. Auth hardening | #96, #15, recovery codes (#16), smoke test in CI, process docs | PR #101 open, reviewed 2026-11-30: OK to merge |
| 2. Untrusted-content defenses | #67, #68 (never-fetch half), #66 (hardening plus eval harness), #94 option (a), Dual LLM ADR 0014, OWASP mapping | PR #102 open, reviewed 2026-11-30: OK to merge, follow-up PR needed before slice 3 |
| 3. Google read-only | OAuth, Gmail and Calendar incremental sync, quarantined reader returning typed fields, #69 | Not started, waits on decisions below |

Out of Phase 3: Gmail drafts, #70, Personal Finance and Career departments, the link-device flow of #45 (moves to the phone-laptop pairing phase), the approved-fetch executor path of #68 (issue #99).

Run 1 took about 2.5 hours (prompt sent about 09:25, both PRs open by 11:49 local, CI green on both).

## Review of PRs #101 and #102 (2026-11-30)
Method: read the security-critical code of slice 1 (commit fix, rate limiter, recovery codes, DLP rule, CI job); ran about 105 independent hidden-text probes, 9 clean controls and 8 slow-input probes against the slice 2 converter; ran 26 replies through the ability-claim check. Not read line by line: verifier.py changes, links.py, the app UI code, the test files.

Slice 1 (#101): no blocking findings.
- #96 confirmed by Claude Code with a 10 ms injected delay; fix is `Depends(get_db, scope="function")`; 20 smoke runs 70/70.
- Logged, not blocking: recovery redeem runs scrypt (16 MiB each) with no concurrency cap, so a burst across many addresses could spike memory; no push notice to other devices when a recovery completes; `X-Real-IP` trust rests on Railway staff guidance (ADR 0013 records it; the global cap bounds it).

Slice 2 (#102): no blocking findings, because nothing feeds email to the converter yet. Must be fixed before slice 3 passes any email body to an agent:
- Converter misses (text hidden in a browser, returned unflagged): CSS escape in a property name (inline `d\69splay:none` and inside `<style>`); external stylesheets (`<link rel=stylesheet>`, `@import`) not flagged; negative `letter-spacing` and `word-spacing`; `background:currentColor`; fixed height plus `overflow:hidden` with the text pushed out by padding.
- Converter otherwise held: about 100 of 105 probes dropped and flagged, no false flags on 8 of 9 clean controls (a `display:none` preheader is flagged, which is correct by design), all slow-input probes under 1.2 s.
- Ability-claim check (#94): caught 8 of 8 false claims, but flagged 4 of 18 harmless replies, including "I've set up a reminder for your appointment tomorrow" and "You've got a good point there". Needs harmless controls that mention meetings and appointments.

Entry names: ASI01 to ASI04 of the Agentic Top 10 confirmed against OWASP and press coverage; ASI05 to ASI10 match the reviewer's knowledge of the list. The LLM Top 10 2026 names in owasp-mapping.md are not verified. The OpenClaw benchmark paper (arXiv 2602.08412) could not be opened during the review, so its categories are not yet compared with the #66 attack families.

## Open decisions (needed before slice 3)
1. Hosting model for v1.0: Gaurav hosts it, the laptop is the server with phone pairing, or self-host only. It decides the Google OAuth client setup.
2. #17 (DPoP) and #18 (audit anchor): blockers since 2026-11-22. Review recommendation: move to before any second user connects. They stay blockers until Gaurav decides.
3. After slice 2 merges: the #66 eval run on staging with real models (`railway ssh`, then `python -m jarvis_core.injection_eval`, about $0.40). Any flipped verdict blocks feeding email to agents.

## Proposed phase order after Phase 3 (not yet confirmed)
4 laptop worker and pairing; 5 native apps; 6 public release (one-click setup, bring-your-own key, v1.0). Later: Guardian monitor, Business CEO, extra departments, self-upgrade, emergency calls, federation.
