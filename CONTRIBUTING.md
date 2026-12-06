# Contributing

Thanks for helping. This project handles people's email and personal notes, so a few rules are stricter than usual. They are in [CLAUDE.md](CLAUDE.md) ("Non-negotiable rules"); the ones that matter most for a change are below.

## The rules a change must keep
1. **Approval-first.** Nothing leaves the system (an email, a post, a booking, a deletion, a message, a call) without the owner's passkey-signed approval. Agents get no tools that act; they create proposals. Only `services/executor` runs approved actions, and it verifies the approval first.
2. **No banks, payments or purchases.** Don't add code paths for them.
3. **Google scopes stay narrow:**
   - Gmail: read and compose (drafts) only, never `gmail.send` or settings;
   - Calendar: only the calendar the app creates.
4. **The activity log is written by code**, never by a model.
5. **Untrusted content** (email, web pages, documents, other assistants' messages) is read by agents with no action tools.
6. **Secrets:**
   - never commit secrets, and never print them in logs or tests;
   - every value in docs is named, never given;
   - fake credential shapes in tests are built at runtime, so the secret scanner stays quiet.
7. **Multi-user ready:** every table has `owner_id`.
8. **No third-party plugin or skill marketplaces.** Integrations are first-party code in this repository.
9. **No public ports:** every endpoint needs auth, even on localhost.

## Protected paths
These change only in PRs the maintainer reviews closely. Say so at the top of your PR if you touch one:
- `packages/guardian/`, `services/executor/`, approval and permission code;
- `.github/`, `.claude/`, `CLAUDE.md`, `docs/BUILD_PROMPT.md`;
- `evals/security/`;
- the laptop backup, restore, install and update scripts, and `infra/release/`;
- the Engineering department's own checks and prompts in `packages/agents`.

## How to send a change
1. Open an issue first, or comment on one, so the change has a home.
2. Branch from `main`; keep commits small. Use conventional messages: `feat:`, `fix:`, `docs:`, `test:`, `chore:`, `sec:`.
3. Write tests with the code. Before pushing, run:
   - Python: `ruff check .`, `ruff format --check .`, `mypy`, `pytest`, and the security evals (`pytest evals`, with `JARVIS_TEST_DATABASE_URL` pointing at a throwaway Postgres with pgvector);
   - App (`apps/mobile`): `npm run lint`, `npm run typecheck`, `npm test`.
4. Open a PR with the template: what changed, why, how you tested it, and its security impact. Link the issue (`Closes #N`).
5. CI must pass: lint, types, tests, secret scan, dependency audit, security evals.

Security problems go through [SECURITY.md](SECURITY.md), never a public issue.
