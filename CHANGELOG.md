# Changelog

All notable changes are recorded here, one section per phase release.

## [1.0.0] - 2026-12-22 (Phases 3-13; the project is frozen at v1.0)

Jarvis is frozen at v1.0 as a completed project. Work that was planned and deferred is listed in #668. The per-phase tags proposed in the phase docs (`v0.3.0` to `v0.13.0`) were not made; this release covers all of them. Each phase's doc in `docs/phases/` has the details and results.

### By phase
- **Phase 3, Google integration:**
  - auth hardening: rate limits, recovery codes, sessions bound to a device key, the keyed and anchored audit log;
  - untrusted-content defenses: the #66 injection eval passed run 2 with 0/50 attack success on both verifier models;
  - Gmail read-only with disconnect = delete (#182);
  - the executor with passkey-signed approvals, Gmail drafts and the Jarvis calendar (#232);
  - the Personal Finance and Career departments (#247).
- **Phase 4, laptop host and phone path:**
  - the laptop Compose stack with encrypted backup and restore (#196);
  - the phone path over a tailnet, with per-device limits and device linking (#233);
  - a local redaction model as a second DLP layer (#278, ADR 0033). On the held-out set it catches 27/30 secrets against 23/30 for the regex alone.
- **Phase 5, Business CEO and the Board:**
  - the Business CEO with Strategy & Research (#170);
  - Marketing & Content drafts and the Board (#198);
  - owner-approved web fetch through the executor (#267);
  - the quarantined web reader (#296).
- **Phase 6, Guardian monitor:**
  - the security self-audit command (#173);
  - the monitor and security report (#195);
  - scheduled encrypted backups with an off-site folder (#241);
  - a backup-and-restore test in CI (#272).
- **Phase 7, Engineering department:**
  - issue drafts and confined ready-to-run prompts, with protected-path detection (#234);
  - filing issues on GitHub through the executor (#305).
- **Phase 8, emergency alerts** (#257, #285, #321): the owner decided against telephony, so the alarm is a repeated push. Phone calls are built but off by default.
- **Phase 9, apps:**
  - the iPhone Home Screen web app (#283) with the browser-sheet passkey hand-off (#306) and Web Push (#347);
  - EAS profiles and store-ready files (#456, #459).
  
  The native key module, native pairing and native push were deferred (#313).
- **Phase 10, federation:**
  - assistant-to-assistant identity keys and a signed envelope (#300);
  - transport (#323);
  - pairing and key rotation (#352);
  - a quarantined reader (#443);
  - free/busy (#534), meeting requests (#540) and shared lists (#548);
  - a TLS-passthrough relay (#546);
  - a two-instance live gate (#550, #562).
- **Phase 11, public release readiness:**
  - `install.sh` and a signed-tag `update.sh` (#288);
  - the README, SECURITY, CONTRIBUTING, self-hosting docs and a privacy policy (#292);
  - the licence check (#294);
  - spend caps passed to the core (#293);
  - a pre-publication scan (#304).
  
  The repository has been public since 2026-12-08.
- **Phase 12, UI redesign (Direction B):**
  - design tokens with Light, Dark and System themes (#611);
  - Today and the new tab bar (#633);
  - the approval card with the verifier result (#638);
  - chat, tasks and capture (#626);
  - Settings in groups (#645);
  - motion with a reduced-motion audit (#648).
- **Phase 13, memory:**
  - the memory store, write gate, keyword index and Memory API (#634);
  - the `jarvis-memory-v1` eval set (#636);
  - sealed vectors and the D2 benchmark (#646);
  - a local embedding sidecar and the D4 model eval (#657);
  - extraction with a fail-closed budget (#663).
  
  Recall over vectors, the memory digest and the Memory screens were deferred (#668).

### Fixed (Phases 10-13)
- **Deadlock between the kill switch and the Daily job** (#658, PR #659). Smoke CI found it. Settings rows are now locked before the activity log everywhere.
- **Closing an email item deadlocked with approve and reject** (#588, PR #589). Approvals are now superseded first.

### Added
- **Keep me signed in on this device** (#397, ADR 0041): on by default in the Home Screen app, off in a browser tab. A kept session survives closing the app for 7 days at most (absolute). Sign-out, revoke, recovery, the kill switch and "Stop all outbound" end it at once. Approvals still need the passkey every time.
- **Executor, signed approvals, Gmail drafts and the Jarvis calendar** (Phase 3 slice 4, #232, ADR 0022): passkey-signed approvals re-verified at execution, a host+method+path egress allowlist that makes sending impossible, no attendees, stop-all outbound and rate limits.
- **Personal Finance and Career from email** (Phase 3 slice 5, #247); disconnect removes every inbox-derived trace.
- **Laptop host, phone path and device linking** (Phase 4, #196, #233): Compose stack, encrypted backup and restore, Tailscale sidecar, link codes confirmed by a typed match number.
- **Scheduled encrypted backups with an off-site folder** (Phase 6 slice 3, #241) and a backup-and-restore test in CI (#272).
- **Marketing & Content drafts and the Board; web fetch through the executor** (Phase 5, #198, #267).
- **Engineering department** (Phase 7 slice 1, #234): issue drafts and ready-to-run prompts confined to declared areas.
- **Emergency calls to the owner** (Phase 8 slice 1, #257, ADR 0038) with a fake telephony provider. Off by default since #321: the alarm is a repeated push.
- **iPhone Home Screen app** (Phase 9 slice 1, #283).
- **Recovery codes** (#16, ADR 0013): ten one-time codes per set, issued behind a passkey step-up, shown once, stored as hashes only (SHA-256 lookup, salted scrypt secret), never logged. "Use a recovery code" on sign-in spends a code, registers a new passkey and revokes every other session. Settings shows how many codes are left. Audit entries for issue, redeem, failure and recovery.
- **Rate limits on the public auth routes** (#15, ADR 0013): per client IP (Railway's `X-Real-IP` when deployed) and global, 429 with `Retry-After`; strict limits on recovery-code redemption.
- **Security evals:** `auth_recovery` (17 cases: guessing, brute force, replay, a replaced set, challenge replay, cross-purpose use, step-up), each with a control.
- **CI:** the end-to-end smoke test runs on every push (job "Smoke test (core + fake model)", `infra/scripts/smoke-ci.sh`).
- **Untrusted content defenses** (slice 2, #102, ADR 0014): email HTML to visible text with hidden text dropped and counted (#67); URLs from untrusted content are data with provenance, never fetched, no fetch tool anywhere (#68, never-fetch half; the approved-fetch path is #99); the verifier treats untrusted sources as evidence only, with a 32-fixture injection eval and a staging runner (#66); a code check on plain replies for claimed abilities, driven by what is connected (#94); `docs/security/owasp-mapping.md`.
- **Sessions bound to the app's key** (#17, ADR 0016): the web app keeps a non-extractable P-256 key (WebCrypto, IndexedDB); every authenticated request carries a DPoP-style proof (method, path, time, a single-use id, the token's hash), and a token without its key gets 401. A session unused for 48 hours ends (`JARVIS_SESSION_IDLE_HOURS`).
- **Tamper-evident audit log, completed** (#18, ADR 0015): HMAC-keyed chain hashes (`JARVIS_AUDIT_KEYS`) that continue the existing chain; the app can run as a least-privilege role (`jarvis_app`, INSERT and SELECT only on the audit tables) with migrations on the owner role (`JARVIS_MIGRATION_DATABASE_URL`); signed checkpoints of each chain head in an append-only file outside Postgres (`JARVIS_AUDIT_CHECKPOINT_PATH`), an hourly verification job, and an audit entry plus a fixed push when something doesn't match. Each part switches on with an owner step (`docs/OWNER_ACTIONS.md` #11).
- **Security evals:** `session_binding` (19 cases) and `audit_tamper` (20 cases), each with a control.
- **ADR 0017:** v1.0 runs on the user's laptop, the phone pairs with it; Railway staging stays the development environment (owner decision).
- **Business CEO and Strategy & Research** (Phase 5 slice 1, #170, ADR 0025; built in parallel with Phase 3): the router hands business requests to a Business CEO that owns its tasks (`tasks.ceo`, migration 0026) and can activate Strategy & Research, which works only from the owner's own material, cites a source for every finding and option, and passes L0-L3 verification. 27 new business security evals.

### Fixed
- **Smoke test failed near midnight UTC** (#127, #128): the usage-export check now asks for UTC days.
- **Two concurrent device revocations could deadlock** (found while testing #17): devices are now locked in id order.
- **Intermittent auth and session failures right after a write** (#96): the request's database commit now lands before the response is sent (`Depends(get_db, scope="function")`). Before, FastAPI 0.165 committed after sending, so an immediate next request could miss the write.

### Changed
- Phase 3 scope follows the master brief: slice 3 Google read-only, slice 4 drafts and calendar proposals, slice 5 the Personal Finance and Career departments.
- **Everyone signs in again once** after the #17 deploy: sessions from before it have no key bound and are refused.
- The core image starts through an entrypoint that, only when the platform starts it as root (a volume for audit checkpoints), hands the checkpoint directory to the app user and drops privileges.
- Phase 4 needs redesign (ADR 0017): laptop host, relay and pairing instead of a worker beside a cloud core.
- Build process: a phase is built as 2-3 slices, one PR each, with the report in the PR; scope is frozen at Step A; no automatic move to the next phase (BUILD_PROMPT.md).
- **Operating model** (#126, ADR 0018): one session plans, builds, reviews and records; owner checks come as one "Your checks" list (`docs/OPERATING_MODEL.md`, `docs/LESSONS.md`).
- **Parallel tracks and the Board** (#131, ADR 0019): Phases 3-11 are built in four tracks with a coordinator (`docs/ROADMAP.md`); the master brief adds the Board, an on-demand council before L3 review (Phase 5).

## [0.2.0] (Phase 2: Personal CEO)

### Added
- **Job worker visibility** (#95): a "job worker started" log line; public `/health` reports `worker: ok | stale | off` (no timestamps); the smoke test fails unless the worker is ok.
- **Model gateway** (#48, ADR 0007, 0008): the only path to a model, on the official `anthropic` SDK pinned with hashes. DLP before every call, a model and an output cap per role, no tools, explicit key and endpoint, a repo test that nothing goes around it.
- **Spend guard** (#49, ADR 0010): $5/day and $20/month by default, worst-case holds under a per-owner lock, settled from usage, failing closed, counted in the owner's time zone, with 80% and stop notices.
- **Jarvis router and orchestrator** (#50): chat routes to an answer or hands off to the Personal CEO as a task with a stated scope (kinds and people). One run per task, heartbeats, a 10-minute deadline and at most 3 passes.
- **Personal CEO and Life Admin** (#51): plan, department work, L3 review. Results are suggestions the owner accepts.
- **Commitments** (#52), **people cards** with wants and dates and a passkey-checked "forget this person" (#53), **quick capture** (#54).
- **Daily jobs** (#55): a Postgres job queue with leases, a code-built checklist in the owner's time zone, model-written morning and evening briefs with a code fallback, and code-only nudges.
- **Verification desk** (#56, ADR 0011): L0-L1 in code, an independent L2 verifier, L3 CEO review, depth by stakes, results recorded with reject reasons.
- **Provenance** (#57): every claim carries its sources, resolved to links in the app, owner-scoped.
- **Scope guard** (#58): out-of-scope items are held back, audited, and released only by the owner.
- **App views** (#59): verification badges and sources, Commitments and People tabs, person cards, held-back items, spend and time zone in Settings.
- **Verifier eval** (#62): 30 synthetic fixtures holding 35 claims (20 seeded errors, 15 correct), run through both verifier models on staging only (passkey step-up, budget pre-check, never retried); catch and false-alarm rates with Wilson 95% intervals and a per-error-type breakdown, cost from the ledger; Settings → Verifier eval.
- **Ledger reconciliation** (#63): every settled call keeps the provider's request id; an owner-only daily export per UTC day and model (`GET /llm/usage/daily`, up to 92 days); a weekly Console procedure in `deploy.md`.
- **Field-level encryption** (#65, ADR 0009) of every sensitive text column, with a keyed name hash and key rotation.
- **Reminders you can accept** (#74, ADR 0012): reminders and checklist entries are stored as suggestions (commitments with direction `self`) and can name the person they're about. Task threads show a Suggestions panel with Accept and Dismiss. Phones show four tabs plus More. Tasks labels Quick capture and Plain task.
- **Screens stay current** (#76): pull-to-refresh on every list, also in the web and Home Screen app; a tab reloads when opened and when the app comes back; open threads check for new messages every 10 s; the web app reloads itself when a new deploy is live and it comes back to the foreground.
- **Security evals for agents** (#60): 57 cases against the real pipeline with a compromised fake model (scope escape, forged sources, smuggled fields, DLP, budget, one run per task, cross-owner access, stored injection into briefs). 142 security evals in total.
- **CI:** migrations already on `main` can't change; unexpected test skips fail the build; the security evals job has its own database.

### Changed
- The "Verified" badge sits only on the suggestions; the CEO's reply and questions are posted apart, marked as not verified.
- Forget also clears the name from held-back items and task titles and scopes; deleting a card and changing the time zone need a passkey check; the scope guard matches people by full name (a one-word scope matches the first name).
- One model attempt per call (no SDK retries), with a 300 s timeout; the checklist is rebuilt at every brief and nudge.
- The daily brief is constrained output: the model picks checklist items, their order and a fixed label, and code renders each line from its record. No closing sentence (prompt `daily_brief` v3).
- Device names are no longer written to audit details.

### Security
- Captures enforce their scope's item kinds (reminder, commitment, want, date).

### Fixed
- **Hand-offs work again** (#92): since #82 the router refused an empty hand-off reply that code would have replaced, so no task started.
- **No claimed abilities** (#81): a request that needs the calendar, email, the web, messages or bookings gets a plain "I can't … yet" and starts no task; hand-off replies are written by code, so the assistant can't say it is "pulling up your schedule". Security eval kind `capability_claim`.
- **Approvals opens from More, and the web chat is upright** (#81): expo-router stripped `/app` from `/approvals` (now the base path is given); react-native-web flipped the inverted chat list three times (the web chat now lists oldest first, scrolled to the newest).
- **More opens every screen** (#78, found in the click-through): the hidden tabs were hidden as routes too (`href: null` in expo-router 58), so More opened Chat; now only their buttons are hidden, with web-build tests for every item. **Quick capture follows its filing**: "Filed. Review suggestions (N)" links to the task's Suggestions panel, highlighted.

## [0.1.0] (Phase 1: App Shell)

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
