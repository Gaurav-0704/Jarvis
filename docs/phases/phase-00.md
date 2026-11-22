# Phase 0: Foundation

Status: **complete**. PR #20 was merged on 2026-11-22 (`4ece1cf`). Follow-up fix #22 (staging schema guard) and decision #23 (Railway config deprecation) are open.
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

## Results (2026-11-22)

### What was built
| # | Issue | Delivered | Key commits |
|---|---|---|---|
| 1 | #2 Repo setup | Monorepo layout, `.editorconfig`, CODEOWNERS covering every protected path. MIT LICENSE was already in place. Branch protection is **deferred** (not enforceable on the private repo; OWNER_ACTIONS #1) | ba24d80 |
| 2 | #3 CI | ruff, mypy strict, pytest against a Postgres service (fails if the DB tests would skip), TypeScript job (skips until Phase 1), gitleaks over the full history with a checksum-pinned binary, pip-audit and npm audit, security evals job, image build-and-probe job, Dependabot (pip, docker, github-actions). Actions pinned by SHA with read-only permissions | 906dabf, a5ae248 |
| 3 | #4 Core skeleton | FastAPI app factory; docs and OpenAPI routes off; pydantic-settings with fail-fast checks for deployed environments; JSON logs that redact secrets and DLP findings; digest-pinned non-root image | 4599ac3 |
| 4 | #5 Database | Compose stack (pgvector, 127.0.0.1 only), Alembic 0001-0003, base tables plus sessions and challenges, `owner_id` on every table, audit log append-only in the DB | 12ef5ad |
| 5 | #6 Auth | Passkeys (WebAuthn) with a bootstrap token, single-use challenges, hashed device-bound sessions, device list/add/revoke, logout, step-up for sensitive actions, last-device guard. Every route needs auth except `/health` and the passkey ceremony routes | 44dccf9, 78b8866, 24baf0a |
| 6 | #7 Encryption | AES-256-GCM envelope encryption, AAD binding, rotation | d1e21cc |
| 7 | #8 Audit log | Per-owner hash chain, verification, per-owner write lock, DB triggers | 97ae8f5 |
| 8 | #9 Policy gate | Default deny; strict TOML policies; money domains forbidden in code; outbound by default; untrusted input can only tighten decisions; canonical-name check | 45e4043, 94da474, c8d8027, 24baf0a |
| 9 | #10 DLP v0 | Cards, IBAN, SSN, accounts, OTP and passwords, applied to logs and audit entries | fa153ac |
| 10 | #11 Kill switch | Per-owner switch, read on every gate decision; a missing row counts as on; turning it off needs step-up | 797c9b3, 78b8866 |
| 11 | #12 Security evals | 32 policy-injection and 15 data-leak cases (47 total), run in CI | 94da474 |
| 12 | #13 Railway | `railway.json` (pre-deploy migration, healthcheck); staging-only setup documented; `release.yml` (tag on `main` plus green CI; inactive until production exists) | 0a724ac, a5ae248, 5778b65 |
| 13 | #14 Docs | `deploy.md`, threat model v0.1, `encryption.md`, `dlp.md`, ADRs 0002 and 0003, CHANGELOG, smoke test | e9e54c4, 12660fb |

### Gate evidence
| Gate item | Result | Evidence |
|---|---|---|
| Every scope task done | Pass, except #13's live staging check (see "Known gaps") | Each issue has a progress comment with commits and acceptance criteria |
| CI green on the phase branch | Pass | https://github.com/Gaurav-0704/Jarvis/actions/runs/45030481415 (all 6 jobs) |
| Tests | Pass: **306 passed, 0 skipped** in CI (`JARVIS_REQUIRE_DB=1`); the same locally in the Linux test container | CI log, Python job |
| Security | Pass: 47/47 evals; gitleaks clean (26+ commits); pip-audit found no known vulnerabilities in the dev, build, audit and core locks | CI log; local runs |
| Clean history | Pass: 0 attribution lines in `git log origin/main..HEAD` | Local check |
| Smoke test (Docker Compose, staging config) | Pass: **20/20**. Audit chain verified (5 entries); a downgrade in staging is refused; no token in the logs; core runs as uid 10001 | `infra/scripts/smoke.py` against `compose.yaml` with `JARVIS_ENVIRONMENT=staging` |

### CLAUDE.md rules check
| Rule | Status |
|---|---|
| 1 Approval-first | Complies. Nothing outbound exists yet. The gate makes every non-internal action at least `needs_approval`; agents are denied `execute.*`; the executor itself comes in Phase 3 |
| 2 No payments | Complies. No such code paths; payment, purchase and banking terms are denied in the gate whatever the policy says |
| 3 Gmail scopes | Not applicable (no Google code yet) |
| 4 Scope guard | Not applicable to agents yet. The gate's default deny is the base it will build on |
| 5 Code-written audit log | Complies. Only services code writes it; hash-chained; append-only in the DB. Hardening tracked in #18 |
| 6 Provenance | Not applicable (no agents yet) |
| 7 Untrusted quarantine | Complies at gate level (untrusted input only reaches `untrusted_ok` rules). Agent-level quarantine comes in Phase 2 |
| 8 Secrets | Complies. gitleaks clean; `SecretStr`; log redaction; token hashes only; keys from env; `.env` never read |
| 9 DLP | Complies for logs and audit. LLM and outbound wiring come with Phases 2 and 3 |
| 10 Multi-user | Complies. `owner_id` on every table, tested. `auth_challenges.owner_id` is nullable for pre-auth challenges (ADR 0002) |
| 11 Protected paths | Complies via CODEOWNERS. **Exception:** branch protection can't be enforced until the repo is public (OWNER_ACTIONS #1) |
| 12 No marketplaces | Complies |
| 13 No public ports / auth everywhere | Complies. A route-walking test checks 401; Compose binds 127.0.0.1; docs routes off. WebSockets not applicable yet |

### Definition of done
| Item | Status |
|---|---|
| All issues closed via merged PRs | Pass. PR #20 was merged (`4ece1cf`) and closed #2-#14 |
| CI green on `main`; security evals pass | Pass. Green on the phase branch (run above), which merged into `main` |
| `/health` reachable on Railway staging; every other endpoint 401 | **Pass** (2026-11-22). See "Staging check" below. A defect was found: the schema was missing (#22) |
| Audit tamper test and kill switch test pass | Pass: `test_audit.py` (tamper, delete, reorder, insert), `test_audit_db.py::test_db_tampering_detected`, `test_kill_switch.py` |
| phase-00.md updated | This section |

### Independent review
Two fresh-context reviews were run, each given only CLAUDE.md, this brief and the diff.
- **Round 1**, 11 findings:
  - **Fixed:** 1-3 (policy gate: untrusted input dropped deny rules, prefix-only forbidden check, outbound was opt-in); 4 (release guards); 5 (step-up and the last-device guard); 6 (challenge cap); 8 (a settings read failed open); 9 (Dependabot coverage and the build lock); and the minor items.
  - **Partial:** 7. Downgrade refused when deployed; the rest is in #18.
  - **Not changed:** 10. MIT is an accepted decision (ADR 0001).
  - 11 is this section.
- **Round 2** confirmed the fixes and found 8 smaller issues, B1-B8, all fixed in 24baf0a:
  - B1: the 429 lockout, replaced by eviction.
  - B2: money terms that were run together or named by provider.
  - B3: a fetch in `release.yml` that needed credentials.
  - B4: reads wrongly treated as outbound.
  - B5: a missing environment name on Railway failing open.
  - B6: two parallel revokes racing.
  - B7: migration backfill.
  - B8: the untrusted check needing every matching rule.
  - It also flagged CODEOWNERS gaps, now closed.
- Round 2 said the DB tests "did not run". That was its own environment (no database URL). CI runs them: 306 passed, 0 skipped.

### Staging check (post-merge, 2026-11-22)
Run against https://faithful-truth-staging.up.railway.app, deployment `27980651` from `main` at `4ece1cf`.

| Check | Result |
|---|---|
| `GET /health` | 200 `{"status":"ok"}` |
| No token: `GET /auth/me`, `GET /auth/devices`, `POST /auth/logout`, `GET /settings`, `POST /auth/step-up/options` | 401 on all |
| `GET /docs`, `/openapi.json`, `/redoc`, an unknown path | 404 on all |
| `POST /auth/register/options` with no body | 422 (validation; the bootstrap token is still required) |
| Builder | **Dockerfile via `railway.json`**. The build log shows `load build definition from services/core/Dockerfile`, and `FROM python@sha256:e48f59cd…` matches the Dockerfile's pinned digest. No Railpack build plan |
| **Invalid bearer token on `GET /auth/me`** | **500, a defect (#22).** The logs show `psycopg.errors.UndefinedTable`: the database was never migrated. The deployment's manifest has `preDeployCommand: null` and `healthcheckPath: null`, so Railway didn't apply the `deploy` section of `railway.json`. That section includes the pre-deploy migration. It fails closed (no data, no access), but login can't work |

Fix: the code half is #22 (the core refuses to start in deployed environments unless the schema is at head). The owner half is OWNER_ACTIONS item 4 (set the pre-deploy command and healthcheck in the Railway UI, then redeploy). Railway also warns that `railway.json` stops working after 2026-12-01 (#23).

**Re-check after the owner's fix (2026-11-22, deployment `3e76a5ce`, still `4ece1cf`):**
- The manifest now has `preDeployCommand: ["python -m jarvis_core.migrate"]` and `healthcheckPath: /health`.
- An invalid bearer token on `GET /auth/me` gets **401** `{"detail":"unauthorized"}`. Before the fix it got 500.
- `POST /auth/login/options` gets **200**. That route writes to `auth_challenges`, so the schema exists.
- `/health` is 200. Every route without a token gets 401, and the docs routes get 404.

The startup guard from #22 takes effect once this PR deploys.

### Known gaps and follow-ups
- **Required before Phase 3** (label `before-phase-3`): #15 rate limiting, #16 account recovery, #17 cryptographic session binding and idle timeout, #18 keyed audit hashes, least-privilege DB role, external head anchor.
- #19: hash-pinned locks (`--require-hashes`).
- Railway is **staging only**. Production is deferred (owner decision). `release.yml` is inactive until it exists.
- Windows Smart App Control blocks `cbor2`'s native DLL, so local Python runs happen in a Linux container (ADR 0003).
- DLP v0 is regex-based and English-only. Gaps are in `docs/security/dlp.md`.
