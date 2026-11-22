# OWNER_ACTIONS.md

Steps only Gaurav can do (his accounts, keys, approvals, paid services). Claude Code adds items here and continues with work that doesn't depend on them.

Status values: `pending`, `deferred`, `done`.

## Open

### 1. Branch protection on `main` (deferred until the repo is public)
- Status: deferred
- Phase: 0 (issue #2)
- Why deferred: GitHub doesn't enforce branch protection or rulesets on private repos under the current plan.
- Interim controls: `.claude/settings.json` blocks `git push origin main`, force-push and `gh pr merge` for Claude Code. All changes go through PRs that Gaurav merges.
- When the repo goes public, do this in **Settings → Branches → Add branch ruleset** (or classic protection rule) for `main`:
  1. Require a pull request before merging, with 1 approval.
  2. Require review from Code Owners (enforces CODEOWNERS on protected paths).
  3. Require status checks to pass: the CI jobs from issue #3 (lint, type check, tests, gitleaks, dependency audit, security evals).
  4. Require branches to be up to date before merging.
  5. Block force pushes and deletions.
  6. Do not allow bypass, including for administrators.
- Alternative: tell Claude Code to apply the same settings with `gh api` once the repo is public.

### 2. Railway project and environment variables (Phase 0, issue #13)
- Status: pending (requested when the core service is ready to deploy)
- Claude Code will list the exact variable names in `docs/deploy.md`. Enter the values in the Railway dashboard yourself, never in chat or code.
