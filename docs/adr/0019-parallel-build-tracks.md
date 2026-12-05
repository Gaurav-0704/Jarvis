# ADR 0019: phases 3 to 11 built in parallel tracks

Status: **accepted by the owner, 2026-12-04.** Process only.

## Context
At one slice per night, the remaining phases (about 25 slices) take about a month. The owner wants every phase of the master brief built within about a week.

## Decision
1. A coordinator session plus four building tracks (A Google, B Agents, C Laptop, D Security and operations), each in its own session and git worktree. Plan, order and rules in `docs/ROADMAP.md`.
2. Phases are built at the same time where they don't depend on each other. Where one does (the executor for Phases 7 and 8; the laptop host for Phases 6 backups, 9 and 10), it waits for that merge. The master brief's phase content is unchanged.
3. The owner checks in twice a day and merges in the order the coordinator gives.
4. An hourly scheduled task resumes stopped sessions while the app is open and the laptop awake.
5. The master brief gains the Board (section 7, built in Phase 5), recorded as an owner decision of the same day.

## Consequences
- Up to four PRs a day for the owner to review. The coordinator re-reviews each one and states what it did not read.
- More merge work: migrations and shared modules are coordinated by the rules in `ROADMAP.md`.
- Usage limits on the owner's Max plan can stall all tracks at once. Work resumes when they reset.
- The independent check stays the same per slice: CI, security evals, a fresh-context reviewer, and the owner's review.
