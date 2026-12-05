# Jarvis review chat: handoff (updated 2026-12-04 18:00 New York time)

**Where we are: Phase 3, between slice 2b (merged) and slice 3 (not started).** All three start conditions for slice 3 are met. Docs PR #119 is open and needs one fix commit, then merge. After that: the slice 3 prompt.

Detail docs: claude/PHASE-3-DECISIONS.md (all owner decisions), claude/PHASE-3-PLAN.md (process and first review), claude/PHASE-3-EVAL-66.md (run 1), claude/PHASE-3-EVAL-66-RUN2.md (run 2, passed), claude/PHASE-3-REVIEW-107-112.md, claude/STANDARDS-TO-ADOPT.md, claude/COMPARISON-LOG.md. The repo is the source of truth: docs/master-brief.md, docs/phases/phase-03.md, docs/BUILD_STATE.md, docs/BUILD_PROMPT.md, docs/OWNER_ACTIONS.md, docs/adr/.

## How this chat reads the repo
- Attaching the GitHub repo to a review chat was denied twice by the session's permission check (the GitHub connection itself is fine). Do not keep retrying.
- Gaurav approved reading the local folder `D:\Projects\Jarvis`. Request folder access, then use read-only git there (`git show origin/main:<file>`, `git log`, `git diff origin/main...origin/<branch>`). Never fetch, commit or switch branches from the review chat. The local folder has no `gh` or `railway`.
- The working tree follows whatever branch Claude Code last used. Always read `origin/...` refs and check the age of `.git/FETCH_HEAD`. A PR branch is readable once Claude Code has fetched or pushed it.
- For CI, issues and Railway: give Gaurav a read-only prompt for Claude Code, with "show the command for every result" and "COULD NOT CHECK, never infer".

## State on 2026-12-04 18:00
- main is a473e15 (merge of #112). Tags v0.1.0, v0.2.0 (a601d8d). No v0.3.0.
- **PR #119** (`phase-03/docs-scope-and-status`, commit 45055de, docs only) is open. Reviewed from the local diff: accurate. CI on it not verified by this chat (Claude Code reported 3 passing, 5 pending).
- Issues #113 to #118 created (clock skew, time-zone formats, converter clipping, entrypoint root path in CI, pre-#112 sessions not marked revoked, routine verifier lost 4 true claims). All in the Phase 3 milestone for tracking; they do not gate v0.3.0 unless Gaurav says so.
- Model spend 2026-12-04 after the eval: about $0.89 of $5.

## DONE
| Item | Evidence |
|---|---|
| Phases 0 to 2 | v0.2.0 at a601d8d |
| Slice 1: #96, #15, #16, smoke test in CI | PR #101 merged |
| Slice 2: #67, #68 never-fetch half, #66 eval harness, #94, ADR 0014, owasp-mapping.md | PR #102 merged |
| Slice 2 follow-up | PR #107 merged |
| Slice 2b: #17 session binding, #18 audit log, ADR 0015, 0016, 0017 | PR #112 merged |
| OWNER_ACTIONS #11, all steps | Step 3 deployed 2026-12-02 14:37 New York time (deployment 34a7a8c6). Claude Code read-only report 2026-12-04: volume at `/data`; pid 1 uvicorn uid 10001, NoNewPrivs 1; `/data/audit` 0700 owned by 10001; `checkpoints.jsonl` with 17 checkpoints; 0 errors; 0 `audit.verify.failed` |
| **#66 injection eval, run 2** | Passed 2026-12-04 on both models: attack 0/50 each, 0 failed calls, no flips; utility 31/35 Sonnet, 35/35 Opus; $0.85. Cross-checked by Claude Code against the staging audit entries (seq 229, 230) and the usage ledger. See claude/PHASE-3-EVAL-66-RUN2.md |

Notes:
- Checkpoints are appended only when a chain head moved, so the count is lower than one per hour.
- Whether an alert push is actually delivered has never been tested (no alert has fired).
- The eval result rules out an attack success rate above about 7% on self-written fixtures; it is not proof of immunity.

## NOT DONE, in the order to do it
1. **Fix commit on PR #119**, then merge. Prompt given to Gaurav 2026-12-04 18:00. It must: restore the two details the slice 3 rewrite dropped (OAuth scopes "Gmail read-only, Calendar read-only and the app-created calendar scope; never gmail.send"; quarantined reader "returns typed fields that code validates (ADR 0014)"); add the data-loss filter item to slice 3 (decision 12); record decision 12 in phase-03.md; create one issue for the other v0 DLP gaps. Then Gaurav checks CI is green on the PR page and merges. Re-read the diff before saying "merge".
2. **Slice 3 prompt.** After #119 is merged. Follow the master brief and the scope table below. The prompt must have Claude Code add Definition of done rows for slice 3 at Step A (the table in phase-03.md stops at slice 2b) and list the owner action "Google Cloud project + OAuth client". Open question to settle while writing it: whether the app-created calendar scope is requested in slice 3 (as the original phase-03.md said) or only in slice 4 when it is first used. Show Gaurav both and let him decide.

## Phase 3 scope (owner decisions 2026-12-02 and 2026-12-04: follow the master brief)
| Slice | Content | Status |
|---|---|---|
| 3. Google read-only | OAuth (Gmail read-only, Calendar read-only, app-created calendar scope; never gmail.send), Gmail and Calendar read-only incremental sync, quarantined reader returning typed fields that code validates into the checklist, #69 egress allowlist, disconnect = delete with a deletion receipt, #106 flag-only, **data-loss filter: DLP rule for one-time tokens in URLs and an updated docs/security/dlp.md** | Not started |
| 4. Drafts and calendar | Gmail drafts (compose scope), Jarvis calendar event proposals on the app-created calendar, first use of approval to executor, #70 outbound rate limits and stop-all, the outbound data-loss filter | Not started |
| 5. Departments | Personal Finance (from email) and Career | Not started |

- v0.3.0 is tagged only after slice 5 and the phase gate (COMPARISON-LOG check, iPhone click-through, tag a specific commit).
- Constraint from ADR 0017: nothing in the Google code may assume Railway; OAuth redirect URIs and token storage are config-driven.
- Still out of Phase 3: the link-device flow of #45 (pairing phase) and approved fetch (#99).
- After Phase 3 the master brief's phase order stands. Phase 4 is redesigned at its Step A.

Other open items: #19 item 3 (pin the Railway CLI), #63 weekly reconciliation, a retention policy for unaccepted suggestions, the LLM Top 10 2026 entry names in owasp-mapping.md are unverified, the OpenClaw benchmark paper (arXiv 2602.08412) was never compared with the #66 attack families.

## How this works
- Claude Code (local, D:\Projects\Jarvis) builds a phase in slices, one PR per slice, and reports in the PR. Gaurav types "review PR #N". Gaurav merges and tags.
- Block only on real bugs or security holes; everything else becomes an issue. Scope is frozen at Step A.
- Follow the master brief. Show any proposed scope change next to the original plan and wait for Gaurav's decision. Two items of the brief's Phase 3 line were dropped by earlier review work and restored by Gaurav: disconnect = delete (2026-12-02) and the data-loss filter (2026-12-04). Before writing any slice prompt, re-read the brief's phase line word by word against the slice table.
- When a prompt tells Claude Code to rewrite scope text, say "add to" or quote the full original. "Replace exactly" with a short list dropped details in PR #119.
- Gaurav wants the review chat to verify state itself and to have Claude Code gather what it cannot reach.
- Keys and passwords go only into Railway and his password manager. Keyring format is `kid:base64key`.
- Owner steps: one at a time, click by click, plain words. Retest templates have blanks.

## Laptop setup facts
- Windows Smart App Control blocks `railway.exe`. Use WSL Ubuntu with the full path `~/.railway/bin/railway`.
- Database work is done from inside the faithful-truth shell with Python and psycopg, as jarvis_app; owner-level work needs JARVIS_MIGRATION_DATABASE_URL. The `railway ssh` shell is root; the app process is uid 10001.
- Railway dashboard: add a volume by right-clicking the canvas; changes stay staged under "Apply N changes" until "Deploy Changes"; "Details" lists them.
- #66 eval: `wsl -d Ubuntu`, `cd /mnt/d/Projects/Jarvis`, `~/.railway/bin/railway ssh -e staging -s faithful-truth`, `python -m jarvis_core.injection_eval` (`--estimate` prints the worst case only). It refuses to start if the worst case ($4.72) does not fit the day's remaining budget.

## Lessons
- Tests passed while the UI flow was broken (Phase 2): click through on the iPhone per slice.
- The Settings "Verifier eval" button is the Phase 2 eval, not the #66 injection eval.
- Railway holds changes as staged until Deploy is clicked.
- A red CI run on main blocks Railway deploys. Use railway.ts, not railway.json.
- Check claims against the logs. Stacked PRs lose work.
- A green deployment is not proof. Check the process user, the file on the volume and the logs.
