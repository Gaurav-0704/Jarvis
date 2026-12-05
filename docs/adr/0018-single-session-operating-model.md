# ADR 0018: one build session plans, builds, reviews and records

Status: **accepted by the owner, 2026-12-04.** Process only; no code.

## Context
Until Phase 3 slice 2b, work was split between a review chat (planning and reviewing) and a local Claude Code session (building). The split caused most of the mistakes in `docs/LESSONS.md`: the review chat worked from stale copies of the plan, could not reach GitHub, CI or Railway, and handed prompts across by copy-paste. Scope items were dropped twice, and status docs went stale after merges.

## Decision
1. One local build session is the builder, planner, reviewer and record-keeper. The owner talks only to it.
2. Its rules are in `docs/OPERATING_MODEL.md`, linked from `CLAUDE.md` and `docs/BUILD_PROMPT.md`.
3. Independent review moves to a fresh-context reviewer subagent at the end of every slice, given only `CLAUDE.md`, the phase doc and the diff.
4. The review chat's records were merged into the repo (`docs/LESSONS.md`, `docs/security/comparison-log.md`, `docs/BUILD_PROMPT.md`). The owner's local copies (`_import/`) are git-ignored and deleted after merge.

## Consequences
- The independent check is weaker in one way: the reviewer subagent comes from the same model as the builder. Mitigations: it sees no build reasoning; it must state what it did not read; owner decisions and protected-path reviews stay with the owner; CI and the security evals do not depend on the session.
- The next slice in a phase starts once the previous slice PR is merged and the owner's checks are in. A new phase still starts only on the owner's word.
