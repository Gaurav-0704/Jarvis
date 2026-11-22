# Changelog

All notable changes are recorded here, one section per phase release.

## [Unreleased] (proposed tag: `v0.1.0`, Phase 1: App Shell)

### Added
- **Expo app** (`apps/mobile`, SDK 58, web first) (#25):
  - TypeScript strict, expo-router, jest.
  - CI runs lint, types, tests, a web export and a bundle check. Dependabot covers npm.
- **Passkey sign-in in the app** (#26):
  - Web WebAuthn bridge and a typed API client.
  - Session in per-tab `sessionStorage` (never `localStorage`); a passkey step-up with one retry.
  - First-owner setup.
  - Core CORS limited to `JARVIS_ALLOWED_ORIGINS` (ADR 0004).
- **Seven-tab shell** (Chat, Tasks, Approvals, Decision Log, Activity, Calendar, Settings):
  - Phone and desktop layouts, light and dark themes.
  - The assistant name always comes from the server (#27).
- **Core tables and APIs** (migration 0004) (#28):
  - Tasks with threads, approvals (read-only), decisions with provenance, calendar events, and an activity view of the audit log.
  - `owner_id` everywhere and keyset paging.
- **Chat** (#29): messages are stored, with a "not connected yet" reply. No LLM calls. Message text never reaches logs or the audit log.
- **Tab views** (#30): tasks, approval cards (Approve/Reject disabled until the executor exists), decisions, activity and a two-week agenda.
- **Settings** (#31):
  - Assistant rename, with a restricted character set against injection.
  - Kill switch (turning it off needs step-up).
  - Devices: add a passkey, revoke.
  - Sign out.
- **Web push** (#32, ADR 0006):
  - RFC 8291/8292 on `cryptography`; no new dependencies.
  - Fixed payloads; push-host allowlist against SSRF.
  - Subscriptions encrypted at rest, plus approval reminders.
  - On iPhone, it needs Add to Home Screen.
- **Same-origin web app** (#33, ADR 0005): the core serves the app at `/app/`, with a strict CSP and security headers on every response. The bundle is checked for secrets and env values at build time.
- **Security evals** (#34): a new `app_surface` suite and six more policy cases (78 cases in total).

### Fixed
- The app shows "can't reach the server" with a retry, instead of signing out, when the core is briefly unavailable.

## [0.0.1] (Phase 0: Foundation)

### Added
- **Monorepo layout** from CLAUDE.md, `.editorconfig`, and CODEOWNERS covering every protected path (#2).
- **CI:**
  - ruff and mypy (strict) checks, and pytest against a real Postgres service.
  - gitleaks over the full history, with a checksum-pinned binary.
  - pip-audit and npm audit.
  - A security evals job, and a core image build-and-probe job.
  - Dependabot.
  - All actions are pinned to commit SHAs and run with read-only permissions (#3).
- **Cloud core** (`services/core`) (#4):
  - FastAPI app with `/health`. Docs and OpenAPI routes are off.
  - Settings come from environment variables, and staging/production fail fast when required ones are missing.
  - JSON logs with secret and data-loss redaction.
  - Non-root, digest-pinned Docker image.
- **Database** (#5):
  - Postgres with pgvector through Docker Compose (localhost only), and Alembic migrations.
  - Tables `users`, `devices`, `settings` (with `assistant_name`, default "Jarvis", and `kill_switch`), `audit_log`, `sessions` and `auth_challenges`. Every table has `owner_id`.
- **Auth** (#6):
  - Passkeys (WebAuthn), with first-owner bootstrap behind a one-time token.
  - Single-use challenges, and hashed device-bound session tokens.
  - Device list, add and revoke, and logout.
  - Every endpoint requires auth except `/health` and the passkey ceremony routes.
- **Encryption** (#7): AES-256-GCM envelope encryption with associated-data binding and key rotation.
- **Audit log** (#8): append-only and hash-chained per owner, with verification. The database blocks UPDATE, DELETE and TRUNCATE.
- **Policy gate** (#9):
  - Default deny, with strict TOML policies.
  - Payment, purchase and banking domains are forbidden in code.
  - Outbound actions always need approval, and untrusted input is quarantined.
  - Malformed (homoglyph) action names are rejected.
- **Data-loss filter v0** (#10): cards, IBANs, SSNs, account numbers, OTPs and passwords. Applied to logs and audit entries.
- **Kill switch** (#11): makes the gate deny everything. The toggle is authenticated and audited.
- **Security evals** (#12): 20 prompt-injection and scope-escape cases, plus 13 data-leak cases, run in CI.
- **Railway deploy config** (#13): staging deploys from `main`. Production is deferred (owner decision); `release.yml` deploys only `v*` tags on `main` commits with green CI. Deploy guide in `docs/deploy.md`.
- **Hardening from the independent review:**
  - Policy gate: untrusted input can't drop a deny, the forbidden-word check covers any segment of the action name, and outbound is the default.
  - Step-up (a fresh passkey) for adding a passkey, revoking a device, and turning the kill switch off. The last device can't be revoked.
  - A cap on outstanding login challenges. Fail-closed settings reads. No downgrades in deployed environments.
  - The build backend is locked.
- **Docs** (#14): deploy guide, updated threat model, encryption and DLP notes, ADRs 0002 and 0003.

### Fixed
- In staging and production, the core refuses to start unless the database schema is at the migration head. A skipped pre-deploy migration now fails the deploy instead of serving 500s behind a healthy `/health` (#22).

### Planning
- Phase 0 planning docs: CLAUDE.md, master brief, Phase 0 brief, ADR 0001, threat model, GitHub templates.
