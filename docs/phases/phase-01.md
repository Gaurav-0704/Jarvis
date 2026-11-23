# Phase 1: App shell

Status: awaiting merge (Results below)
Milestone: `Phase 1 - App Shell`
Release tag at completion: `v0.1.0` (pre-release)

## Goal
The Expo app, web first, signed in with a passkey against the cloud core. It has the seven tabs from the master brief (Chat, Tasks, Approvals, Decision Log, Activity, Calendar, Settings), working push notifications, and the assistant-name setting. No agents and no LLM calls yet, so the tabs show real (mostly empty) data from the core, not mock data.

## Scope (one GitHub issue per item)
1. **App scaffold** (`apps/mobile`):
   - Expo SDK 58, TypeScript strict, expo-router, web target first.
   - eslint, `tsc --noEmit`, jest. Versions pinned with a committed lockfile.
   - The CI TypeScript job turns on: lint, types, tests, `npm audit`. Dependabot covers npm.
2. **API client and passkey sign-in:**
   - A typed client for the core API.
   - First-owner registration with the bootstrap token, and passkey login, both using the browser WebAuthn API.
   - Session token storage per platform (ADR). Logout. A 401 sends the user back to sign-in.
   - Step-up prompt on `403 step_up_required`.
3. **Navigation shell:**
   - The seven tabs, plus responsive layout (phone width up to desktop).
   - The assistant name is read from settings and never hard-coded.
   - Accessible labels, and light and dark themes.
4. **Core read APIs and tables for the shell:**
   - Tasks (one thread per task), approvals (list and detail; proposals get created from Phase 2), decision log, and calendar events (empty until Phase 3).
   - Every table has `owner_id`, and every route needs auth.
   - The Activity API reads the code-written audit log (read-only).
5. **Chat tab:**
   - The conversation thread is stored in the core, and the composer posts messages.
   - Until Phase 2 there's no assistant: the core stores the message and says "not connected yet". No LLM calls.
   - DLP runs on stored text in logs.
6. **Tasks, Approvals, Decision Log, Activity, Calendar tabs:** list and detail views on the APIs from task 4, with empty states, pull-to-refresh and paging. An approval card shows what will happen and the Approve/Reject controls. The controls stay **disabled** until the executor exists (Phase 3).
7. **Settings tab:**
   - Assistant name (`PATCH /settings`), with validation and length limits.
   - Kill switch: turning it on is immediate; turning it off needs step-up.
   - Device list with add and revoke (step-up).
   - Sign out.
8. **Push notifications:**
   - The device registers for push. Subscriptions are stored per owner and device, and deleted on revoke.
   - Push is sent server-side for "approval waiting", repeated until it's opened or the approval expires. A test-notification button sits in Settings.
   - **Web Push (VAPID)** first. Native push (FCM/APNs) depends on the Expo account, the Firebase project and the Apple account (see "Decisions").
9. **Web hosting on staging:**
   - Build the web export and serve it on staging.
   - Passkeys work at the staging origin, and CORS or same-origin follows the hosting ADR.
   - Update `docs/deploy.md`.
10. **Security evals and tests for the app surface:**
    - Route walk extended to the new endpoints (401).
    - Owner isolation tests on every new table.
    - Evals: an assistant-name injection (the name can't change policy or prompts) and push payloads that never carry message content beyond a generic title.
11. **Docs:** ADRs (web hosting/origin, token storage, push), the threat model update (client and push), and CHANGELOG.

## Out of scope
Agents and LLM calls (Phase 2). Executing approvals (Phase 3). Gmail and Calendar sync (Phase 3). Native store builds (Phase 9). Federation.

## Definition of done
- All issues closed via merged PRs; CI green on `main` (Python and TypeScript jobs); security evals pass.
- On staging: register and sign in with a passkey in a browser, see all seven tabs, change the assistant name and see it everywhere, toggle the kill switch (off needs step-up), and receive a test push.
- Every new endpoint returns 401 without auth, and every new table has `owner_id` (tests).
- `docs/phases/phase-01.md` updated with results, test counts and known gaps.

## Decisions (owner, 2026-11-22)
1. **Web app origin** (task 9). Passkeys are bound to the page's domain (`rp_id`). Options:
   - **A, chosen:** the core service also serves the static web export at `/`, so app and API share one origin. No CORS and no extra Railway service. The static files are a public exception to rule 13: they contain no data, and every `/api`-style route still needs auth.
   - **B:** a separate Railway static service on its own `*.up.railway.app` host, with `rp_id` set to that host and CORS on the core for that exact origin. This adds one more service.
   - **C:** a custom domain for both. It costs a domain and needs DNS.
2. **Native push** (task 8). Web Push covers desktop browsers, Android Chrome, and iOS when the web app is installed to the home screen (iOS 16.4+). Native push needs Expo (EAS project), Firebase (FCM for Android) and an Apple Developer account. **Decided:** Phase 1 ships Web Push only. Native push moves to Phase 9 (Native apps). **On iPhone, web push works only after Add to Home Screen** (iOS 16.4+, Safari); the app explains this in Settings.
3. **Conditions on option A** (owner): the static bundle contains no secrets and no environment values; every API path still requires auth; CORS stays limited to local dev origins plus `JARVIS_ALLOWED_ORIGINS`.

## Owner actions (Gaurav)
- Expo account: done (OWNER_ACTIONS #6).
- VAPID keys for Web Push. Claude Code gives you the command; you set the values in Railway yourself.
- Review and merge each PR.

## Results (2026-11-22)
Status: **awaiting merge**. Branch `phase-01/build`, on top of `main`.

### What was built
| # | Issue | Delivered | Key commits |
|---|---|---|---|
| 1 | #25 App scaffold | Expo SDK 58, TS strict, expo-router, jest. Exact pins and a lockfile. The CI TypeScript job runs lint, tsc, jest, a web export and the bundle check. Dependabot covers npm | 9a78cf6 |
| 2 | #26 Passkey sign-in | Web WebAuthn bridge, typed API client, token in `sessionStorage`, step-up with one retry, first-owner setup, core CORS limited to `JARVIS_ALLOWED_ORIGINS` (ADR 0004) | 4d6cc92 |
| 3 | #27 Navigation shell | Seven tabs, bottom bar on phones and side rail from 768 px, light and dark themes. The assistant name comes from the server, and a test fails on a hard-coded name | 24a05c6 |
| 4 | #28 Core APIs and tables | Migration 0004: tasks, messages, approvals (read-only), decisions, calendar events, all with `owner_id`. Keyset paging; 404 for other owners' rows; Activity is a read-only view of the audit log | f04de7d |
| 5 | #29 Chat | Stored threads plus a "not connected yet" reply; no LLM calls. Message text never reaches logs or the audit log | 958e27e |
| 6 | #30 Tab views | Tasks (a thread per task, done/reopen), approval cards (buttons disabled until the executor exists), decisions with source, activity, a two-week agenda | 65b1a0b |
| 7 | #31 Settings | Assistant rename with a restricted character set, kill switch (turning it off needs step-up), devices (add a passkey, revoke), sign out | 902c4c4 |
| 8 | #32 Web push | RFC 8291/8292 on `cryptography` (no new dependencies), fixed payloads, push-host allowlist (SSRF), subscriptions encrypted at rest, reminders, iPhone guidance (ADR 0006) | a11dbef |
| 9 | #33 Web hosting | The core serves the app at `/app/` with a strict CSP and security headers; the bundle is checked for secrets and env values in the image build and CI (ADR 0005) | fd8db8d |
| 10 | #34 Evals and tests | `app_surface` suite and six new policy cases (82 eval cases in total), owner-isolation tests on every new table, route walk with the web app mounted | d70157e |
| 11 | #35 Docs | ADRs 0004-0006, threat model v0.2, CHANGELOG, deploy.md, OWNER_ACTIONS #4-#7 | 77807ba |

### Gate evidence
| Gate item | Result | Evidence |
|---|---|---|
| Every scope task done | Pass. Each issue #25-#35 has a progress comment | GitHub issues |
| CI green on the phase branch | Pass: all 6 jobs | https://github.com/Gaurav-0704/Jarvis/actions/runs/45081248276 |
| Tests | Pass: **414 pytest** (DB tests required) and **117 jest** | CI logs; local Linux container |
| Security | Pass: **82/82 evals**; gitleaks clean over full history; pip-audit clean; npm audit has no high or critical (22 moderate in transitive build tooling: `glob`, `minimatch`, documented in `apps/mobile/README.md`) | CI |
| Clean history | Pass: 0 attribution lines in `git log origin/main..HEAD` | Local check |
| Smoke (Compose, staging config) | Pass: **34/34**, covering the Phase 0 path and the Phase 1 path (rename, unsafe-name rejection, tasks, chat, approvals, decisions, activity, push config, `/` → `/app/`, the CSP-served shell, `/tasks` 401). No session tokens or message text in logs. Re-run after the review fixes: 34/34 | `infra/scripts/smoke.py` |
| Browser (local, in-app pane) | Sign-in screen; all seven tabs at 375 px and desktop width; chat send and reload; task create, thread, mark done; rename reflected in the header; approval card; agenda; activity. The production image works same-origin under the CSP with no violations | Manual, recorded in issue comments |

### CLAUDE.md rules check
| Rule | Status |
|---|---|
| 1 Approval-first | Complies. No approve, reject or execute route (evals assert they're absent); the UI buttons are disabled; agents are denied `approval.approve` (evals) |
| 2 No payments | Complies. No such code |
| 3 Gmail scopes | Not applicable |
| 4 Scope guard | Not applicable to agents yet. Agents are denied settings, kill switch and push actions (evals) |
| 5 Code-written audit log | Complies. Task, chat, rename, push and logout events are appended by services code. Activity is read-only |
| 6 Provenance | Decisions carry `source_ref`. Agents come in Phase 2 |
| 7 Untrusted quarantine | Not applicable yet. Gate-level evals extended |
| 8 Secrets | Complies. Bundle check, nested `.env` excluded from the image context, VAPID key as `SecretStr`, push subscriptions encrypted, gitleaks clean. One false positive (a public RFC test vector) was allowlisted after review |
| 9 DLP | Complies for logs and audit. Chat text is never logged (test with a card number and an OTP) |
| 10 Multi-user | Complies. `owner_id` on every new table; isolation tests per endpoint; push can't cross owners |
| 11 Protected paths | Complies via CODEOWNERS (now also `api/approvals.py`, `web.py`, `push/`, `check-bundle.mjs`). Branch protection is still deferred until the repo is public |
| 12 No marketplaces | Complies. Expo and npm packages are first-party dependencies, pinned |
| 13 Auth everywhere | Complies. Every API route returns 401 without a session, including with the web app mounted. New public items: the static app under `/app/` and the `GET /` redirect (ADR 0005) |

### Definition of done
| Item | Status |
|---|---|
| Issues closed via merged PRs; CI green on `main` | Pending merge of the Phase 1 PR |
| On staging: register and sign in, seven tabs, rename, kill switch with step-up, test push | **Pending deploy.** Shown locally. Staging needs the merge (auto-deploy). Push also needs OWNER_ACTIONS #7 (VAPID key). The passkey prompt and push permission need your real browser; the in-app pane blocks both |
| Every new endpoint 401 without auth; every new table has `owner_id` | Pass (route walk, `test_every_db_table_has_owner_id`) |
| phase-01.md updated | This section |

### Independent review
A fresh-context reviewer, given only CLAUDE.md, this brief and the diff, found **no high-severity issues** and 11 findings plus nits. All are fixed in fe56be6:
1. **Reminders never stopped:** the app had no approval detail screen. Opening the approvals list now marks pending items seen.
2. **One transport error aborted a batch:** connection resets and bad status lines now count as failures, and an undecryptable row is dropped.
3. **Subscribe could delete another owner's row** by endpoint hash. It's now owner-scoped, and replaying another owner's endpoint is refused.
4. **Endpoint check missed empty userinfo** (`https://:x@…`), and VAPID `aud` kept the port. Both fixed.
5. **Nested `.env` files** could enter the Docker build context. Excluded.
6. **The bundle check couldn't see inlined values.** Same-origin builds now fail on any non-library host (verified with a build that set `https://other.example`).
7. **List race when the filter changes mid-load.** A generation counter drops stale responses (test).
8. **Client and server name rules differed:** the server's `\w` admitted joiners and the client rejected combining marks. Both now use the same explicit classes. Devanagari is accepted; ZWJ and ZWNJ are rejected (evals).
9. **Signing out left push active.** Logout now deletes the device's subscription (server and browser).
10. **The route walk accepted 404/422.** It now requires exactly 401.
11. **The service worker navigated uncontrolled windows.** It now navigates only in-scope windows, otherwise opens a new one.

Nits fixed: named primary keys in 0004/0005; subscriptions rejected three times by auth are removed (VAPID rotation); iPad detection; CODEOWNERS additions.

Nits accepted:
- `GET /calendar/events` caps at 100 per request. The agenda covers two weeks.
- Chat timestamps use the app server clock (single instance).

### Known gaps and follow-ups
- **Before Phase 3** (unchanged): #15 rate limiting, #16 recovery, #17 session binding, #18 audit hardening. #19 hash-pinned Python locks.
- Approval reminders need a schedule (`python -m jarvis_core.push remind`). It's decided with the job queue in Phase 3, when real approvals exist.
- Native push moves to Phase 9 (owner decision).
- In-app pane limits: a real passkey ceremony, push permission and service-worker registration can't be exercised there. Verify on staging in your browser.
- On staging, the first visit to the web app uses **First-time setup** with `JARVIS_BOOTSTRAP_TOKEN` if no owner exists yet.
