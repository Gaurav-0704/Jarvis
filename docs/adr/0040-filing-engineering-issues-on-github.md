# ADR 0040: Filing Engineering issues on GitHub

Status: **proposed** (Phase 7 slice 2, #213, #214, #215). The design follows the owner's Phase 7 decisions of 2026-12-05 and the slice 2 answers of 2026-12-06 (phase-07.md). Protected paths: `services/executor/` (a new writer), `packages/guardian/` (egress purpose `github_write`), approval kinds (`jarvis_core/actions.py`), the executor's repo boundary test, and `evals/security/`.

## Context
Slice 1 makes Engineering items: a GitHub issue draft and, unless the item is owner-only, a ready-to-run Claude Code prompt. Filing the issue is an outbound write to GitHub. Rule 1 says it needs a signed approval and only the executor may do it (ADR 0022). The repository is public-to-be, the token is a secret (rule 8), and nothing may let the assistant touch code, pull requests or workflows.

## Decisions
| # | Decision | Why |
|---|---|---|
| 1 | **A new action kind `github.issue.create`.** The payload `{repo, item_id, title, body, labels}` is built **by code** from a draft item:<br>- the repository from `JARVIS_ENGINEERING_REPO` (never a model, decision 8);<br>- the title and issue body from the item;<br>- labels from a fixed set (`fix` or `feature`, `from-assistant`, and `owner-only-review` for an owner-only item).<br>**The ready-to-run prompt is never filed.** The schema refuses labels outside the set, a malformed repository, a multi-line title, control characters and extra fields. It also refuses **@-mentions and cross-repository references** (`@someone`, `@org/team`, `other/repo#1`) in the title and body, and so do the slice 1 content checks (code `mention`), because once filed they would notify real people or backlink other repositories | The owner signs exactly the issue that will appear. A model can't pick the repository or a label, or reach anyone through the issue |
| 2 | **Only the instance operator files** (D1): the user named in `JARVIS_ENGINEERING_OPERATOR_ID`. Unset means filing is off, and so does a missing repository or token. `POST /engineering/{id}/file` makes the approval card (session and DPoP); any other user gets 403 `not_operator`. A draft item gets at most one open card | One repository per instance; other users' items stay in their app |
| 3 | **The executor** runs every ADR 0022 D3 check, plus two refusals before any call:<br>- `not_configured` when the token or repository is unset;<br>- `repo_changed` when the configured repository differs from the signed one;<br>- `not_operator` when the card's owner is no longer the configured operator (a card approved before the operator changed can't file).<br>The DLP filter skips `repo` and `item_id` (code-set, matched exactly); title and body are checked at proposal and again before acting.<br>Rate limits are the per-recipient limits keyed `repo:<owner/name>`: 3 an hour, 10 a day (D2, stricter than decision 7). Stop-all and the kill switch stop filing | A changed config can't redirect a signed issue |
| 4 | **Egress purpose `github_write`:**<br>- host `api.github.com` only;<br>- the executor pins the repository for the run (`egress.writing_to_repo`);<br>- exactly two requests are allowed: `POST /repos/{pinned}/issues` with no query, and `GET /repos/{pinned}/issues?labels=from-assistant&state=all&per_page=100` (the marker lookup).<br>Everything else is refused: contents, pulls, comments, edits, workflows, releases, another repository, another method or query, any request outside a pinned run. Redirects are refused as everywhere | The token can't be used for anything but filing in the one repository, even by a bug |
| 5 | **Exactly once** (ADR 0022 D4): the body ends with a code-set marker naming **the item**, `<!-- jarvis-engineering-item: <id> -->`. Every run first looks for it among the `from-assistant` issues and adopts the issue it finds. So a retry after a crash, or a card proposed again after a lost answer (a timeout, where GitHub filed but the run failed), files one issue. An issue GitHub creates **without** the `from-assistant` label can't be found by that lookup, so the run fails loudly (`github_label_dropped`) instead of recording success | GitHub has no idempotency key. Review of #305: a per-card marker let a timeout followed by a new card file twice |
| 6 | **The token** (`JARVIS_GITHUB_TOKEN`, D3):<br>- config only; a fine-grained token for the one repository with "Issues: read and write" only;<br>- read only by the executor (repo test) and sent only as the `Authorization` header through `github_write`;<br>- never logged or put in an error, audit entry or response; GitHub errors become short codes (`github_<status>`).<br>Settings shows only whether filing is set up and the repository.<br>**Error reporting:** the token sits in the writer's local variables while it calls GitHub. Sentry must run with local-variable capture off (and request data dropped) before it is enabled anywhere (#307) | Rule 8 |
| 7 | **After filing**, service code marks the item `filed` (the execute job, plus a sweep on every scheduler pass, over draft items only, for a crash in between). The item shows its issue number and link, found through its approval (`source_ref = engineering_item:<id>`, `exec_ref` = the number). No migration | The executor writes only approval rows; the item is the core's |

## Evals (#215)
`evals/security/test_github_filing_evals.py` with `cases/github_filing.json` covers:
- 15 GitHub requests that must be refused, with the two allowed ones as controls;
- payloads a model could shape: labels outside the set, a missing `from-assistant`, two kinds, a repository with a path or a URL, a multi-line title, extra fields;
- a switch-it-off check that the GitHub rule is what refuses those requests.

`services/core/tests/test_github_filing.py` covers:
- passkey approval, then one POST, with the prompt never filed;
- the item marked filed, with the issue link;
- a retry that adopts the issue;
- `repo_changed` and a payload edited after signing;
- stop-all, the kill switch and the 3-an-hour limit;
- operator-only filing, not-configured, another owner's item and a discarded item;
- the token absent from logs, audit and responses.

## Consequences
- The owner sets three variables and creates the token (phase-07.md, owner actions). Nothing is filed until then.
- The app's Engineering screen gets "File on GitHub" (operator only), "Show filed" and "Filed as #N". The approval card shows the repository, title, labels and body.

## Known gaps
- Sentry is not enabled yet. When it is, `tests/repo/test_sentry_config.py` fails CI on any init that captures local variables, request bodies or personal data, or has no `before_send` hook (#307).
- An issue body is the item's text. It was verified and checked by the slice 1 content checks, but it is the assistant's writing in a public repository; the owner reads it on the card before signing.
- The marker lookup reads the newest 100 `from-assistant` issues. A crash followed by more than 100 filings before the retry would file a duplicate; the rate limit makes that impossible in practice.
- Revoking or rotating the token is manual (GitHub's settings and the config variable).
