# Jarvis: mistakes log (compiled 2026-12-04)

Compiled by the review chat at Gaurav's request. Sources: the project docs (PHASE-3-PLAN, PHASE-3-DECISIONS, PHASE-3-REVIEW-107-112, REVIEW-HANDOFF), the repo on origin/main a473e15 (CLAUDE.md, master-brief.md, phase-03.md, BUILD_PROMPT.md), and this chat's own transcript. **Limit:** the earlier review chat's transcript is not readable from here, so its mistakes are listed only where a doc or the repo shows them. There may be more.

Status words: Fixed, Open (needs work), Decision (needs Gaurav).

## A. Plan drift (the master brief was changed without a side-by-side)
| # | Mistake | By | Evidence | Status |
|---|---|---|---|---|
| A1 | Gmail drafts, calendar proposals, #70 and the Personal Finance and Career departments were moved out of Phase 3. The master brief has all of them in Phase 3. | Earlier review chat; written into phase-03.md by Claude Code on its prompt | PHASE-3-PLAN "Out of Phase 3"; phase-03.md "Out of scope" on main | Fixed by decision 9 (2026-12-02); in PR #119 |
| A2 | Disconnect = delete (brief rule 6 and Phase 3 line) was left out of every slice. | Earlier review chat | PHASE-3-DECISIONS item 9 | Fixed by decision 9; in PR #119 |
| A3 | The data-loss filter (brief Phase 3 line) was left out of every slice. Not caught on 2026-12-02 when A1 and A2 were fixed. | Earlier review chat; missed again in the 12-02 correction | Master brief section 10 vs slice table | Fixed by decision 12 (2026-12-04); in PR #119 |
| A4 | A new phase order after Phase 3 was proposed (laptop, native apps, public release next). | Earlier review chat | PHASE-3-PLAN last section | Not adopted (decision 10) |
| A5 | **"Calendar read-only" sync and scope were added to slice 3.** CLAUDE.md rule 3 says "Calendar: app-created calendar scope only" and master brief section 6 says the same. Reading the user's own calendar needs a scope the rules forbid. Nobody flagged the conflict. This chat read the brief on 2026-12-02 and restored the "Calendar read-only" wording in PR #119 on 2026-12-04 without checking it against rule 3. | Earlier review chat (introduced); Claude Code (wrote it at Step A without a rules check); this chat (missed it twice) | PHASE-3-PLAN slice 3; phase-03.md slice 3; CLAUDE.md rule 3; master brief sections 5 and 6 | **Decision.** PR #119 must not merge until decided |
| A6 | Recommendation to move #17 and #18 later, against the 2026-11-22 decision. | Earlier review chat | PHASE-3-DECISIONS item 3 | Gaurav kept the blockers. A recommendation, shown openly |

## B. Review quality
| # | Mistake | By | Evidence | Status |
|---|---|---|---|---|
| B1 | "OK to merge" verdicts on PRs that were not read in full. Not read line by line: verifier.py changes, links.py, app UI code, tests (#101, #102); audit_checkpoint.py, the app's dpop.ts, migrations, tests (#112); desk.py and verifier.py changes, fixtures (#107). It is written in the docs; it may not have been said plainly to Gaurav. | Earlier review chat | PHASE-3-PLAN and PHASE-3-REVIEW-107-112 "Method" | Open as a known limit. No defect found from it so far |
| B2 | The OWASP LLM Top 10 2026 entry names in owasp-mapping.md were never verified. | Earlier review chat | PHASE-3-PLAN | Open |
| B3 | phase-03.md says the #66 eval uses "the OpenClaw attack benchmark categories". The paper (arXiv 2602.08412) could not be opened and the categories were never compared. The claim in the repo is unverified. | Earlier review chat; Claude Code | PHASE-3-PLAN; phase-03.md slice 2 item 7 | Open |
| B4 | The review said a failed deploy at owner step 3 "leaves the old version serving". With a volume attached that is not certain. Never checked. The deploy worked, so no harm. | Earlier review chat | PHASE-3-REVIEW-107-112 | Closed, claim unverified |
| B5 | The #66 eval was described as "about $0.40". The script needs the worst case ($2.59 for run 1, $4.72 for run 2) free in the daily budget. The Settings "Verifier eval" button (a different eval) was pressed on a run day, and the #66 re-run could not happen on 2026-12-02. | Unclear instructions from the earlier review chat | PHASE-3-PLAN item 3; handoff lessons | Fixed in the handoff |
| B6 | Phase 2: scope about doubled through review rounds (14 planned issues, 17 migrations); the UI was checked only after the gate; one 30,000-line PR (#64); PR #82 sat open 3.6 days. | Review process and Claude Code | PHASE-3-PLAN "Why the process changed" | Fixed by the slice process (2026-11-30) |
| B7 | A stacked PR merged into another PR's branch and its work was lost (#77). | Claude Code | BUILD_PROMPT Step A | Fixed: PRs are never stacked |
| B8 | Run 1 of the #66 eval did not record why calls failed (harness bug), so the cause could only be guessed. | Claude Code | phase-03-eval-66.md | Fixed in #107 |

## C. Process and state
| # | Mistake | By | Evidence | Status |
|---|---|---|---|---|
| C1 | The review chat worked from stale copies of the plan docs stored in the Project, not from the repo. Likely a cause of A1 to A3. | Earlier review chat | Gaurav deleted the Jarvis/* copies on 2026-12-02 | Fixed by the Project instructions |
| C2 | The process plan said "this chat reads PRs from GitHub directly". In a new chat the repo attach is refused. | Earlier review chat (assumption) | This chat, 2026-12-02 | Worked around: local folder, read-only git |
| C3 | Docs on main said PRs #107 and #112 were "open" and OWNER_ACTIONS #11 "open" for 2 to 4 days after they were merged and done. No step existed to update docs after a merge. | Process gap; Claude Code and the review chats | BUILD_STATE.md and phase-03.md on a473e15 | In PR #119; rule added to the proposed CLAUDE.md |
| C4 | The docs PR prompt was handed over on 2026-12-02 at 12:54 and never sent; nobody followed up for two days. | Earlier review chat and this chat | No push between 12-02 11:04 and 12-04 17:48 | Fixed: PR #119 |
| C5 | The handoff was not updated between 2026-12-02 13:25 and 2026-12-04 16:50, though step 3 was deployed in that time. | This chat | Handoff timestamps | Fixed |
| C6 | The local working tree was left on an old branch, 28 commits behind main. A branch cut from it would have repeated B7. | Claude Code | git status on 2026-12-02 | Caught before harm; rule added to the proposed CLAUDE.md |
| C7 | Milestone name differs: BUILD_PROMPT says "Phase 3 - Google Integration", phase-03.md says "Phase 3 - Google". | Claude Code | Both files | Open, trivial |

## D. This chat (2026-12-02 to 2026-12-04)
| # | Mistake | Effect | Status |
|---|---|---|---|
| D1 | The PR #119 prompt said to replace the slice 3 scope "exactly" with a short list. That dropped the OAuth scope detail and "typed fields that code validates". | One extra commit and review round | Fix commit 458f387 pushed; not yet re-read by this chat |
| D2 | See A5: restored "Calendar read-only" without checking rule 3. | Would have merged a rule conflict into the frozen scope | Decision pending |
| D3 | See A3: found the data-loss filter gap on 2026-12-02 but rated it low and left it until 2026-12-04. | Two days with the gap unassigned | Fixed |
| D4 | Asked Gaurav three state questions in the first reply that he could not answer and that could be checked. | One wasted round | Corrected when he said so |
| D5 | Raised "unexplained redeploys" from a relative timestamp on the Railway dashboard. Logs showed no restart. | One extra question and one extra check item | Closed, false alarm |
| D6 | The first read-only prompt for Claude Code repeated git checks this chat could run itself once the folder was shared. | A longer Claude Code run than needed | Minor |
| D7 | The slice table in the handoff had no Definition of done rows for slices 3 to 5 and this was noted only at the PR #119 review. | None yet | To be added in the slice 3 Step A |

## Root causes
1. Scope was edited from memory and from stale copies, not checked word by word against the master brief.
2. No step compared a slice's scope text with the 13 CLAUDE.md rules before work began. The rules check existed only at the phase gate.
3. Prompts that rewrote scope text allowed detail to be dropped.
4. No step updated the status docs after a merge or an owner action.
5. Review verdicts did not state coverage limits in the summary Gaurav reads.

## What changes
- Proposed CLAUDE.md with a "Plan fidelity" section (9 rules) covering causes 1 to 5. It is a protected file: it goes in through a PR Gaurav reviews.
- Review chat: before any slice prompt, a coverage table (brief line item by item to slice) and a rules check (13 rules against the scope text), both shown to Gaurav.
- Every review verdict starts with what was not read.
