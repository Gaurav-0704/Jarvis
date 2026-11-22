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

### 2. Railway setup for staging and production (Phase 0, issue #13)
- Status: pending. Ready now. Step 2a must happen **before** you merge the Phase 0 PR.
- The project "Jarvis" exists with one `production` environment and one `Jarvis` service, linked to the repo. More than variable values is needed: a staging environment and two Postgres services were not set up yet. Claude Code didn't create them, because each one adds an always-on resource (and cost) to your account.
- Names and formats for every variable are in [deploy.md](deploy.md). Enter the values in the Railway dashboard yourself. Never put them in chat or code.

**2a. Stop production deploying from `main` (do this first).**
1. In Railway, open project **Jarvis**, switch to the **production** environment, then open service **Jarvis**, then **Settings → Source**.
2. Disconnect the branch trigger (or disable automatic deploys), so pushes to `main` don't deploy production. Production then deploys only through `release.yml` on a `v*` tag.

**2b. Create the staging environment.**
1. Go to **Environments → New environment** and name it `staging` (an empty environment, or a duplicate of production).
2. In staging, open service **Jarvis**, then **Settings → Source**. Connect the repo `Gaurav-0704/Jarvis` on branch `main` with automatic deploys **on**.
3. Generate a Railway domain for the service (**Settings → Networking → Generate domain**). Note the domain for `JARVIS_RP_ID` and `JARVIS_ALLOWED_ORIGINS`.

**2c. Add Postgres with pgvector, once in each environment.**
1. Go to **New → Docker Image → `pgvector/pgvector:pg17`** and name the service `pgvector`.
2. Add a volume mounted at `/var/lib/postgresql/data`.
3. Set the pgvector variables from deploy.md. Don't generate a public domain for it.

**2d. Core service variables, per environment.** Set them as listed in deploy.md:
- `JARVIS_ENVIRONMENT`
- `JARVIS_DATABASE_URL` (as a reference variable)
- `JARVIS_ENCRYPTION_KEYS`, with a different key for each environment. Generate one with `python -m jarvis_guardian.crypto generate`.
- `JARVIS_RP_ID`
- `JARVIS_ALLOWED_ORIGINS`
- `FORWARDED_ALLOW_IPS`
- `JARVIS_BOOTSTRAP_TOKEN`, only until you've registered your first passkey. Then delete it.

**2e. Production deploy token.**
1. Railway: **Project Settings → Tokens → New project token**, scoped to **production**.
2. GitHub: **repo Settings → Secrets and variables → Actions → New repository secret**. Name it `RAILWAY_PRODUCTION_TOKEN`.

**2f. After you merge the Phase 0 PR:**
1. Staging deploys on its own.
2. Tell Claude Code it's done. It will run the post-deploy checks in deploy.md: `/health` 200, `/auth/me` 401, `/docs` 404. This is the last open Phase 0 definition-of-done item.
3. Then tag `v0.0.1` to deploy production.


## Done

### 3. Install Docker Desktop on this laptop (needed in Phase 0)
- Status: done (2026-11-21)
- Phase: 0 (issue #5 database via Docker Compose, and the phase gate smoke test).
- Gaurav installed Docker Desktop with the WSL 2 backend. Claude Code checked `docker --version` (29.9.3) on Windows and in WSL Ubuntu, and `docker compose version` (v5.7.0). Gaurav ran hello-world successfully.
