# Going public: the owner's checklist

**Done 2026-12-08: option (a)** (the existing repository was made public, history kept). Taking CI off the laptop runner (the step PR #426 proposed as a new step 12) was done via #476: CI is back on GitHub-hosted runners. Step 16 (GitHub Pages) was **skipped** by the owner: the privacy policy stays in the repository. Steps 14-15 **done** 2026-12-08: ruleset "main" requires `CI result`; secret scanning, push protection, Dependabot alerts and private vulnerability reporting are on (`docs/OWNER_ACTIONS.md` #1 and #13). Decisions: ADR 0044. The steps below are kept as a record.

Phase 11 slice 3 (#276), decisions D10 and D11, ADR 0039. Nothing here changes the repository by itself: every step is yours, in the order below. The repository stays private until step 13.

## What the scan found (2026-12-06)
`infra/scripts/prepublish-scan.sh` was run over a mirror of every ref: 83 branches, 107 pull-request refs (closed and unmerged included) and 2 tags.

| Check | Result | What to do |
|---|---|---|
| Secrets (gitleaks, 407 commits in every ref, with the reviewed `.gitleaksignore`) | **None** | Nothing |
| Files that should never have been committed | **10 planning notes in `_import/`** (commit `50b9762`, the "#130" commit). Still reachable from the branch `phase-03/129-parallel-plan` **and** from PR #130's ref, which GitHub keeps serving after the PR closed | Step 6 deletes the branch. The PR ref can't be deleted from the repository: decide in step 7 |
| Personal data in files, commit and tag messages and ref names (emails, phone numbers, home paths, tailnet names) | **Only test fixtures** (reserved or obviously fake domains and numbers, a data-loss filter test number, a fixture user name), plus GitHub's public support address in Dependabot commit messages. 11 binary files (icons, fonts) are listed for a look, not scanned. Your own values aren't checked until you list them (step 3) | Steps 3-5 |
| Railway host names | **Your staging hosts** (2 names) appear in `docs/BUILD_STATE.md`, `docs/OWNER_ACTIONS.md`, `docs/deploy.md` and ADR 0005, in 95 file versions | They become public. Every endpoint needs auth, so this is exposure of an address, not access. Optionally move staging to a new domain later |
| Commit emails | **1 address that isn't a GitHub no-reply address**, in 80 author or committer fields (70 commits on `main`, 2026-11-21 to 2026-12-06). It becomes public with the history | Steps 1-2 stop new ones (D11). The history keeps it unless you choose a fresh repository in step 7 |

**The scan's limit:** a commit that no ref points at any more (a deleted branch's, a web edit's) can still be fetched by its id from GitHub. No ref scan can see those. That matters only if something sensitive was ever pushed and later removed. Nothing in the reports above suggests it, but it can't be proven.

## Your checks

Step 1: Keep your email private on GitHub.
Where: github.com > your avatar > Settings > Emails > tick **Keep my email addresses private**, and note the `…@users.noreply.github.com` address shown there.
You should see: the no-reply address under the option.
If not: send back what the page shows (not your email).

Step 2: Use that address for commits in your checkout.
Where: PowerShell, in `D:\Projects\Jarvis`:
```powershell
git config user.email "<the no-reply address from step 1>"
```
You should see: no output.
If not: send the error.

Step 3: List your own values for the scan (never committed).
Where: WSL:
```bash
mkdir -p ~/.jarvis && nano ~/.jarvis/prepublish-personal.txt
```
Type one value per line: your full name, your email addresses, phone numbers, your tailnet name, your home town, anything else that must not be public. Save with Ctrl+O, Enter, Ctrl+X.
You should see: you're back at the prompt.
If not: send the error.

Step 4: Make a mirror of the repository.
Where: PowerShell (where `gh` is signed in):
```powershell
gh repo clone Gaurav-0704/Jarvis "$env:USERPROFILE\jarvis-mirror.git" -- --mirror
```
You should see: no error; the folder `jarvis-mirror.git` in your user folder.
If not: send the error.

Step 5: Run the scan.
Where: WSL, in your checkout:
```bash
bash infra/scripts/prepublish-scan.sh --mirror /mnt/c/Users/<you>/jarvis-mirror.git
```
You should see: gitleaks "no leaks found". Under "Paths and personal data" you should see:
- the 10 `_import/` paths;
- the fixture emails and the staging hosts by digest;
- any of your own values as `personal` lines.

It ends with "Needs review".
If not: send the summary lines (counts only; no values are printed).

Step 6: Delete the branch that holds the `_import/` files.
Where: github.com/Gaurav-0704/Jarvis > Branches > `phase-03/129-parallel-plan` > the bin icon.
You should see: the branch gone. (While you're there, delete other merged branches you don't need; they are all public otherwise.)
If not: send what the page shows.

Step 7: Decide how to go public (D10).
- **(a) Flip visibility.** Choose it if:
  - step 5 found no `personal` line you mind;
  - you're fine with PR #130's `_import/` planning notes being readable.

  They are build notes, and most were later published under `docs/`. Before flipping, you can ask GitHub Support to remove PR #130's ref.
- **(b) Fresh public repository** with one snapshot of `main` (no history, no PRs). Choose it if anything personal turned up in history, or you want the old email out.

  This repository stays private as the archive.

You should see: your choice.
If not: ask.

Step 8: Allowlist what you reviewed (option (a) only).
Where: WSL. For each reviewed digest line from step 5, add `<rule>:<digest>` (or `path:<path>`) to `~/.jarvis/prepublish-allow.txt`, then run step 5 again.
You should see: "Clean in every ref", or only lines you chose to accept.
If not: send the summary lines.

Step 9: Update the ruleset plan if you added CI jobs.
Where: nothing to run. The required checks in step 14 are the CI job names today (2026-12-08 list, with `Changed areas` and `CI result`: `docs/OWNER_ACTIONS.md` #1):
- `Python (ruff, mypy, pytest)`
- `Smoke test (core + fake model)`
- `Core image (build, run, probe)`
- `TypeScript (eslint, tsc, jest)`
- `Secret scan (gitleaks)`
- `Migrations on main unchanged`
- `Dependency audit (pip-audit, npm audit)`
- `Security evals`

You should see: the same names on a recent PR's checks.
If not: use the names the PR shows.

Step 10: Set the repository description and topics.
Where: repository page > About (gear icon). Description: "Self-hosted personal chief of staff: approval-first, your own computer, your own AI key". Topics: `self-hosted`, `personal-assistant`, `privacy`, `fastapi`, `expo`.
You should see: them on the repository page.
If not: send what the page shows.

Step 11: Check the README renders.
Where: the repository page, scrolled down.
You should see: the public README (what it never does, install, docs links).
If not: tell me what's wrong.

Step 12: Last scan, right before.
Where: step 4 into a new folder, then step 5 on it.
You should see: the same result as your review.
If not: stop, and send the summary lines.

Step 13: Make the repository public.
Where: Settings > General > Danger Zone > **Change visibility** > Public (for option (b): the new repository, after pushing the snapshot).
You should see: a "Public" label next to the name.
If not: send the message GitHub shows.

Step 14: Protect `main` (`OWNER_ACTIONS.md` #1).
Where: Settings > Rules > Rulesets > New branch ruleset. Name it `main`, enforcement **Active**, target **Default branch**. Rules:
- require a pull request, with **0** approvals and Code Owners review off;
- require status checks: the step 9 names;
- require branches to be up to date;
- block force pushes and deletions.

Under **Bypass list**, add the **Repository admin** role with **For pull requests only**. Then you can still merge a PR if a required check gets stuck or a CI job is renamed, but nobody (you included) can push to `main` directly.
You should see: the ruleset listed as Active.
If not: send what the page shows.

Step 15: Turn on GitHub's security features.
Where: Settings > Code security. Turn on:
- **Private vulnerability reporting**;
- **Secret scanning** and **Push protection**;
- **Dependabot alerts**.

You should see: each one "Enabled".
If not: send which one isn't.

Step 16: Publish the privacy policy (D9). **Skipped (owner, 2026-12-08):** no Pages site; the policy stays in the repository.
Where: Settings > Pages > Build and deployment > Deploy from a branch > `main`, folder `/docs` > Save. (`docs/_config.yml` excludes everything but the policy from the published site, so the other docs aren't put through Jekyll's templating.)
You should see: after a few minutes, the policy at `https://gaurav-0704.github.io/Jarvis/privacy-policy`, and no other page there.
If not: send what the Pages tab shows.

Send me back:
- Step 5 summary lines (counts only): ____
- Step 7 choice, (a) or (b): ____
- Step 8 result: ____
- Step 13 visibility label: ____
- Step 14 ruleset active (yes/no): ____
- Step 15 features enabled: ____
- Step 16 policy URL works (yes/no): ____
