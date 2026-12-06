# Lessons and mistakes

What went wrong in building Jarvis, why, and what changed. Imported 2026-12-04 from the owner's review-chat records (mistakes log compiled 2026-12-04, review handoff, Phase 3 plan); kept current from now on by the build session. Add a row when a mistake costs a round, a day, or a wrong claim.

## Root causes (as of 2026-12-04)
1. Scope was edited from memory and from stale copies, not checked word by word against the master brief.
2. No step compared a slice's scope text with the 13 `CLAUDE.md` rules before work began. The rules check ran only at the phase gate.
3. Prompts that rewrote scope text let detail drop.
4. No step updated the status docs after a merge or an owner action.
5. Review verdicts did not state what was not read.

`docs/OPERATING_MODEL.md` has a step for each cause.

## Plan drift
| Mistake | Evidence | Status |
|---|---|---|
| Gmail drafts, calendar proposals, #70 and the Personal Finance and Career departments were moved out of Phase 3, against the master brief | Phase 3 plan of 2026-11-30, "Out of Phase 3" | Fixed: owner decision 2026-12-02 (Phase 3 follows the brief), PR #119 (open) |
| Disconnect = delete (brief rule 6 and Phase 3 line) was left out of every slice | Slice table vs brief section 10 | Fixed: decision 2026-12-02, PR #119 (open) |
| The data-loss filter (brief Phase 3 line) was left out of every slice; missed again when the two above were fixed | Slice table vs brief section 10 | Fixed: decision 2026-12-04, PR #119 (open) |
| A new phase order after Phase 3 was proposed (laptop, native apps, public release) | Phase 3 plan, last section | Not adopted: decision 2026-12-02 |
| "Calendar read-only" scope and sync sit in slice 3, but `CLAUDE.md` rule 3 and brief section 6 allow the app-created calendar scope only. Nobody checked it against the rules; it was restored again in PR #119 | `phase-03.md` slice 3; `CLAUDE.md` rule 3 | Fixed: owner decision 2026-12-04, Calendar read-only removed from slice 3 (PR #119, open) |
| Moving #17 and #18 later was recommended, against the 2026-11-22 decision | Phase 3 decisions, 2026-11-30 | Owner kept them as blockers; built in #112 |

## Review quality
| Mistake | Evidence | Status |
|---|---|---|
| "OK to merge" verdicts on PRs not read in full (#101, #102, #107, #112: parts of verifier.py, links.py, app UI, tests, audit_checkpoint.py, dpop.ts, migrations, fixtures) | The "Method" lines of those reviews | Known limit; no defect found from it. Now: every review states what was not read |
| OWASP LLM Top 10 2026 entry names never verified | Slice 2 review | Closed: #122. Checked against genai.owasp.org on 2026-12-06; all names match |
| "The #66 eval uses the OpenClaw benchmark categories": the paper was never opened or compared | `phase-03.md` slice 2 item 7 | Closed: #123. The benchmark is PASB, and OpenClaw is the paper's target. The comparison is in `phase-03-eval-66.md`; the gaps are #315 |
| A failed deploy "leaves the old version serving" was stated with a volume attached, never checked | #112 review | Closed, claim unverified |
| The #66 eval was described as "about $0.40"; it needs the worst case ($2.59, then $4.72) free in the day's budget. The Settings "Verifier eval" button (a different eval) used the budget and the re-run slipped a day | Run-day notes 2026-12-02 | Fixed in the instructions |
| Phase 2 scope about doubled in review rounds (14 planned issues, 17 migrations); UI checked only after the gate; one 30,000-line PR (#64); PR #82 open 3.6 days | Phase 3 plan, "Why the process changed" | Fixed: slices, frozen scope (2026-11-30) |
| A stacked PR merged into another PR's branch and its work was lost (#77) | BUILD_PROMPT Step A | Fixed: PRs are never stacked |
| Run 1 of #66 did not record why calls failed | `phase-03-eval-66.md` | Fixed in #107 |

## Process and state
| Mistake | Evidence | Status |
|---|---|---|
| The review chat worked from stale copies of plan docs, not from the repo (likely a cause of the plan drift) | Copies deleted 2026-12-02 | Fixed: one session, reading `origin/main` |
| Docs on `main` said #107, #112 and OWNER_ACTIONS #11 were open 2 to 4 days after they were done | `BUILD_STATE.md`, `phase-03.md` at a473e15 | Fix in PR #119 (open); now a rule (status docs updated after each merge or owner action) |
| A prompt was written and never sent; nobody followed up for two days | No push 2026-12-02 11:04 to 2026-12-04 17:48 | Fixed: one session, one "Your checks" list per slice |
| The local tree sat on an old branch, 28 commits behind `main`; a branch cut from it would have repeated #77 | `git status` 2026-12-02 | Caught; now a rule (check the branch before branching) |
| Milestone name differs: BUILD_PROMPT said "Phase 3 - Google Integration"; the milestone is "Phase 3 - Google" | Both files | Fixed in #121 (BUILD_PROMPT table) |
| A prompt said to replace slice 3 scope "exactly" with a short list; it dropped the OAuth detail and "typed fields that code validates" | PR #119 | Fix in 458f387 on PR #119 (open); now a rule (add to, or quote the full original) |
| The data-loss filter gap was found 2026-12-02 but rated low and left two days | Review notes | Fixed 2026-12-04 |
| Questions the owner could not answer, and that could be checked, were asked | Review chat 2026-12-04 | Now: check first, ask only for decisions |
| "Unexplained redeploys" were raised from a relative timestamp on the Railway dashboard; logs showed no restart | Review chat 2026-12-04 | Closed, false alarm. Check logs before raising |
| The slice table had no Definition of done rows for slices 3 to 5 | `phase-03.md` | To be added at slice 3 Step A |

## Practical lessons
- Tests passed while the UI flow was broken (Phase 2). Click through on the iPhone each slice.
- The Settings "Verifier eval" button is the Phase 2 verifier eval, not the #66 injection eval.
- Railway holds dashboard changes as staged ("Apply N changes") until Deploy is clicked; "Details" lists them. A volume is added by right-clicking the canvas.
- A red CI run on `main` blocks Railway deploys.
- A green deployment is not proof. Check the process user, the file on the volume and the logs.
- Check claims against logs. Stacked PRs lose work.
- Windows Smart App Control blocks `railway.exe`. Use WSL Ubuntu with `~/.railway/bin/railway`.
- The `railway ssh` shell is root; the app process is uid 10001. Database reads from inside the service use Python and psycopg as `jarvis_app`; owner-level work needs `JARVIS_MIGRATION_DATABASE_URL`.
- The #66 eval refuses to start if its worst case does not fit the day's remaining budget; run it before other model use that day.
- Keyring variables use the format `kid:base64key`.
