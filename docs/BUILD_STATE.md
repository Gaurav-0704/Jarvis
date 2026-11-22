# BUILD_STATE.md

Single source of truth for build progress. Claude Code updates this at every step change.

Last updated: 2026-11-21 (Phase 0 Step B: #3 done)
Current phase: 0
Next step: Phase 0 Step B, issue #4 (cloud core skeleton in `services/core`) on `phase-00/build`. Add `services/core` to mypy `files`, pytest `testpaths`, and the pip-audit inputs.

| Phase | Name | Status | Branch | Issues | PR | Gate | Owner actions pending |
|---|---|---|---|---|---|---|---|
| 0 | Foundation | in_progress | `phase-00/build` | #2-#14 | | | Branch protection deferred until public (OWNER_ACTIONS #1); Railway env var values when asked (project exists, linked locally) |
| 1 | App Shell | not_started | | | | | Expo account |
| 2 | Personal CEO | not_started | | | | | Anthropic Console API key (Max credits) |
| 3 | Google Integration | not_started | | | | | Google Cloud project + OAuth client |
| 4 | Laptop Worker | not_started | | | | | (WSL2 + Docker Desktop done in Phase 0) |
| 5 | Business CEO | not_started | | | | | |
| 6 | Guardian Monitor | not_started | | | | | |
| 7 | Self-Upgrade | not_started | | | | | Sentry + Langfuse accounts |
| 8 | Emergency Calls | not_started | | | | | Twilio + voice provider accounts |
| 9 | Native Apps | not_started | | | | | Apple Developer account |
| 10 | Federation | not_started | | | | | Second test instance |
| 11 | Public Release | not_started | | | | | License/README/privacy review |

## Notes
- 2026-11-21: First run complete. Starter docs committed on `phase-00/setup-docs`, PR https://github.com/Gaurav-0704/Jarvis/pull/1 (awaiting Gaurav's review/merge).
- 2026-11-21: PR #1 merged. Phase 0 Step A: milestone "Phase 0 - Foundation" (#1), labels `task` and `blocked`, issues #2-#14 (one per scope task, in brief order: #2 repo setup, #3 CI, #4 core skeleton, #5 database, #6 auth, #7 encryption, #8 audit log, #9 policy gate, #10 DLP, #11 kill switch, #12 security evals, #13 Railway, #14 docs).
- Branch strategy for Phase 0: a single branch `phase-00/build` with one commit (or more) per issue, opened as one phase PR. Chosen because the build prompt asks for one phase PR and the issues build on each other.
- Branch protection can't be enforced on the private repo; deferred to going public (docs/OWNER_ACTIONS.md #1).
- Local toolchain (2026-11-21): Python 3.13 and 3.14 via `py`, no 3.12 (CLAUDE.md requires 3.12+, so 3.13 is the target). Node 24. No `uv`. No Docker on Windows or in WSL Ubuntu, so OWNER_ACTIONS #3 asks for Docker Desktop. DB tests and the smoke test wait on it.
- Docker installed (OWNER_ACTIONS #3 done): Docker 29.9.3 and Compose v5.7.0 on Windows and in WSL. #5 and the smoke test are unblocked.
- #2 done: layout dirs with README stubs, `.editorconfig`, CODEOWNERS covering all protected paths, `tests/repo/test_repo_layout.py` (27 passing). The MIT LICENSE was already in the initial commit.
- #3 done (906dabf): CI green, https://github.com/Gaurav-0704/Jarvis/actions/runs/44986708647. Jobs: Python (ruff, mypy strict, pytest), TypeScript (skips until Phase 1), gitleaks (checksum-pinned binary), dependency audit, security evals (notice until #12). Tooling is locked in `infra/requirements/{dev,audit}.txt`; shared config is in root `pyproject.toml`. Deviations: Dependabot npm deferred to Phase 1, and pip-audit fails on any vuln since it reports no severity. 34 tests passing.
- Local tool runs on Windows: use the `py -3.13` venv. Run gitleaks and actionlint through Docker with `MSYS_NO_PATHCONV=1` (otherwise Git Bash rewrites container paths).
