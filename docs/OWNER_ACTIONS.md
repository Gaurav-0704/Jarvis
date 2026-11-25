# OWNER_ACTIONS.md

Steps only Gaurav can do (his accounts, keys, approvals, paid services). Claude Code adds items here and continues with work that doesn't depend on them.

Status values: `pending`, `deferred`, `done`.

## Open

### 1. Branch protection on `main` (deferred until the repo is public)
- Status: deferred
- Phase: 0 (issue #2)
- Why deferred: GitHub doesn't enforce branch protection or rulesets on private repos under the current plan.
- Interim controls: `.claude/settings.json` blocks `git push origin main`, force-push and `gh pr merge` for Claude Code. All changes go through PRs that Gaurav merges.
- Gaurav is the only collaborator and PRs are opened under his account. GitHub doesn't let you approve your own PR, so an approval requirement would block every merge.
- When the repo goes public, do this in **Settings → Branches → Add branch ruleset** (or classic protection rule) for `main`:
  1. Require a pull request before merging, with **0** required approvals.
  2. Do **not** require review from Code Owners.
  3. Require status checks to pass: the CI jobs from issue #3 (lint, type check, tests, gitleaks, dependency audit, security evals).
  4. Require branches to be up to date before merging.
  5. Block force pushes and deletions.
  6. Leave "Do not allow bypassing" **off**, so the owner can't get locked out.
- Turn on Code Owners review (and 1 required approval) only if a second maintainer joins.
- Alternative: tell Claude Code to apply the same settings with `gh api` once the repo is public.

### 4. Railway staging: apply the deploy settings, then redeploy (issue #22)
- Status: **done** (2026-11-22). The owner set the pre-deploy command and healthcheck. Re-check passed: invalid token gets 401, and the schema exists.
- Why: on the first staging deploy, Railway used the Dockerfile from `railway.json` but **not** its deploy settings. The migration never ran, so the database has no tables. `/health` is 200 and unauthenticated requests get 401, but any request that reaches the database gets 500.
- Steps, in Railway **staging → service `faithful-truth` → Settings → Deploy**:
  1. **Pre-deploy command:** `python -m jarvis_core.migrate`
  2. **Healthcheck path:** `/health`, with a timeout of `60`
  3. **Redeploy** the latest deployment (or merge the #22 PR, which deploys automatically).
- Then tell Claude Code. It re-runs the deploy.md checks, including the invalid-token check (it must return 401, not 500).
- Also decide **#23**: `railway.json` is deprecated after 2026-12-01. The recommendation is to migrate to `.railway/railway.ts`.

### 5. Phase 1 decisions (docs/phases/phase-01.md, "Decisions needed")
- Status: **done** (2026-11-22).
- **Decision 1, web app origin** (#33): **option A.** The core serves the web app at the same origin. Conditions: no secrets or env values in the static bundle, every API path still requires auth, and CORS is limited to local dev origins plus `JARVIS_ALLOWED_ORIGINS`.
- **Decision 2, native push** (#32): it **moves to Phase 9.** Phase 1 ships Web Push only. iPhone web push needs Add to Home Screen.
- **#23:** migrate to `.railway/railway.ts` now, staging only. The plan is shown in PR #36; apply only after owner approval.

### 6. Expo account (Phase 1; needed only for native builds and native push)
- Status: **done** (2026-11-22).
  - Username `gaurav0704`, account (owner) `gaurav0704s-team`, project slug `jarvis`, project ID `21eff98c-ca2f-4617-b66c-bde53414a0ce`.
  - 2FA is on. GitHub is **not** connected to Expo, deliberately.
  - Recorded in `apps/mobile/app.json` (`owner`, `extra.eas.projectId`).
  - The steps below are kept for reference.
- It's needed for: a native development build on your phone, and native push tokens. Expo Go no longer delivers push notifications, so native push needs a dev build tied to an EAS project.
- Steps (free plan; no payment method):
  1. Sign up at https://expo.dev/signup. Pick a username; it becomes the project owner in URLs.
  2. Turn on two-factor auth: **Account settings → Security → Two-factor authentication**.
  3. Create the project: **Projects → Create a project**, display name `Jarvis`, slug `jarvis`.
  4. Send Claude Code the **project ID** (a UUID on the project page) and your **username**. Neither is a secret. Claude Code adds them to `apps/mobile/app.json` (`owner`, `extra.eas.projectId`).
- Don't create an access token (`EXPO_TOKEN`) yet. CI only needs it for EAS Build/Update, in Phase 9.
- Don't sign in to `eas-cli` for Claude Code. If a command ever needs an Expo login, you run `npx eas-cli login` in your own terminal and type the credentials yourself.
- Later, with native push: a Firebase project (FCM credentials for Android) and the Apple Developer account (Phase 9).

### 7. Web Push key for staging (Phase 1, #32)
- Status: **done** (2026-11-23).
  - The owner set `JARVIS_VAPID_PRIVATE_KEY` and `JARVIS_VAPID_SUBJECT` on staging and tested notifications on the laptop and the iPhone (Home Screen app).
  - Claude Code checked that both names exist (values not read). Deploy `7db3fbba` is SUCCESS, `/health` returns 200, and `/push/config` and `/auth/me` return 401 without a session.
  - The steps below are kept for reference and for rotation.
- The private key is a secret. Don't paste it into chat, commit it, or leave it on screen. The steps below copy it straight to the clipboard.
- On your own machine, in PowerShell, from `D:\Projects\Jarvis` on an up-to-date `main`:
  1. `git checkout main; git pull`
  2. `docker build -f services/core/Dockerfile -t jarvis-core .` (a few minutes)
  3. `docker run --rm --entrypoint python jarvis-core -m jarvis_core.push generate-vapid | Set-Clipboard`. Nothing is printed: the key is now on the clipboard.
- In Railway, **staging → `faithful-truth` → Variables**, add **both** variables before deploying. A key without a subject, or a malformed key, stops the service from starting. Railway then keeps the old version running, but push stays off.
  1. **New Variable**: `JARVIS_VAPID_PRIVATE_KEY`, then paste (Ctrl+V).
  2. **New Variable**: `JARVIS_VAPID_SUBJECT` = `https://faithful-truth-staging.up.railway.app`
  3. **Deploy** the staged changes.
  4. Clear the clipboard: `Set-Clipboard -Value $null`
- Tell Claude Code. It checks that the new deploy is healthy and that `GET /push/config` is still 401 without a session. Variable values aren't read.
- Then, in the app on staging: **Settings → Notifications → Turn on notifications**, then **Send test notification**.
- iPhone (iOS 16.4+): open the staging URL in Safari, tap **Share → Add to Home Screen**, open the app from the Home Screen icon, sign in there, and turn notifications on. Safari tabs (not the Home Screen app) cannot receive web push.
- Rotating later: generate a new key, replace the variable, and redeploy. Existing browser subscriptions stop working, so turn notifications on again on each device.

### 8. Anthropic API key and budget for staging (Phase 2)
- Status: **done** (2026-11-23).
- The owner created the Console workspace `jarvis-staging` with a **$20/month** spend limit and created the API key inside that workspace.
- On Railway **staging → `faithful-truth` → Variables**, the owner set:
  - `JARVIS_ANTHROPIC_API_KEY` (secret)
  - `JARVIS_LLM_MONTHLY_BUDGET_USD` = `20`
- Claude Code checked that both names exist (names only; values not read). No unprefixed `ANTHROPIC_API_KEY` is set.
- The daily cap is $5, a code default. It's optional to set `JARVIS_LLM_DAILY_BUDGET_USD`.
- Billing: API usage is billed separately from Claude Max, with no included credits (owner confirmed).
- Production gets its own workspace, key and limit when it's set up. Never reuse the staging key.
- Rotating the key: create a new key in `jarvis-staging`, replace the variable, deploy, then revoke the old key in the Console.
- Not in GitHub secrets: CI uses a fake provider and never calls the API.

### 9. Name-hash key for staging, before merging the Phase 2 PR (#65)
- Status: open
- Why: field-level encryption (ADR 0009) adds a second keyring, used for people-card name hashes. From the Phase 2 merge on, staging refuses to start without it, and migration 0013 needs it to encrypt existing rows.
- Steps:
  1. Run `python -m jarvis_guardian.crypto generate`. It prints the key to your terminal only.
  2. On Railway staging (service `faithful-truth`), add `JARVIS_NAME_HASH_KEYS=n1:<that key>`. It must be a **different** key from `JARVIS_ENCRYPTION_KEYS`.
  3. Keep both keyrings somewhere outside Railway too (for example your password manager). Without `JARVIS_ENCRYPTION_KEYS`, the encrypted text can't be recovered.
- Claude Code checks the variable name (never the value) before the gate.

### 10. Run the verifier eval on staging (Phase 2, #62): after merge, before `v0.2.0`
Phase 2 closes only when this has run and its results are recorded. It spends real money: at most **$2.25** (worst case; the real cost is usually a fraction of it).
1. Wait until staging has deployed the merged `main`.
2. Make sure at least $2.25 of today's model budget is left: check Settings → Model spend. The run refuses to start otherwise.
3. In the app, go to Settings → Verifier eval → **Run verifier eval**, and confirm the passkey check.
4. After about 5 minutes, tap **Refresh**. The report shows, for each verifier model: the catch rate, the false-alarm rate, each error type, and the cost.
5. Tell Claude Code the run finished. It reads the report through the API with your session and records it in `docs/phases/phase-02.md` (Results).

**Pass criteria** (your decision, 2026-11-25), per model, on a complete run with no failed calls: at least 17 of the 20 seeded claims caught, at least 3 of 4 in each error type, and at most 2 false alarms on the 15 correct claims. The run judges 30 fixtures holding 35 claims. If a model misses any of these, `v0.2.0` waits for your decision: change a model, tune the prompt (a follow-up issue), or accept it with a reason.

### 2. Railway setup: staging only (Phase 0, issue #13)
- Status: **done for staging** (2026-11-22). Production is **deferred**. **Staging only, to save cost** (owner decision, 2026-11-22).
- Result: staging has the core service `faithful-truth` (https://faithful-truth-staging.up.railway.app) and `pgvector` (`pgvector/pgvector:pg17`, with a volume). Both are online, and the variables are set per deploy.md (names checked by Claude Code, values not read). The core deployed from `main` at `4ece1cf`. The build used `services/core/Dockerfile` (confirmed in the build log), not Railpack. One follow-up is item 4 above (deploy settings).
- You create **one** `staging` environment with **one** core service and **one** pgvector database.
- **Deferred to a later phase:** the production environment's services, the production database, and the `RAILWAY_PRODUCTION_TOKEN` secret. `release.yml` stays in the repo but does nothing until production exists. See "Setting up production" in [deploy.md](deploy.md).
- Names and formats for every variable are in [deploy.md](deploy.md). Enter the values in the Railway dashboard yourself. Never put them in chat or code.

**2a. Stop production deploying from `main`. Done** (2026-11-22, owner verified in Railway: production's branch trigger is disconnected).

**2b. Create the `staging` environment with one core service.**
1. Go to **Environments → New environment**, name it `staging`, and choose **Duplicate production**. That copies the `Jarvis` core service definition, not its data.
2. In **staging**, open service **Jarvis → Settings → Source**. Connect the repo `Gaurav-0704/Jarvis` on branch `main` with automatic deploys **on**.
3. Generate a Railway domain for it (**Settings → Networking → Generate domain**). Note it for `JARVIS_RP_ID` and `JARVIS_ALLOWED_ORIGINS`.

**2c. Add one pgvector database, in staging only.**
1. In **staging**: **New → Docker Image → `pgvector/pgvector:pg17`**, and name the service `pgvector`.
2. Add a volume mounted at `/var/lib/postgresql/data`.
3. Set the pgvector variables from deploy.md. Don't generate a public domain for it.

**2d. Staging core service variables.** Set them as listed in deploy.md:
- `JARVIS_ENVIRONMENT=staging`
- `JARVIS_DATABASE_URL` (as a reference variable to `pgvector`)
- `JARVIS_ENCRYPTION_KEYS`. Generate one with `python -m jarvis_guardian.crypto generate`.
- `JARVIS_RP_ID` and `JARVIS_ALLOWED_ORIGINS`, both from the staging domain. They must be `https://`, or the service refuses to start.
- `FORWARDED_ALLOW_IPS`
- `JARVIS_BOOTSTRAP_TOKEN`, only until you've registered your first passkey. Then delete it. **Done** (2026-11-23): deleted after the owner registered a passkey; first-time setup is verified refused.

**2e. Production: deferred.** Don't create production services, its database, or `RAILWAY_PRODUCTION_TOKEN` yet. The steps for later are in deploy.md, under "Setting up production".

**2f. After you merge the Phase 0 PR:**
1. Staging deploys from `main` on its own.
2. Tell Claude Code it's done. It runs the post-deploy checks in deploy.md (`/health` 200, `/auth/me` 401, `/docs` 404) against staging. That's the last open Phase 0 definition-of-done item.
3. Optionally tag `v0.0.1` to mark the release. The Release workflow then stops at "Production is not set up yet" and deploys nothing.


## Done

### 3. Install Docker Desktop on this laptop (needed in Phase 0)
- Status: done (2026-11-21)
- Phase: 0 (issue #5 database via Docker Compose, and the phase gate smoke test).
- Gaurav installed Docker Desktop with the WSL 2 backend. Claude Code checked `docker --version` (29.9.3) on Windows and in WSL Ubuntu, and `docker compose version` (v5.7.0). Gaurav ran hello-world successfully.
