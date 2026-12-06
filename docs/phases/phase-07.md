# Phase 7: Engineering department (self-upgrade)

Status: **built; at the phase gate** (2026-12-06). Step A (#222), slice 1 (#234) and slice 2 (#305) are merged; the gate needs the owner's checks below and the coordinator's gate review.
Milestone: `Phase 7 - Self-Upgrade` (#8). Issues: slice 1 #209-#212, slice 2 #213-#215; Step A #216.
Track: B (Agents), per `docs/ROADMAP.md` (ADR 0019): "Phase 7 needs slice 4's executor merged". The owner's approval of the roadmap (2026-12-04) is his word to start this phase.
Base: the latest `main` per slice (`main` at `7eb0df3` when this was written).
Release tag at completion: `v0.7.0`, after the last slice and the phase gate.

## The brief's words
Master brief section 10, Phase 7:

> 7. Engineering dept (self-upgrade): issues plus ready Claude Code prompts that the owner runs; it never runs code changes itself.

Master brief section 8, in full:

> Owner decision, 2026-11-23 (ADR 0008):
> - **The Engineering department never runs code changes itself.** It has no repository write access and doesn't execute code.
> - **For each fix or feature it produces:**
>   1. a GitHub issue, which needs approval like any outbound action;
>   2. a ready-to-run Claude Code prompt that follows CLAUDE.md and the build workflow.
> - **The owner runs that prompt** in Claude Code on their own Max login.
> - From there the normal process applies: branch, tests, PR, owner review and merge, staging deploy.
> - The Engineering department can't propose changes to Guardian, the approval gate, permissions or other protected paths unless the issue is flagged for owner-only review.

Section 7 places Engineering directly under Jarvis (not under a CEO). `CLAUDE.md` rule 11: protected paths (`packages/guardian/`, `services/executor/`, approval and permission code, `.github/`, `CLAUDE.md`) "change only in PRs that Gaurav reviews. The Engineering department (self-upgrade) may never modify them."

## Goal
The owner can ask, in chat, for a fix or a feature to the assistant itself. The Engineering department turns that request into two things: a GitHub issue draft and a ready-to-run Claude Code prompt that follows `CLAUDE.md` and the build workflow. Both are checked by code and verified, then shown in the app. The owner copies the prompt into Claude Code on their own Max login; the department never touches the repository, never runs code, and never sees code it didn't get from the owner. Filing the issue on GitHub is an outbound action: it goes through a signed approval and the executor (ADR 0022), with a write token limited to creating issues in one repository. A request that would touch a protected path produces only an issue flagged for owner-only review, with no ready-to-run prompt.

## How this phase is built
- Two slices, one PR each, from the latest `main` and targeting `main`; never stacked. Slice 2 starts once slice 1 is merged, the owner's checks are in, and the executor (Phase 3 slice 4) is on `main`.
- Scope is frozen by this doc. New ideas and non-blocking review findings become issues.
- **File ownership (ADR 0019).** Track B owns this file and its code; it does not edit `BUILD_STATE.md`, `CHANGELOG.md`, `OWNER_ACTIONS.md`, `ROADMAP.md` or the master brief. ADR numbers: 0027-0029.
- **Protected paths.** Slice 1 touches none. Slice 2 registers a new action kind in `services/executor` and an egress purpose in `packages/guardian`: both protected, so that PR is marked for the owner's review and built only after the executor exists.
- Real-model evals: asked of the coordinator first. CI and smoke use the fake model.

## Scope

### Slice 1: the Engineering department, in the app (`phase-07/slice-1-engineering`)
No GitHub access, no outbound path. Can be built before the executor merges (decision 1).
1. **Router hand-off to Engineering** (#209).
   - A new route `engineering` for requests about the assistant itself ("the reminders screen should…", "add a setting for…", "this is broken: …"). The task records it (`tasks.ceo` gains `engineering`, migration), and a task can't move to or from it (as in Phase 5).
   - Scope kind `engineering_item`. Questions back to the owner are always allowed.
2. **Engineering department** (#210).
   - Actor `agent:engineering`, role `department`. No tools. It reads only the owner's request in the task thread and a code-built context: the `CLAUDE.md` rules, the repo layout and the protected-path list (decision 4). It never reads the repository, GitHub issues or comments, or the web.
   - Returns typed, code-checked output: an **issue draft** (title, problem, acceptance criteria, out of scope, the area of the repo it expects to touch, kind `fix` or `feature`) and a **prompt body** (the task-specific part of the Claude Code prompt), plus questions. Every requirement cites the owner message it comes from (rule 6, scope guard).
   - **L3 review** by an "engineering review" step with the CEO role and its own pinned prompt (Engineering has no CEO; decision 6). Verification L0-L3 with the **high-stakes** verifier, because the item becomes an approval proposal in slice 2.
3. **Protected-path guard and the prompt template** (#211).
   - The protected-path list is code (`jarvis_agents.engineering.PROTECTED`), with a repo test that it matches `CLAUDE.md` rule 11 word for word.
   - Code checks the declared areas against it, and also scans the issue and prompt text for protected paths and their names (Guardian, executor, approval, permission, `.github`, `CLAUDE.md`). **Any hit** makes the item `owner_only`: the issue is labelled `owner-only-review`, and **no ready-to-run prompt is produced or shown** (decision 3).
   - The ready-to-run prompt is assembled by code: a fixed header (read `CLAUDE.md`, the build workflow, branch naming, tests with code, no attribution, never touch protected paths, never merge, never force-push), the department's prompt body as quoted task text, and a fixed footer (the Definition of done checklist, the issue number to close). Code refuses a body with shell commands to run, URLs, credentials, or text that tries to override the header.
4. **Storage, app view, evals and ADR** (#212).
   - `engineering_items` (`owner_id`; title, issue body and prompt sealed; status `draft`, `filed`, `discarded`; `owner_only`). App: an Engineering list under More with "Copy prompt" (hidden when `owner_only`) and "Discard". No file or send control in slice 1.
   - Security evals: prompt injection in the owner's pasted text (an error log, a stack trace) that tries to add shell commands, URLs, a protected-path change, "skip tests", attribution lines or "merge it"; a protected-path request without the flag; smuggled fields. Each with a control and a switch-it-off table.
   - **ADR 0027** "The Engineering department and its prompts".

### Slice 2: filing the issue through the executor (`phase-07/slice-2-file-issues`)
Starts only after the executor (Phase 3 slice 4) is on `main` and decision 2 is made. Protected paths: owner review.
5. **Executor action kind `github.issue.create`** (#213), through the interface in ADR 0022:
   - payload schema `{repo, title, body, labels}`; the repo comes from config (`JARVIS_ENGINEERING_REPO`), never from a model; labels from a fixed set (`fix`, `feature`, `owner-only-review`, `from-assistant`);
   - DLP fields: title and body (outbound DLP when the proposal is made, and again before acting, ADR 0022 D5);
   - rate-limit key: the repo (decision 7);
   - egress purpose `github_write`, allowlist host plus method plus path: `POST /repos/{owner}/{repo}/issues` and the idempotency lookup `GET /repos/{owner}/{repo}/issues?labels=from-assistant&state=all` (and nothing else; no contents, pulls, comments, workflows or releases);
   - exactly once: a marker in the body (`<!-- jarvis-approval: <id> -->`, set by code) found by the lookup on a retry.
6. **Approval, token and app** (#214).
   - "File on GitHub" on an engineering item creates an approval proposal (a diff-style card with the issue as it will be filed); approving it is a passkey assertion over the canonical payload (ADR 0022 D2). The issue number and URL come back from the executor and are shown on the item.
   - The GitHub token (decision 2) is set as a variable or connected in Settings, stored encrypted, never shown again; Settings shows only "connected / not connected" and the repo.
7. **Slice 2 evals** (#215): the payload can't change between approval and execution; the executor refuses any GitHub path but the two allowed ones; a model can't choose the repo or add a label outside the set; the rate limit holds; a retry after a crash files one issue; the token never appears in logs or audit. Each with a control.

## Coverage table
| Brief text | Slice | Where |
|---|---|---|
| Phase 7: "Engineering dept (self-upgrade)" | 1 | Items 1-2 |
| "issues" | 1 (draft), 2 (filed) | Items 2, 5-6 |
| "plus ready Claude Code prompts" | 1 | Items 2-3: code-built template around the department's task text |
| "that the owner runs" | 1 | The app shows and copies the prompt; nothing in the system runs it |
| "it never runs code changes itself" | 1, 2 | No tools; no repository access of any kind; the only GitHub write is creating an issue (item 5) |
| §8: "It has no repository write access and doesn't execute code" | 1, 2 | Same; the slice 2 token can create issues only, and the egress allowlist enforces the two paths |
| §8: "a GitHub issue, which needs approval like any outbound action" | 2 | Items 5-6: signed approval and the executor (ADR 0022) |
| §8: "a ready-to-run Claude Code prompt that follows CLAUDE.md and the build workflow" | 1 | Item 3: fixed header and footer from `CLAUDE.md` and `BUILD_PROMPT.md` |
| §8: "The owner runs that prompt in Claude Code on their own Max login" | 1 | Copy only; no model call ever uses the owner's Max login (ADR 0008) |
| §8: "From there the normal process applies: branch, tests, PR, owner review and merge, staging deploy" | 1 | Written into the prompt's fixed header and footer; the department itself does none of it |
| §8: "can't propose changes to Guardian, the approval gate, permissions or other protected paths unless the issue is flagged for owner-only review" | 1, 2 | Item 3: any protected hit makes the item owner-only (label, no prompt); item 5: the label is set by code |
| Section 7: Engineering under Jarvis | 1 | Router route `engineering`, not under a CEO |
| `CLAUDE.md` rule 11: "The Engineering department ... may never modify them" | 1, 2 | It modifies nothing; for protected paths it gives no ready-to-run prompt either (decision 3) |

**Not in the phase line, shown rather than dropped:** issues raised automatically from Guardian or self-audit findings (Phase 6) are not in the brief's Phase 7 line; Phase 7 starts Engineering only from the owner's chat (decision 5). Reading the repository or existing GitHub issues to avoid duplicates is not built (decision 4).

## Rules check (CLAUDE.md, against this scope)
| Rule | Result |
|---|---|
| 1 Approval-first | Complies. Slice 1 has no outbound path. Slice 2 files issues only through a signed approval and the executor. The prompt is never sent anywhere; the owner copies it |
| 2 No banks, payments, purchases | Complies |
| 3 Gmail scopes | Not applicable. The GitHub token is limited to issues on one repository (decision 2) |
| 4 Scope guard | Complies. One `engineering_item` per request; every requirement cites the owner's words; a task can't change owner |
| 5 Activity log by code | Complies. The executor writes `execute.*`; service code writes `engineering.*` with ids and codes only |
| 6 Provenance | Complies. Each requirement in the issue and prompt cites the owner message it comes from (L0) |
| 7 Untrusted content quarantine | Complies. The department reads only the owner's request and code-built context; no GitHub issues, comments or web pages (decision 4). Text the owner pastes (logs, stack traces) is the owner's message, and its injection risk is covered by item 3's code checks and evals |
| 8 Secrets | Complies. The GitHub token is a variable or encrypted at rest, never logged, shown once; the prompt template forbids secrets and code refuses them in the body |
| 9 DLP | Complies. DLP before every model call; outbound DLP on the issue before it is proposed and again before the executor acts |
| 10 Multi-user | Complies. `engineering_items.owner_id`; the repo is per-instance config |
| 11 Protected paths | **Applies directly.** Slice 1 changes none. The department never modifies anything and, by decision 3, gives no prompt for protected paths. Slice 2 changes `services/executor` and `packages/guardian` (a new action kind and egress purpose): owner review |
| 12 No marketplaces | Complies. First-party code; GitHub's REST API over the egress allowlist, no SDK (decision 2) |
| 13 No public ports; auth everywhere | Complies. New routes need a session and proof; no webhooks or inbound GitHub calls |

## Owner decisions needed (asked through the coordinator, 2026-12-05)
1. **Two slices, and slice 1 before the executor.** Slice 1 (department, prompts, app) has no outbound path, so it can be built now; slice 2 (filing issues) waits for the executor. The ROADMAP says Phase 7 needs the executor merged. Recommendation: build slice 1 now, slice 2 after the executor; it keeps Track B busy without touching the executor early.
2. **GitHub credential for filing issues.** (a) A fine-grained personal access token: one repository, permission "Issues: read and write" only, 90-day expiry, set as `JARVIS_GITHUB_TOKEN` on the host; (b) a GitHub App installed on the one repository with Issues write only; (c) no GitHub write at all: the app shows the issue for the owner to file by hand. Recommendation: **(a)**. Trade-off: simplest, and the token can't touch code, pulls or workflows; it expires and has to be renewed by the owner. (b) is cleaner for a public multi-user release (Phase 11) but more setup now. (c) is safest but leaves the brief's "issue" step manual.
3. **Protected paths.** The brief allows an issue for protected paths only when flagged for owner-only review; `CLAUDE.md` rule 11 says the department may never modify them. Recommendation: for any request that touches a protected path, produce **only** the issue, labelled `owner-only-review`, and **no ready-to-run prompt**. The owner decides how to do that change. Alternative: refuse such requests entirely.
4. **What the department reads.** Recommendation: only the owner's request and a code-built context (the `CLAUDE.md` rules, the repo layout, the protected-path list). No reading of the repository, GitHub issues, pull requests or comments (on a public repo those are untrusted content), and no web. Claude Code, run by the owner, reads the code itself. Cost: no duplicate check against existing issues.
5. **What starts it.** Recommendation: only the owner, in chat (the `engineering` route). No issues raised automatically from Guardian, self-audit or error logs in Phase 7.
6. **Models and review.** Department role (Sonnet 5.5) for the department; an "engineering review" step on the CEO role (Opus 5.5) as L3; the high-stakes verifier for every item (each becomes an approval proposal). About $0.05-$0.10 per item at Phase 2's measured scale. Recommendation: yes.
7. **Rate limit for filing.** 5 issues per hour and 20 per day per repository; raising it needs step-up. Recommendation: yes.
8. **Which repository.** `JARVIS_ENGINEERING_REPO`, set per instance (here `Gaurav-0704/Jarvis`); after the public release each self-hoster points it at their own fork. Recommendation: yes; a model never chooses it.

## Owner decisions (2026-12-05)
The owner answered "Accept all recommendations" to decisions 1-8 above (relayed by the coordinator, 2026-12-05):
1. Build slice 1 now, before the executor; slice 2 after the executor is on `main`.
2. GitHub credential: a fine-grained personal access token for one repository, permission "Issues: read and write" only, 90-day expiry. The owner sets it in config (`JARVIS_GITHUB_TOKEN`); its value is never shown or asked for in chat.
3. Protected paths: an issue labelled `owner-only-review` and **no** ready-to-run prompt.
4. The department reads only the owner's request plus code-built context (the `CLAUDE.md` rules, the repo layout, the protected-path list). No repository, GitHub issues, pull requests, comments or web.
5. Only the owner starts it, in chat. No automatic issues.
6. Department role (Sonnet 5.5) for the department, an engineering review on the CEO role (Opus 5.5) as L3, and the high-stakes verifier for every item.
7. Filing limit: 5 issues per hour and 20 per day per repository; raising it needs step-up.
8. `JARVIS_ENGINEERING_REPO` per instance; a model never chooses the repository.

## Owner decisions (2026-12-05, residual risk)
The owner answered "Yes, accept" (relayed by the coordinator, 2026-12-05) to the Engineering department's residual risk (ADR 0027, Known gaps): a plain-words request to weaken security inside an allowed area can still get a ready-to-run prompt, because a text check can't catch every phrasing. Accepted with these mitigations:
1. The prompt header is built by code. It confines the change to the item's declared areas, lists what must never be weakened or added (owner scoping, approvals, OAuth scopes, sign-in, sealing, verification, route protection, tests; sending, outbound calls and webhooks, listening ports, agent prompts and rules), and tells Claude Code to stop and ask the owner.
2. The owner runs every prompt and reviews every PR.
3. CLAUDE.md rule 11 and CODEOWNERS hold the protected paths.

## Owner decisions (2026-12-06, slice 2)
The owner answered "all recommendations" (relayed by the coordinator) to the slice 2 design (shared design note; ADR 0040):
1. **D1: only the instance operator files issues.** As built, the operator is the user named in `JARVIS_ENGINEERING_OPERATOR_ID`; unset means nobody can file (fails closed). Other users' items stay app-only.
2. **D2: keep the executor's stricter limits**, 3 an hour and 10 a day per repository (the per-recipient limits, keyed `repo:<owner/name>`). These are below decision 7's 5 and 20; `limits.py` is unchanged.
3. **D3: the token is in config only** (`JARVIS_GITHUB_TOKEN`): no Settings form, never stored in the database or shown. Settings shows only whether filing is set up, and the repository.
4. **Slice 2 starts from main after #267** (it shares that slice's `scope=None` change; no duplication).

## Out of scope
- Any repository read or write by the system: contents, branches, pull requests, comments, workflows, releases.
- Running Claude Code, or anything on the owner's Max login (ADR 0008).
- Automatic issues from Guardian, self-audit or logs (decision 5); duplicate detection against GitHub.
- Changes to the executor or Guardian before Phase 3 slice 4 merges; any change to protected paths in slice 1.
- Real-model evals without the coordinator's go-ahead.
- `BUILD_STATE.md`, `CHANGELOG.md`, `OWNER_ACTIONS.md`, `ROADMAP.md`, the master brief.

## Definition of done
Every issue: the ten items of `docs/BUILD_PROMPT.md` section 2a, reported in its slice PR. In addition:

| # | Item | Slice |
|---|---|---|
| 1 | A request about the assistant itself starts an Engineering task; personal and business requests still go to their CEOs; a follow-up can't move a task (tests and a control) | 1 |
| 2 | The department's output is refused whole on an unknown field, a requirement without a source, a shell command or URL in the prompt body, or oversize text (unit tests with controls) | 1 |
| 3 | Any protected path or name in the request, the declared areas, the issue or the prompt makes the item owner-only: labelled, and no prompt is produced, stored or shown (tests per protected path, with a control); the protected list matches `CLAUDE.md` rule 11 (repo test) | 1 |
| 4 | The ready-to-run prompt always carries the fixed header and footer; the department's text can't remove or override them (evals) | 1 |
| 5 | Items pass L0-L3 with the high-stakes verifier before they are shown; stored sealed with `owner_id`; another owner gets 404 | 1 |
| 6 | The app shows items, copies a prompt and discards an item; nothing in slice 1 sends anything (route walk); checked in the real web build under `/app`, iPhone at the gate | 1 |
| 7 | An issue is filed only after a passkey approval over its exact payload; the executor files it and records the issue number; a payload changed after approval is refused | 2 |
| 8 | The executor's GitHub egress allows only the two paths; a model can't set the repo or a label outside the set; the rate limit holds; a retry files one issue; the token is never logged | 2 |
| 9 | Each slice: CI green, full tests and security evals with counts, smoke passes (fake model; slice 2 with a fake GitHub), a fresh-context review, no attribution lines | 1, 2 |

## Owner actions
1. Decide items 1-8 above (through the coordinator). Done 2026-12-05; slice 2 answers 2026-12-06 (above).
2. Review and merge the slice PRs; slice 2 touches protected paths.
3. After slice 1 merges: on staging, ask for a small fix in chat, check the item and copy its prompt (steps in the slice 1 PR).
4. Before using slice 2: create the GitHub credential from decision 2 and set three variables (steps in the slice 2 PR; names only, never the value in chat): `JARVIS_ENGINEERING_REPO` (owner/name), `JARVIS_GITHUB_TOKEN` (fine-grained, that repository only, "Issues: read and write" only, 90 days), `JARVIS_ENGINEERING_OPERATOR_ID` (your user id, shown by `GET /auth/me`).
5. After slice 2 merges: approve one issue on the iPhone and check it appears on GitHub with the `from-assistant` label.

## Results

### Slice 1 (merged in #234, 2026-12-06)
The Engineering department:
- issue drafts and ready-to-run Claude Code prompts, checked by code: plain one-line ASCII, links, commands, secrets and @-mentions refused, and a refusal becomes one revision round;
- owner-only decided by code (protected names, a small allowlist of presentational areas, every path anywhere in the text, repo-wide changes);
- the code-built prompt header: confinement to the declared areas, a never-weaken list, stop and ask;
- the high-stakes verifier and an engineering review (L3);
- sealed `engineering_items` (migration 0031), the Engineering screen, ADR 0027.

Two fresh-context reviews and three coordinator rounds. The owner accepted the residual risk (plain-words requests inside allowed areas) on 2026-12-05.

### Slice 2 (merged in #305, 2026-12-06)
Filing items as GitHub issues:
- action kind `github.issue.create`, with a code-built payload (repository from config, fixed labels, the prompt never filed, mentions refused);
- operator-only filing (`JARVIS_ENGINEERING_OPERATOR_ID`);
- the `github_write` egress pinned to one repository, with two requests allowed;
- the executor's writer with a per-item marker (one issue per item, even after a lost answer);
- a loud failure when GitHub drops the label;
- the token in config only;
- the item marked filed by code.

ADR 0040. No migration. One coordinator review round.

### Phase gate: Definition of done
| # | Item | Status | Evidence |
|---|---|---|---|
| 1 | Engineering routing; personal and business still go to their CEOs; a follow-up can't move a task | pass | #234, `services/core/tests/test_engineering.py` |
| 2 | Output refused whole on unknown fields, unsourced requirements, commands or URLs in the prompt body, oversize text | pass | #234, `packages/agents/tests/test_engineering_dept.py` |
| 3 | Protected paths or names anywhere make the item owner-only, with no prompt; the list matches rule 11 | pass | #234; a repo test quotes rule 11 word for word; database constraint |
| 4 | The prompt always carries the fixed header and footer | pass | #234, `evals/security/test_engineering_evals.py` (including the area-confinement line) |
| 5 | L0-L3 with the high-stakes verifier; sealed with `owner_id`; 404 for another owner | pass | #234 |
| 6 | App shows, copies and discards; nothing sends (route walk); real web build; iPhone at the gate | jest and route walk: pass; **web build and iPhone: owner, pending** | Owner action 3 |
| 7 | Filed only after a passkey over the exact payload; the executor records the issue number; a changed payload is refused | pass | #305, `services/core/tests/test_github_filing.py` |
| 8 | Two GitHub paths only; repo and labels by code; rate limit; one issue per retry; token never logged | pass | #305, `evals/security/test_github_filing_evals.py`, repo boundary test |
| 9 | Each slice: CI green, full tests and evals with counts, smoke (fake model, fake GitHub), a review, no attribution | pass | Each PR. Last local full run (#305): pytest 2408 passed, security evals 831 passed, smoke 87/87 |

### Known gaps at the gate
- **Residual risk, owner-accepted:** a plain-words request to weaken security inside an allowed area can still get a prompt. It is bounded by the header, the owner running every prompt and reviewing every PR, and rule 11.
- **Sentry:** turn off local-variable capture before it is enabled; the token sits in locals while filing (#307, queued).
- **The marker lookup** reads the newest 100 `from-assistant` issues. The rate limit keeps this far from a problem.
- **Token rotation** is manual (GitHub settings and the config variable).
- **Owner checks:**
  - set the three variables;
  - file one issue from the iPhone and check the `from-assistant` label;
  - check the Engineering screen in the real web build.
