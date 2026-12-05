# Phase 3 owner decisions

Every decision Gaurav made in Phase 3, with the date. Read with claude/REVIEW-HANDOFF.md.

## 2026-11-30
1. **Process:** a phase is built in slices, one PR per slice; Claude Code works through a slice on its own and reports in the PR; this chat reviews from GitHub. Block only on real bugs or security holes. Scope frozen at Step A.
2. **Hosting for v1.0: the user's laptop is the server.** The phone pairs with it and data stays on the user's machine. Consequences: Phase 4 is redesigned at its Step A; rule 13 means an outbound relay; Railway staging stays the development environment; nothing in the Google integration may assume Railway. Recorded in the repo as ADR 0017.
3. **#17 and #18 stay blockers** before any Gmail work (the review recommended moving them later; Gaurav kept the 2026-11-22 decision). Built in PR #112.
4. **#94:** option (a), a code check on plain replies for ability claims.
5. **#45:** only recovery codes (#16) now; the link-device flow moves to the pairing phase.
6. **#68:** only the never-fetch half now; the approved-fetch executor path is issue #99.

## 2026-12-02
7. **#106:** an email that links an external stylesheet is flagged only; its text is kept. To be implemented in the slice 3 run.
8. **PR #112 entrypoint:** confirmed. The container starts as root only when RAILWAY_RUN_UID=0, then drops to uid 10001. No separate writer service.
9. **Phase 3 follows the master brief.** The review had moved Gmail drafts, calendar event proposals, #70, and the Personal Finance and Career departments out of Phase 3, and had left disconnect = delete out by mistake. Gaurav decided to keep all of it in Phase 3:
   - Slice 3: Google read-only, including disconnect = delete with a deletion receipt.
   - Slice 4: Gmail drafts, calendar event proposals, first use of approval to executor, #70.
   - Slice 5: Personal Finance (from email) and Career.
   - v0.3.0 only after slice 5 and the phase gate.
10. **Phase order after Phase 3:** the master brief's order stands. The review's proposed reorder (laptop, native apps, public release next) was not adopted.
11. **Review chat may read the local folder** `D:\Projects\Jarvis` (read-only git), because attaching the GitHub repo to the chat was denied. Claude Code gathers what the chat cannot reach (CI, issues, Railway).

## 2026-12-04
12. **Data-loss filter goes into slice 3 (option A).** The master brief's Phase 3 line names a "data-loss filter"; the slice table had left it out. Shown side by side with the brief; Gaurav chose A over "issue only".
    - Slice 3 gains: a DLP rule for one-time tokens in URLs (password-reset and magic sign-in links), and an update of `docs/security/dlp.md`.
    - The outbound filter stays with slice 4, where the executor is built.
    - The other v0 DLP gaps for email (codes and account numbers without a nearby keyword, non-English keywords, card numbers split across lines) become one issue; they are not slice 3 scope.
    - Basis: `Gateway.complete` already redacts every prompt part, and `dlp.py` has no URL or token rule (both read on origin/main a473e15).

## Standing rule from 2026-12-02
Follow the original plan. Any scope, order or phase-content change is shown side by side with the master brief first, and nothing changes until Gaurav decides.
