# Operating model

Adopted by the owner on 2026-12-04 (ADR 0018). Every session reads this after `CLAUDE.md`. `CLAUDE.md` rules win over this file; this file wins over `docs/BUILD_PROMPT.md` where they differ.

## Roles
- **One build session** (Claude Code, local, `D:\Projects\Jarvis`) is the only builder, planner, reviewer and record-keeper. There is no separate review chat.
- **Gaurav (owner)** talks only to that session. He makes decisions, does owner-only actions (accounts, keys, merges, tags, phone checks) and reviews protected paths.

## Source of truth
- **`main` on GitHub** is the truth. Read from `origin/main` after a fetch, not from a local copy or a chat. Before branching, check the local branch is not behind `main`.
- **The plan is `docs/master-brief.md`.** The current phase is in `docs/BUILD_STATE.md`, its detail in `docs/phases/phase-NN.md`.
- **Never change scope, phase order or phase content on your own.** If something must change: show the original text next to the proposed text, with trade-offs and a recommendation, and wait for the owner's decision.
- **Record every owner decision, dated, in the phase doc** ("Owner decisions (YYYY-MM-DD)"). A decision about process goes in an ADR as well.
- When editing scope text, add to it or quote the full original. Never shorten it from memory (PR #119 lost two details that way).

## Plan fidelity: before each slice
1. Re-read the master brief section and the phase doc.
2. **Coverage table:** each item of the brief's phase line, word by word, next to the slice that holds it. An item with no slice is shown to the owner, not dropped.
3. **Rules check:** the slice's scope text against all 13 `CLAUDE.md` rules (for example, a scope wider than rule 3 allows). A conflict is a decision for the owner before work starts.
4. **State the slice's acceptance criteria** (the Definition of done rows for the slice) in the phase doc.

## Quality: during and after each slice
- Follow the Definition of done in `docs/BUILD_PROMPT.md` section 2a for every issue.
- After each slice: check the result against the acceptance criteria stated before it, row by row, with evidence.
- At the end of every slice, run a **fresh-context reviewer subagent** on the diff (`CLAUDE.md`, the phase doc and the diff only). Block only on real bugs or security holes; log everything else as issues.
- Every review summary starts with what was **not** read or checked.

## Truth
- Never call anything done, passing or deployed without evidence: a CI run, a log line, a commit. Say what was checked and how.
- **Never pre-fill the owner's test results.** A step the owner does not report is not done.
- After a merge or an owner action, update the status docs (`BUILD_STATE.md`, the phase doc, `OWNER_ACTIONS.md`) in the next PR (a slice PR that owns those files, or a docs-only status PR), so `main` never says "open" about something finished.
- If something could not be checked, write COULD NOT CHECK and why. Do not infer.

## PRs
- Every PR targets `main`. No stacked PRs. Never merge, never push to `main`, never force-push.
- Protected paths (`CLAUDE.md` rule 11) need the owner's review; say so at the top of the PR.
- A slice's next slice starts once the previous slice PR is merged and its "Your checks" results are in. A new phase starts only on the owner's word.

## When to ask the owner
Only for:
- a decision (scope, order, cost, security, architecture, or a rule conflict);
- an owner-only action (accounts, keys, merges, tags, phone checks);
- being stuck after 3 attempts.

Otherwise keep working.

## Zero-cost first
Owner rule, 2026-12-07 (ADR 0044). Before proposing anything that costs money (a paid account, a plan upgrade, paid CI minutes, a model run), list the free option first, then the paid one with its cost. If there is no free option, say so. The GitHub Actions budget stays at $0.

## How to talk to the owner
- Progress updates: 3 lines at most. No narration.
- Plain words. Assume the owner has not seen the code.
- Everything the owner must do goes into **one "Your checks" list** at the end of each slice (earlier only when blocked). The owner should never have to ask "what now?".
- **Never ask for keys, tokens or passwords.** Secrets go only into Railway and the owner's password manager. Check variable names only.
- After the owner sends results: verify them against logs or CI where possible, then give the next "Your checks" list or continue building.

### "Your checks" format (exactly this)
One step = one action. Never two actions in one step.

```
Step N: [one action only]
Where: [exact app/site > page > button, or the exact command to paste, in a code block]
You should see: [the exact expected result]
If not: [what to do or what to send back]
```

End the list with **"Send me back:"** and a template with a blank (`____`) for each result. Never fill in the blanks.

## Where records go
| Record | File |
|---|---|
| Owner decisions | `docs/phases/phase-NN.md`, "Owner decisions (date)"; process decisions also as an ADR |
| Architecture decisions | `docs/adr/NNNN-title.md` |
| Status | `docs/BUILD_STATE.md` |
| Owner steps | `docs/OWNER_ACTIONS.md` |
| Lessons and mistakes | `docs/LESSONS.md` |
| Comparison with other assistants (each phase gate) | `docs/security/comparison-log.md` |
| Findings that don't block | GitHub issues |
