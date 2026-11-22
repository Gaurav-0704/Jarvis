# Phase 0: Foundation

Status: in progress (issues #2-#14)
Milestone: `Phase 0 - Foundation`
Release tag at completion: `v0.0.1` (pre-release)

## Goal
A secure, empty system that builds, tests, and deploys. No agents and no integrations yet. Every later phase builds on these guardrails.

## Scope (create one GitHub issue per item)
1. **Repo setup**: monorepo layout from CLAUDE.md, `.gitignore`, `.editorconfig`, README, LICENSE placeholder (license decided before going public), CODEOWNERS, PR and issue templates, branch protection on `main` (PR required, checks required, no force push).
2. **CI pipeline** (GitHub Actions): Python lint (ruff), type check (mypy), tests (pytest); TypeScript lint/type check (placeholder until the app exists); secret scanning (gitleaks); dependency audit (pip-audit, npm audit); Dependabot config.
3. **Cloud core skeleton** (`services/core`): FastAPI app, `/health` endpoint, settings via environment variables (pydantic-settings), structured logging with secret redaction, Dockerfile.
4. **Database**: Postgres + pgvector via Docker Compose locally; Alembic migrations; base tables: `users`, `devices`, `audit_log`, `settings` (including `assistant_name`, default "Jarvis"). Every table has `owner_id`.
5. **Auth**: passkey (WebAuthn) registration/login for the owner, session tokens bound to device, device list with revoke. All endpoints require auth except `/health`.
6. **Encryption helpers** (`packages/guardian`): envelope encryption for tokens and sensitive fields; key from environment; tests.
7. **Audit log** (`packages/guardian`): append-only, hash-chained entries (each entry stores hash of previous); verification function; tests that tampering is detected.
8. **Policy gate skeleton** (`packages/guardian`): default-deny decision function `(actor, action, target, context) -> allow/deny/needs_approval`; policy file format; tests.
9. **Data-loss filter v0** (`packages/guardian`): redact card numbers (Luhn), SSNs, common account-number and OTP patterns; tests.
10. **Kill switch**: a setting that, when on, makes the policy gate deny everything; endpoint protected by auth; test.
11. **Security evals scaffold** (`evals/security`): test harness that runs prompt-injection and data-leak cases against the policy gate and DLP filter; runs in CI.
12. **Railway**: project with `staging` and `production` environments; Postgres plugin with pgvector; core service deploys from `main` to staging automatically, production only on tagged release; environment variables documented in `docs/deploy.md` (no values).
13. **Docs**: `docs/deploy.md`, `docs/security/threat-model.md` updated, ADRs for decisions made in this phase, `CHANGELOG.md`.

## Out of scope
Agents, LLM calls, Gmail/Calendar, the mobile app UI, laptop worker.

## Definition of done
- All issues closed via merged PRs.
- CI green on `main`; security evals pass.
- `/health` reachable on Railway staging; every other endpoint returns 401 without auth.
- Audit log tamper test passes; kill switch test passes.
- `docs/phases/phase-00.md` updated with what was built, test results, and known gaps.

## Owner actions (Gaurav)
- Enable branch protection when the repo goes public. It can't be enforced on the private repo, so it's deferred; steps are in `docs/OWNER_ACTIONS.md`.
- Add Railway environment variables when asked (never paste secrets into chat or code).
- Review and merge each PR.
