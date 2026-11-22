# Phase 1: App shell

Status: in progress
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
