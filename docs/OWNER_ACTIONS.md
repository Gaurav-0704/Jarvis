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

### 2. Railway environment variable values (Phase 0, issue #13)
- Status: pending (requested when the core service is ready to deploy)
- The Railway project already exists (named "Jarvis") and is linked locally. Nothing to create.
- Claude Code will list the exact variable names in `docs/deploy.md`. Enter the values in the Railway dashboard yourself, never in chat or code.

### 3. Install Docker Desktop on this laptop (needed in Phase 0)
- Status: pending
- Phase: 0 (issue #5 database via Docker Compose, and the phase gate smoke test). It was planned for Phase 4, but Phase 0 needs it now.
- Found on 2026-11-21: Docker isn't installed on Windows or in the WSL Ubuntu distro.
- Steps:
  1. Download Docker Desktop for Windows from docker.com and install it with the **WSL 2 backend** option.
  2. In Docker Desktop **Settings → Resources → WSL integration**, turn on integration for **Ubuntu**.
  3. Open a new terminal and confirm with `docker --version` and `docker compose version`.
- Until this is done, Claude Code builds and unit-tests everything that doesn't need a running Postgres. Database tests and the smoke test wait.
