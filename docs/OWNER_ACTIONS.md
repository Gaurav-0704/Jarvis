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
- `JARVIS_BOOTSTRAP_TOKEN`, only until you've registered your first passkey. Then delete it.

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
