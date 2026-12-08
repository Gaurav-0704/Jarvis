# ADR 0044: Public repository and the owner's standing decisions

Status: **accepted** (owner, 2026-12-08). Issue: #480.

## Context
The repository was private. Private repositories pay for GitHub Actions minutes after the free allowance; December hit the budget, so CI moved to a laptop runner (ADR 0042). Public repositories get GitHub-hosted runners for free, and the plan was always to publish the code as open source (ADR 0039). So the owner made the repository public on 2026-12-08.

Several owner decisions from the last days were spread over chats, PRs and phase docs. This ADR lists them in one place, so later sessions don't re-ask them.

## Decision
| Decision | Date | Where implemented / PR / issue |
|---|---|---|
| **Repository public** by flipping the existing repository (`going-public.md` option (a)); history kept | 2026-12-08 | `docs/self-hosting/going-public.md` step 13 |
| **CI back on GitHub-hosted runners**; laptop runner retired (ADR 0042 superseded) | 2026-12-08 | #475, PR #476 (merged) |
| **No GitHub Pages site** (going-public step 16 skipped; Phase 11 D9 deferred). The privacy policy lives in the repository only (`docs/privacy-policy.md`) | 2026-12-08 | This PR (#480) |
| **The app is not published.** No App Store or Play Store enrollment, no store listing. A public repository is not a released app | 2026-12-06, restated 2026-12-08 | Phase 9 re-plan (#313, PR #314); `docs/master-brief.md` section 10 |
| **Phase 8 emergency: push only.** Twilio calls are built but off by default; no Twilio number is needed now | 2026-12-06 | PR #321; `docs/master-brief.md` section 10 item 8 |
| **Email reading:** checked when the app opens; Promotions and Social skipped; daily read limit 40, adjustable 0-200 | 2026-12-07 | PR #357, PR #398 |
| **QA decisions:** Approvals tab with a pending badge; an Inbox screen; stay signed in 7 days (ADR 0041) | 2026-12-07 | #390 (PR #415), #391 (PR #435), #397 (PR #416, ADR 0041); all open |
| **Railway's edge gzips API JSON responses: accepted risk** (BREACH). Our own code compresses only `/app`. Every endpoint requires auth | 2026-12-07 | PR #395 (#383) |
| **Zero-cost first.** Before any spend, list the free option first. GitHub Actions budget stays $0 | 2026-12-07 | `docs/OPERATING_MODEL.md`; #478 (CLAUDE.md, owner's PR) |
| **Cost-aware planning:** a "Go ahead (up to $X)" pause, on by default at $1.00; a model-budget line on every plan; cost labels Free / Free up to a limit / Costs money / Unknown | 2026-12-07 | #419; ADR 0043 in PR #432; PR #457 (slice a); all open |
| **Reuse survey approved:** #19 closed; adoption issues #448-#453; data-only imports with attribution (AgentDojo, garak, dateparser zone table, Presidio validators, A2A TCK, OpenClaw checklists); no new runtime dependencies; no OpenClaw or agent-framework adoption | 2026-12-07 | #446, PR #447 |
| **Migration numbers assigned:** 0043 #399, 0044 #416, 0045 #431, 0046 #443, 0047 #457 | 2026-12-07 | Those PRs |
| **ADR numbers assigned:** 0041 #416, 0042 laptop runner (superseded), 0043 #432, 0044 this record | 2026-12-08 | `docs/adr/` |
| **Expo `owner` and `extra.eas.projectId` stay in `apps/mobile/app.json`.** They are identifiers, not secrets | 2026-11-22, confirmed 2026-12-08 | `apps/mobile/app.json`; `docs/OWNER_ACTIONS.md` #6 |

## Consequences
- **What became public with the history:**
  - one commit email that isn't a GitHub no-reply address (80 author or committer fields, 2026-11-21 to 2026-12-06; see the going-public scan);
  - the two staging host names in the docs and ADR 0005 (every endpoint requires auth, so this is an address, not access);
  - the Expo account owner and project id;
  - PR #130's ref and its `_import/` planning notes.
- CI is free and no longer needs the laptop to be on.
- With no Pages site, the privacy policy has no public URL outside GitHub. Stores and Google's consent screen need one only when the app is published, which is not planned.
- Branch protection can now be enforced (`docs/OWNER_ACTIONS.md` #1).
- There is still no signed release: `infra/release/allowed_signers` is empty, so `update.sh` refuses every tag.
