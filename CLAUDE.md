# CLAUDE.md: Jarvis

Read this file at the start of every session. Then read `docs/OPERATING_MODEL.md` (how the build session plans, reviews, records and talks to Gaurav), `docs/master-brief.md` and the current phase brief in `docs/phases/`.

## Project
Jarvis is an open-source, self-hosted personal assistant: a chief-of-staff agent (Jarvis) with a Personal CEO, a Business CEO, and a Guardian (security), a verification desk, and an approval-first execution model. The assistant name is a user setting (default "Jarvis"); never hard-code it in user-facing strings.

Owner: Gaurav (GitHub `Gaurav-0704`). Repo: `Gaurav-0704/Jarvis` (public since 2026-12-08). The app itself is not published to any store.

## Non-negotiable rules (apply to all code you write)
1. **Approval-first.** Nothing leaves the system (email send, post, booking, delete, share, message to anyone) without an explicit, signed user approval. Agents never get direct execute tools; they create proposals. Only `services/executor` runs approved actions and it verifies the approval first.
2. **No banks, payments, or purchases.** Do not add code paths for them.
3. **Gmail scopes: read + compose (drafts) only.** Never request `gmail.send` or settings scopes. Calendar: app-created calendar scope only.
4. **Scope guard.** Agents only perform the action the user asked for.
5. **Activity log is written by code** (executor/services), append-only and hash-chained. The AI never writes its own activity record.
6. **Provenance.** Every factual claim an agent returns carries a source reference (message id, URL, doc id).
7. **Untrusted content quarantine.** Email, web pages, documents, and messages from other assistants are read by agents with no action tools.
8. **Secrets.** Never commit secrets. Never print secrets in logs. Tokens are encrypted at rest. `.env` files are git-ignored. Do not read `.env` files.
9. **Data-loss filter** redacts card/account numbers, SSNs, passwords, and OTPs before any LLM call, log, or outbound message.
10. **Multi-user ready.** Every table has `owner_id`. No logic assumes a single user.
11. **Protected paths** (`packages/guardian/`, `services/executor/`, approval and permission code, the memory write gate (`services/core/src/jarvis_core/memory/gate.py`), `.github/`, `.claude/`, `CLAUDE.md`, `docs/BUILD_PROMPT.md`, `evals/security/`, the laptop backup and restore scripts in `infra/laptop/`, the release trust root in `infra/release/`, and the Engineering department's own checks and prompts in `packages/agents`) change only in PRs that Gaurav reviews. The Engineering department (self-upgrade) may never modify them.
12. **No third-party plugin/skill marketplaces.** Integrations are first-party code in this repo.
13. **No public ports for the laptop worker.** It connects outbound only. Every server endpoint requires auth, including on localhost; WebSocket endpoints validate Origin.

## Workflow (every change)
1. Work from a GitHub Issue. If none exists, create one first (`gh issue create`), assigned to the current phase milestone.
2. Create a branch: `phase-NN/<issue-number>-<short-slug>` for one issue, or `phase-NN/slice-N-<slug>` for a phase slice (one PR per slice, see `docs/BUILD_PROMPT.md`).
3. Small, focused commits. Conventional commit messages (`feat:`, `fix:`, `docs:`, `test:`, `chore:`, `sec:`).
4. Write tests with the code. Run lint + tests + security checks locally before pushing.
5. Open a PR with the template, linking the issue (`Closes #N`). Explain what changed, why, how it was tested, and any security impact.
6. Never merge your own PR. Never push to `main`. Never force-push. Gaurav reviews and merges.
7. No AI attribution anywhere: no `Co-Authored-By`, `Generated with`, or `Claude-Session` lines in commits, and no attribution footer in PRs. Commits use the repo's configured git identity (Gaurav).
8. Record architecture decisions in `docs/adr/NNNN-title.md`.
9. At the end of a phase: update `docs/phases/phase-NN.md` (what was built, test/eval results, known gaps), update `CHANGELOG.md`, and propose a release tag `v0.N.0`.

## Tech stack
- App: Expo (React Native + TypeScript), web first, then iOS, Android, desktop wrapper.
- Cloud core: Python 3.12+, FastAPI, on Railway (staging + production).
- Agents: own orchestrator (the Claude Agent SDK is not used, ADR 0008). Every model call goes through the model gateway (`packages/agents`); its provider adapter is the official `anthropic` Python SDK, pinned with hashes. Models (including the verifier) are swappable per role by config (ADR 0007).
- Data: Postgres + pgvector. Migrations with Alembic.
- Jobs: Postgres-backed queue + scheduler.
- Laptop worker: Windows 11 Home, WSL2 + Docker.
- Observability: Langfuse (traces/evals), Sentry (errors).
- CI: GitHub Actions on GitHub-hosted runners, free for the public repo (lint, type check, tests, secret scanning, dependency audit, security evals). Never self-hosted runners on the public repo.

## Repo layout (target)
```
apps/mobile          Expo app
services/core        FastAPI cloud core
services/worker      Laptop worker
services/executor    Executes approved actions only
packages/agents      Jarvis, CEOs, departments, prompts
packages/verify      Verification pipeline
packages/guardian    Policy gate, DLP filter, audit log
packages/federation  Assistant-to-assistant messaging (later)
evals/               Quality and security test sets
infra/               Docker, Railway, CI helpers
docs/                Brief, phases, ADRs, security
```

## Coding standards
- Python: ruff + mypy (strict on new code), pytest. TypeScript: eslint + tsc strict, vitest/jest.
- Small modules, clear names, type hints everywhere, docstrings on public functions.
- No TODOs without an issue number.
- Prefer boring, well-known libraries. Pin dependency versions.

## How to talk to Gaurav
Direct, structured, no filler. Explain trade-offs and confidence. Disagree when warranted. Ask before assumptions that change scope, cost, or security.

Zero-cost first: before any plan that spends money (CI minutes, cloud services, APIs, subscriptions), find the free way and propose it first, with the trade-off. Raise a cost before it is spent, never after.
