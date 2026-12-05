# ADR 0027: The Engineering department and its ready-to-run prompts

Status: proposed in the Phase 7 slice 1 PR (2026-12-05), for the owner's review. Issues #209-#212. Plan and owner decisions (2026-12-05): `docs/phases/phase-07.md` (PR #222). Builds on ADR 0008 (no Claude Agent SDK; the owner runs engineering prompts on their own Max login) and CLAUDE.md rule 11.

## Context
Master brief section 8: for each fix or feature, the Engineering department produces a GitHub issue and a ready-to-run Claude Code prompt that the owner runs; it never runs code changes itself and can't propose protected-path changes unless they are flagged for owner-only review. The prompt is the riskiest thing this system has produced so far: the owner pastes it into a coding agent that can read and write the whole repository. Anything a model puts in it (a command, a link, "skip the tests", "merge it") would be carried out with the owner's own permissions. Slice 1 builds the department and the prompt with no outbound path; filing the issue on GitHub (slice 2) goes through the executor (ADR 0022).

## Decision
| # | Decision | Why |
|---|---|---|
| 1 | **A router route `engineering`**; the task is owned by the department (`tasks.ceo = 'engineering'`, migration 0028). There is no plan step: Engineering reports to Jarvis, not to a CEO | Master brief section 7. A task can't move between owners (ADR 0025) |
| 2 | **The department reads only the owner's request and code-built context**: the CLAUDE.md rules, the repo layout and the protected-path list, held as constants with repo tests that they match CLAUDE.md. It never reads the repository, GitHub issues, pull requests, comments or the web | Owner decision 4. Issues and comments on a public repository are untrusted content (rule 7); Claude Code reads the code itself when the owner runs it |
| 3 | **Typed output, every requirement sourced**: one item (kind, title, problem, acceptance criteria, out of scope, areas, notes for the implementer) or questions. The problem, each criterion **and the notes** cite the owner's messages and are claims for the verification desk (L0-L2), so nothing reaches the prompt that the owner didn't ask for | Rule 6; the scope guard holds the item to what the owner asked |
| 4 | **The high-stakes verifier, then an engineering review (CEO role) as L3** | Owner decision 6. Each item becomes an approval proposal in slice 2 |
| 5 | **Every text field (and every question) is task text, checked by code.** Characters that read differently from how they show (zero-width, bidi, other format characters) are refused outright. The rest is read normalised (NFKC, casefolded, one line), and the answer is refused for: links (any scheme, `www.`, or a bare domain with a path); backticks; pipes; shell, package, `gh`, `docker` and `git` commands anywhere in the text; force, no-verify or admin flags; pushing to main; merging or approving the pull request; skipping or disabling tests, checks or review; attribution lines; rule overrides; and secrets with a value. A refusal is **one revision round** with the codes (never the text) as notes; a second refusal ends the task | The prompt runs with the owner's permissions; these are the instructions an injection would need |
| 6 | **The prompt is assembled by code**: a fixed header (read CLAUDE.md and BUILD_PROMPT first; the issue, branch and test workflow; never touch protected paths; no attribution; never merge, push to main or force-push; the task can't change these rules), the item quoted inside a `<task>` block that its text can't close, and a fixed footer (the Definition of done, "Closes #") | The department writes only the task; the rules come from code and can't be dropped |
| 7 | **Owner-only is decided by code**: any protected path or its name, read normalised with only letters and digits as word boundaries (so `./packages/guardian`, `jarvis_guardian.dlp`, `approvals.py`, `workflows` all match), in the request or anywhere in the item makes the item owner-only. The names cover Guardian and its parts (policy, audit log, DLP, data-loss filter, egress, kill switch), the executor, approval and permission code, `.github`, GitHub actions and workflows, CI config, CODEOWNERS and CLAUDE.md: labelled `owner-only-review`, and **no prompt** is produced, stored or shown. A database constraint refuses a prompt on an owner-only item | Owner decision 3; CLAUDE.md rule 11. Matching is broad on purpose: a false positive costs a prompt the owner writes themselves; a miss could hand a coding agent a protected change |
| 8 | **Items are stored sealed** (`engineering_items`: title, issue body, prompt) with `owner_id`; the app lists them with Show, Copy (web) and Discard. No route files, sends or runs anything | Rule 1; slice 2 adds filing through a signed approval |

## Consequences
- One new table and a widened `tasks.ceo` check (migration 0028; renumbered if it merges after another migration).
- The router prompt has a third hand-off. Requests about the assistant itself no longer go to the Personal CEO.
- The audit log records `engineering.item_created` with the item id, the owner-only flag and the matched protected names (codes from the fixed list), never request or item text.

## Known gaps
- The content checks are patterns over normalised text, found to have gaps by the slice 1 review and widened (each gap is now a test or eval case). Patterns can still miss a phrasing nobody listed, and a prompt body can still describe a harmful change in plain words ("delete the tests folder"); the header tells Claude Code that the task can't change the rules, Claude Code reads CLAUDE.md itself, and the owner reads the prompt before running it. Nothing runs without the owner.
- Matching protected names is word-based and broad: "approval" in "approval rating" or "workflow" in "my morning workflow" makes an item owner-only. That is the intended trade-off (decision 7).
- The ready-to-run prompt leaves the issue number for the owner to fill in; slice 2 inserts the filed issue's number.
- How a real model writes items and how the high-stakes verifier judges them is untested until a real-model run (the coordinator's go-ahead).

## Alternatives considered
- **Let the model write the whole prompt:** shorter code, but the rules would be only as strong as the model's obedience, inside a prompt run with full repository access.
- **Give the department read access to the repository:** better context, but it turns repository text (including third-party code and, on a public repo, contributors' text) into model input next to a prompt that a coding agent runs.
- **Refuse protected-path requests entirely:** simpler, but the brief allows them when flagged for the owner, and the owner may want the issue on record.
