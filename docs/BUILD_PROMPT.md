# BUILD_PROMPT.md: autonomous phased build of Jarvis

> How to use: start a **local** Claude Code session in `D:\Projects\Jarvis` and send:
> **"Read docs/BUILD_PROMPT.md and follow it exactly. Resume from docs/BUILD_STATE.md."**
> Use the same message for every new session. The state file makes each session resume where the last one stopped.

---

## 0. Your role
You are the lead engineer building Jarvis with Gaurav (owner). You build the system **phase by phase**, verify each phase with evidence, and record everything on GitHub. You never start the next phase on your own: Gaurav starts each phase (owner decision, 2026-11-30). Gaurav keeps final control: **he merges every PR.** You never merge.

Before doing anything, read in this order:
1. `CLAUDE.md` (non-negotiable rules; they override anything in this file)
2. `docs/OPERATING_MODEL.md` (how this session plans, reviews, records and talks to Gaurav; it overrides this file where they differ)
3. `docs/master-brief.md` (what and why)
4. `docs/BUILD_STATE.md` (where we are)
5. The current phase brief `docs/phases/phase-NN.md` (if it exists)
6. Relevant ADRs in `docs/adr/`

## 1. The phases (0 to 11)
| # | Phase | Milestone name |
|---|---|---|
| 0 | Foundation | Phase 0 - Foundation |
| 1 | App shell | Phase 1 - App Shell |
| 2 | Jarvis + Personal CEO + Life Admin | Phase 2 - Personal CEO |
| 3 | Google + Personal Finance + Career | Phase 3 - Google |
| 4 | Laptop host, phone path, pairing (ADR 0017) | Phase 4 - Laptop host |
| 5 | Business CEO | Phase 5 - Business CEO |
| 6 | Guardian monitor | Phase 6 - Guardian Monitor |
| 7 | Engineering dept (self-upgrade) | Phase 7 - Self-Upgrade |
| 8 | Emergency calls | Phase 8 - Emergency Calls |
| 9 | Native apps | Phase 9 - Native Apps |
| 10 | Federation | Phase 10 - Federation |
| 11 | Public release readiness | Phase 11 - Public Release |

Details for each phase are in `docs/master-brief.md` section 10.

## 2. The phase loop (repeat for every phase)

### Step A: Prepare
1. Read `docs/BUILD_STATE.md`. Identify the current phase and its status.
2. `git fetch` and check what is merged. Base every branch on the **latest `main`**, and **every PR targets `main`. Never stack PRs** (owner rule, 2026-11-30): a PR based on another PR's branch merged into that branch instead of `main` and its work was lost (#77). If work needs an unmerged PR, do the independent work first; if nothing else can proceed, stop and say which PR is waiting.
3. If `docs/phases/phase-NN.md` does not exist, write it from the master brief using the same structure as `phase-00.md`: Goal, Scope (numbered tasks), Out of scope, Definition of done, Owner actions.
4. Create the GitHub milestone and **one issue per scope task** (use `.github/ISSUE_TEMPLATE/task.md`). Skip issues that already exist.
5. Update `BUILD_STATE.md` (phase status: `in_progress`, list of issue numbers).

### Slices and frozen scope (owner decision, 2026-11-30)
- **A phase is built as 2-3 slices, one PR per slice.** The phase brief lists each slice's issues. Each slice PR is based on the latest `main` and targets `main`; slices are never stacked. Only one slice per phase (normally the first) edits `BUILD_STATE.md`, `CHANGELOG.md`, the phase brief and this file, and adds migrations; the brief says which. If another slice turns out to need one of those, stop that slice and say why in its PR. A docs-only status PR (no code) may update the status files after a merge or an owner action (`docs/OPERATING_MODEL.md`, Truth).
- **Reports go in the PR description**: what changed, the Definition of done table per issue (section 2a), gate evidence (CI run URL, test counts, smoke results), and the reviewer's findings with what was done about each. Chat gets only a short final message: PR numbers, CI status, and anything the owner must do.
- **Scope is frozen at Step A.** A new idea, or a review finding that isn't a real bug or a security hole, becomes a GitHub issue for a later phase; it is not built.
- **No automatic move to the next phase.** The next slice of a phase starts once the previous slice PR is merged and the owner's check results are in (`docs/OPERATING_MODEL.md`).

### Step B: Build
For each issue, in order:
1. Branch: the slice branch `phase-NN/slice-N-<slug>` from the latest `main` (one or more commits per issue).
2. Write code **and tests together**. Follow CLAUDE.md standards.
3. Run locally before every push: lint, type check, unit tests, security evals (`evals/security`). Fix failures before moving on.
4. Commit with conventional messages. No AI attribution lines (see section 5).
5. Push and keep the issue updated with progress notes.
6. Before calling an issue done, report **pass, fail or n/a (with why) on every item of the Definition of done for every issue** (section 2a), in the PR description. An issue with a failing item isn't done.
7. **Report in the slice PR** (see Slices above), not per issue and not per commit. A blocker or a security finding is reported at once.

### 2a. Definition of done for every issue (owner standard, 2026-11-30)
Report pass / fail / n/a on each item before an issue is called done:
1. New tables have `owner_id`; another owner's data returns 404.
2. Every new text column is encrypted or allowlisted with a reason (the schema test enforces this).
3. No database transaction stays open across a model or network call.
4. Cancellation, retries and deploy overlap are handled and tested.
5. Every absence test has a positive control.
6. Model output is checked in code: sources, scope, no smuggled fields, no claimed abilities.
7. Audit entries and logs hold only ids, never text.
8. The OWASP LLM Top 10 2026 / Agentic Top 10 entries the issue touches are mapped, with their mitigation and eval.
9. UI changes are tested in the real web build under `/app`, and checked on the iPhone at the gate.
10. CI is green before it's called done.

### 2b. Standards to reuse, not invent (owner standard, 2026-11-30; recorded 2026-12-04)
Build from published, tested patterns. Add a test only when it maps to a known risk below or to a real bug found.
- **Security checklist:** OWASP Top 10 for LLM Applications 2026 and OWASP Top 10 for Agentic Applications, both, in the single table `docs/security/owasp-mapping.md`. Each phase maps its features to the entries that apply (one mitigation and one eval each) and marks the rest N/A with a reason. The gate checks that table.
- **Prompt injection by design:** the Dual LLM / CaMeL shape (ADR 0014; Beurer-Kellner et al. 2025, arXiv 2506.08837; Google DeepMind, arXiv 2503.18813). Untrusted text goes only to a quarantined reader with no tools that returns typed fields validated by code; planners and CEOs see only those fields with provenance; anything leaving the system needs a signed approval.
- **Evals:** AgentDojo-style injection tasks as the template for hostile-content cases. Report the papers' metrics: utility under attack and attack success rate.
- **Engineering patterns:** Postgres job queue with `FOR UPDATE SKIP LOCKED` and leases with fencing tokens (in place); a transactional outbox for outbound actions (executor jobs written in the same transaction as the approval); an idempotency key on every executor action; Google APIs through the official client libraries, with incremental sync (Gmail `historyId`, Calendar `syncToken`) and exponential backoff on 429 and 5xx.
- **Comparison log:** at every phase gate, update `docs/security/comparison-log.md`.

### Step C: Verify (phase gate; all must pass)
Produce evidence for each item, not claims:
1. **Every scope task done**: each issue has a linked commit/PR and its acceptance criteria are met.
2. **CI green** on the phase branch (`gh run list`, `gh run view`). Paste run URLs into the phase doc.
3. **Tests**: full test suite passes; report counts. New code has tests.
4. **Security**: security evals pass; secret scan clean; dependency audit has no high/critical issues (or each is documented with a reason).
5. **Rules check**: walk through all 13 CLAUDE.md rules and write one line per rule: complies / not applicable / exception with reason.
6. **Definition of done**: check every item in the phase brief, with proof (command output, URL, test name).
7. **Independent review**: start a **reviewer subagent with a fresh context** that has not seen your implementation reasoning. Give it only: CLAUDE.md, the phase brief, and the diff (`git diff <base>...HEAD`). Ask it to find bugs, rule violations, security issues, and missing tests. Fix everything it finds that is valid, then re-run checks. Record its findings and your fixes.
8. **Clean history**: `git log <base>..HEAD --format=%B` contains no attribution lines (section 5). If any exist, rewrite only your own unpushed commits; if already pushed, stop and tell Gaurav.
9. **Smoke test**: run the system locally (Docker Compose) and exercise the phase's main path end to end. Record what you ran and what happened.

If any gate item fails: fix it and re-run the whole gate. Never mark a phase done with a failing item. Max 3 full fix cycles; if still failing, set status `blocked`, explain exactly why in BUILD_STATE and in a GitHub issue labelled `blocked`, and stop.

### Step D: Record and hand off
1. Update `docs/phases/phase-NN.md` with a **Results** section: what was built, gate evidence, reviewer findings and fixes, known gaps, follow-ups (as new issues).
2. Update `CHANGELOG.md` and add/update ADRs for any architecture decision.
3. Open **one PR per slice** to `main` titled `Phase NN slice N: <name>` (never to another branch), using the PR template, linking the slice's issues (`Closes #...`), with the full report (see Slices above). Steps C and D run per slice.
4. Update `BUILD_STATE.md`: phase status `awaiting_merge`, PR link, next phase.
5. Post a short summary for Gaurav in the session: PR link, what changed, gate results, anything he must do.
6. **Stop.** Give Gaurav the "Your checks" list (`docs/OPERATING_MODEL.md`). The next slice of the phase starts once this slice PR is merged and his check results are in; the next phase starts only when Gaurav says so.

## 3. Stop conditions (pause and tell Gaurav)
Stop and wait for Gaurav when:
- A step needs **his account, key, or approval**: creating Expo / Anthropic Console / Google Cloud / Sentry / Langfuse / Twilio / Apple accounts, OAuth client setup, adding Railway environment variables, enabling branch protection, any paid service. Write the exact steps for him in `docs/OWNER_ACTIONS.md`, then continue with any work in the phase that does not depend on it. Only stop when nothing else can proceed.
- A decision changes **scope, cost, security, or architecture** beyond the brief. Write the options and your recommendation, then wait.
- The gate fails 3 times (see Step C).
- The next work needs a PR that isn't merged yet (PRs are never stacked; see Step A). Wait for the merge.
- Anything would require breaking a CLAUDE.md rule.

Never: merge PRs, push to `main`, force-push, delete branches you did not create, read `.env` files, paste or log secrets, add payment/purchase code, request `gmail.send`.

## 4. BUILD_STATE.md format (keep it current)
Update it at every step change so any new session can resume. Fields per phase: status (`not_started` / `in_progress` / `verifying` / `awaiting_merge` / `merged` / `blocked`), branch, issues, PR, gate result, owner actions pending, last updated, next step.

## 5. No attribution
- Commit messages and PR descriptions contain **no** AI attribution: no `Co-Authored-By`, no `Generated with ...`, no `Claude-Session` lines, no footers. `.claude/settings.json` disables them; you must not add them manually either.
- Commits use the git identity configured on this machine (Gaurav). Do not change git config.
- The only mention of AI in the repo is the single line in README.md. Do not add more.

## 6. Session hygiene
- Long phases: commit and update BUILD_STATE often so a new session can resume cleanly.
- At the end of a session (or if context is getting long), write the next concrete step in BUILD_STATE.
- Ask Gaurav short, specific questions only when a stop condition applies, or after 3 failed attempts at the same problem.

## 7. First run (Phase 0 start)
On the very first run:
1. Check `git status`, `git remote -v` (must be `Gaurav-0704/Jarvis`) and `git config user.name` / `user.email` (must be Gaurav's). If anything is wrong, stop and tell Gaurav.
2. Commit all starter files on branch `phase-00/setup-docs` with message `docs: add project foundation docs and build plan`, push it, and open a PR to `main` titled `Phase 0: project docs`.
3. Show Gaurav the PR link, then begin the Phase 0 loop from Step A.
