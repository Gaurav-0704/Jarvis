# OWNER_ACTIONS.md

Steps only Gaurav can do (his accounts, keys, approvals, paid services). Claude Code adds items here and continues with work that doesn't depend on them.

Status values: `pending`, `deferred`, `done`.

## Open

None (2026-12-08).

## Done

### 1. Branch protection on `main` (going-public step 14)
- Status: **done** (2026-12-08). Ruleset "main" is active; the required status check is `CI result`, which fails if any CI job failed or was cancelled.
- Phase: 0 (issue #2). Steps: `docs/self-hosting/going-public.md` **step 14**.
- Why it was deferred: GitHub didn't enforce branch protection or rulesets on the private repo under the current plan. It does now.
- Interim controls until then: `.claude/settings.json` blocks `git push origin main`, force-push and `gh pr merge` for Claude Code. All changes go through PRs that Gaurav merges.
- Gaurav is the only collaborator and PRs are opened under his account. GitHub doesn't let you approve your own PR, so an approval requirement would block every merge: use **0** required approvals and Code Owners review off.
- The ruleset requires `CI result` only; it aggregates the jobs below. Current job names in `.github/workflows/ci.yml` (2026-12-08):
  - `Changed areas`
  - `Python (ruff, mypy, pytest)`
  - `Smoke test (core + fake model)`
  - `Core image (build, run, probe)`
  - `TypeScript (eslint, tsc, jest)`
  - `Secret scan (gitleaks)`
  - `Migrations on main unchanged`
  - `Dependency audit (pip-audit, npm audit)`
  - `Security evals`
  - `CI result` (fails if any job above failed or was cancelled)

  Some jobs are skipped when a change can't affect them (for example docs-only PRs); GitHub counts a job skipped by its condition as passing. If a check name doesn't show on a recent PR's checks, use the names the PR shows.
- Turn on Code Owners review (and 1 required approval) only if a second maintainer joins.
- Alternative: tell Claude Code to apply the same settings with `gh api`.

### 13. GitHub security features on the public repo (going-public step 15)
- Status: **done** (2026-12-08). Secret scanning and push protection are on (checked with the GitHub API). The owner turned on Dependabot alerts and private vulnerability reporting.
- Steps: `docs/self-hosting/going-public.md` step 15: private vulnerability reporting, secret scanning with push protection, Dependabot alerts.
- Step 16 (GitHub Pages for the privacy policy) is **skipped** (owner, 2026-12-08): the policy stays in the repository (ADR 0044).

### 12. One-sitting setup for the parallel tracks (2026-12-05)
- Status: **done** (closed 2026-12-08). Everything in the one-sitting list is done, deferred or no longer needed:
  - Google Cloud and OAuth: done (2026-12-05). Claude app at sign-in and power settings: done (2026-12-05).
  - Apple Developer and Google Play: **not planned** (owner decisions 2026-12-06 and 2026-12-08: the app is not published).
  - Twilio voice number: **not needed** (Phase 8 is push-only; Twilio calls are built but off by default, owner decision 2026-12-06).
  - Phase 4 items (Tailscale, Device Encryption, offline backup key): part of the laptop setup at the Phase 4 gate: **done** (owner confirmed 2026-12-08).
- Apple Developer enrollment and Google Play Console: **deferred** (owner decision 2026-12-05) until after months of personal use; Phase 9 builds store-ready, nothing is submitted.
- Google Cloud project `Jarvis`, Gmail API enabled, consent screen in Testing with the owner as test user, OAuth client "Jarvis staging" (Web application) with no redirect URI yet (Phase 3 slice 3 gives the URI). Client ID and secret go only into the password manager and later Railway; Claude checks variable names only.
- While the Google app is in Testing, refresh tokens last 7 days: reconnect Google weekly (owner accepted 2026-12-05).
- Twilio account: **done** (2026-12-05). Voice number: **deferred** (Twilio requires a paid upgrade; owner skipped 2026-12-05). Needed only for the live call test at the Phase 8 gate, with the cost stated first.
- Google Cloud project, Gmail API, consent screen (Testing, owner as test user), OAuth client, redirect URI and the 3 `JARVIS_GOOGLE_*` variables on staging: **done** (2026-12-05); live connect/sync/disconnect/reconnect and the iPhone card check passed.
- Claude app at sign-in, sleep Never and lid Do nothing when plugged in: **done** (2026-12-05).
- Claude desktop app opens at Windows sign-in; laptop never sleeps when plugged in; closing the lid does nothing when plugged in (hourly resume task and laptop host, Phase 4 D6).
- Phase 4 (decisions 2026-12-05): Tailscale on the laptop and the phone (D1); Windows Device Encryption on (D5); the backup key stored offline in the password manager (D4). Exact steps come with the Phase 4 slice that needs them.

### 9. Name-hash key for staging, before merging the Phase 2 PR (#65)
- Status: **done** (by evidence, 2026-12-08). Staging and production refuse to start without `JARVIS_NAME_HASH_KEYS` (`services/core/src/jarvis_core/settings.py`), and staging has run every phase since Phase 2. The owner confirmed (2026-12-08) that a copy of the keyring is kept outside Railway (step 3).
- Why: field-level encryption (ADR 0009) adds a second keyring, used for people-card name hashes. From the Phase 2 merge on, staging refuses to start without it, and migration 0013 needs it to encrypt existing rows.
- Steps:
  1. Run `python -m jarvis_guardian.crypto generate`. It prints the key to your terminal only.
  2. On Railway staging (service `faithful-truth`), add `JARVIS_NAME_HASH_KEYS=n1:<that key>`. It must be a **different** key from `JARVIS_ENCRYPTION_KEYS`.
  3. Keep both keyrings somewhere outside Railway too (for example your password manager). Without `JARVIS_ENCRYPTION_KEYS`, the encrypted text can't be recovered.
- Claude Code checks the variable name (never the value) before the gate.

### 10. Run the verifier eval on staging (Phase 2, #62): after merge, before `v0.2.0`
- Status: **done** (2026-11-30). The verifier eval passed for both models; results are in `docs/phases/phase-02.md` (Results).

Phase 2 closes only when this has run and its results are recorded. It spends real money: at most **$2.25** (worst case; the real cost is usually a fraction of it).
1. Wait until staging has deployed the merged `main`. Since #378 the eval shows only with `JARVIS_DEVELOPER_TOOLS=true` on staging: set it in Railway for the run, and remove it afterwards.
2. Make sure at least $2.25 of today's model budget is left: check Settings → Model spend. The run refuses to start otherwise.
3. In the app, go to Settings → Verifier eval → **Run verifier eval**, and confirm the passkey check.
4. After about 5 minutes, tap **Refresh**. The report shows, for each verifier model: the catch rate, the false-alarm rate, each error type, and the cost.
5. Tell Claude Code the run finished. It reads the report through the API with your session and records it in `docs/phases/phase-02.md` (Results).

**Pass criteria** (your decision, 2026-11-25), per model, on a complete run with no failed calls: at least 17 of the 20 seeded claims caught, at least 3 of 4 in each error type, and at most 2 false alarms on the 15 correct claims. The run judges 30 fixtures holding 35 claims. If a model misses any of these, `v0.2.0` waits for your decision: change a model, tune the prompt (a follow-up issue), or accept it with a reason.

### 11. Session binding and the audit log on staging (Phase 3, #17 and #18): after merging the `phase-03/slice-2b-session-audit` PR
- Status: **done** (2026-12-04).
  - Steps 0 to 2 done 2026-12-02.
  - Step 3 deployed 2026-12-02T19:37:31Z (deployment `34a7a8c6`, commit `a473e15`).
  - Checked read-only 2026-12-04: volume `faithful-truth-volume` at `/data`; pid 1 `uvicorn` as uid 10001 with `NoNewPrivs` 1; `/data/audit` 0700 owned by 10001; `checkpoints.jsonl` with 17 checkpoints; 0 `audit.verify.failed` entries. Step 3 variables `RAILWAY_RUN_UID` and `JARVIS_AUDIT_CHECKPOINT_PATH` are set (names only here).
  - The steps below are kept for reference and for rotation.
- Merging is safe on its own: nothing below has to happen first, and staging keeps working at every step. Do the steps **in this order**. Variable names only are listed here; never paste a value into an issue, a PR or a chat.

**Step 0 (automatic at the merge deploy): sign in again.** Sessions from before #17 have no key bound, so every device is signed out once. Sign in with your passkey on the iPhone and the laptop.
- Enforced from the merge: every request needs a proof from the key the session is bound to (ADR 0016); a session idle 48 hours ends. Check on the iPhone: sign in, use Chat and Settings, sign out, sign in again.
- Audit log from the merge, before the steps below: unchanged (plain SHA-256 entries, the app on the owner database role, no checkpoints). A new hourly job already verifies every chain and alerts on a break.

**Step 1: audit key.**
1. On your own machine run `python -m jarvis_guardian.crypto generate`. It prints a key to your terminal only.
2. Railway staging → `faithful-truth` → Variables: add `JARVIS_AUDIT_KEYS` = `a1:<that key>`. A different key from the other keyrings. Keep a copy outside Railway (password manager): without it the keyed entries can't be verified.
3. Deploy.
- Enforced after: every new audit entry is HMAC-keyed, and the first verification run (at startup) keys every owner's chain and records where the keyed part starts. An entry anyone adds without the key fails verification, and a rewrite of the chain is caught. Not yet: cutting off the newest entries (needs step 3).
- Rotating this key later: put the new key **first** and keep every old `kid:key` after it (`a2:<new>,a1:<old>`). Removing an old id makes the entries and checkpoints signed with it fail verification.

**Step 2: the app's least-privilege database role.**
1. Open a SQL prompt on the staging database as its owner (`railway connect pgvector` with environment `staging`, or the Railway database tab).
2. Check the role exists: `SELECT rolname FROM pg_roles WHERE rolname = 'jarvis_app';`. Migration 0025 creates it. If no row: `CREATE ROLE jarvis_app NOLOGIN;` then redeploy once so the migration step grants its privileges.
3. Let it log in and set its password without it landing in your shell history: `ALTER ROLE jarvis_app LOGIN;` then `\password jarvis_app`. Generate the password with `python -c "import secrets; print(secrets.token_urlsafe(32))"` (URL-safe, so it needs no escaping).
4. On `faithful-truth` → Variables, make **both** changes, then deploy **once** (stage both before deploying):
   - add `JARVIS_MIGRATION_DATABASE_URL` = the current value of `JARVIS_DATABASE_URL` (the owner role; Railway reference variables as in `docs/deploy.md`);
   - change `JARVIS_DATABASE_URL` to the same URL with user `jarvis_app` and the new password.
   If only the first change deploys, the app refuses to start (it would be running as the owner role with the check on) and the old deployment keeps serving: finish the second change and deploy again.
- Enforced after: migrations run as the owner; the app runs as `jarvis_app`, which can only SELECT and INSERT on `audit_log` and `audit_checkpoints` and owns nothing, so it can't disable their triggers, delete, update, truncate or drop them. The app refuses to start if its role is a superuser, owns an audit table or may change one.

**Step 3: checkpoints outside Postgres (needs step 1).**
1. Railway plan: volumes are available on the Hobby plan (5 GB by default) and above. Railway notes a short downtime on every deploy of a service with a volume, even with a health check.
2. On `faithful-truth`: add a volume mounted at `/data`.
3. Variables: add `RAILWAY_RUN_UID` = `0` (Railway mounts volumes as root; the image's entrypoint then gives `/data/audit` to the app user and drops to it, ADR 0015) and `JARVIS_AUDIT_CHECKPOINT_PATH` = `/data/audit/checkpoints.jsonl`. Optional: `JARVIS_AUDIT_CHECKPOINT_MINUTES` (default 60).
4. Deploy. After about an hour, `railway ssh -e staging -s faithful-truth` then `ls -l /data/audit` should show the file, owned by uid 10001.
- Enforced after: each owner's chain head is checkpointed with a signature outside Postgres, at most hourly. Cutting entries back past the latest checkpoint, recomputing the chain even with the real key, and deleting or rolling back the checkpoint file are detected, written to the audit log and pushed to you ("Activity log check failed"), at most once a day. Entries newer than the latest checkpoint (up to an hour's worth) can still be removed without being detected.

Tell Claude Code when each step is done; it checks variable names (never values) and records the result.

### 2. Railway setup: staging only (Phase 0, issue #13)
- Status: **done for staging** (2026-11-22); production **deferred** (no date). Production is **deferred**. **Staging only, to save cost** (owner decision, 2026-11-22).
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

### 3. Install Docker Desktop on this laptop (needed in Phase 0)
- Status: done (2026-11-21)
- Phase: 0 (issue #5 database via Docker Compose, and the phase gate smoke test).
- Gaurav installed Docker Desktop with the WSL 2 backend. Claude Code checked `docker --version` (29.9.3) on Windows and in WSL Ubuntu, and `docker compose version` (v5.7.0). Gaurav ran hello-world successfully.
