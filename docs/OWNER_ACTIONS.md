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


## Done

### 3. Install Docker Desktop on this laptop (needed in Phase 0)
- Status: done (2026-11-21)
- Phase: 0 (issue #5 database via Docker Compose, and the phase gate smoke test).
- Gaurav installed Docker Desktop with the WSL 2 backend. Claude Code checked `docker --version` (29.9.3) on Windows and in WSL Ubuntu, and `docker compose version` (v5.7.0). Gaurav ran hello-world successfully.
