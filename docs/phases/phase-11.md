# Phase 11: Public release readiness

Status (2026-12-08): **built; at the gate.** Step A #277, slice 1 #288, slice 2 #292, licences #294, laptop spend caps #293, slice 3 #304 (all merged). **Repository public since 2026-12-08** (`going-public.md` option (a)): steps 1-15 done, step 16 (Pages) skipped; CI on GitHub-hosted runners (#476, #466). The one owner step left for the gate is the release-signing key (Gate steps for the owner, 3-4). Track D (security and operations) of the parallel build (`docs/ROADMAP.md`, ADR 0019). The roadmap approval (2026-12-04) is the word to start this phase.
Milestone: `Phase 11 - Public Release` (#11). Step A issue: #273.
Base: `main` at `4923eee`.
Release tag at completion: `v0.11.0` (proposed at the gate; the owner tags). Making the repository public is a separate owner step after the gate, not part of any PR.

## How this phase is built
- **Slices:** three, one PR each, from the latest `main`, targeting `main`, never stacked. Reports go in the PR description. Phase 8 slice 2 comes first; this phase's slices follow it.
- **Frozen scope:** scope is frozen at Step A (this file). A new idea, or a review finding that isn't a real bug or a security hole, becomes an issue for a later phase.
- **File ownership:**
  - This Step A PR creates this file and ADR 0039.
  - Slice 1 owns `infra/laptop/install.sh` and `infra/laptop/update.sh` and their CI test.
  - Slice 2 owns `README.md`, `SECURITY.md`, `CONTRIBUTING.md`, `docs/self-hosting/` (except `going-public.md`) and `docs/privacy-policy.md`. It takes over the privacy policy draft that Phase 9 slice 4 writes (#266); there is one policy, not two.
  - Slice 3 owns `infra/scripts/prepublish-scan.sh` and `docs/self-hosting/going-public.md`.
- **Protected paths:**
  - Slice 1 touches the laptop backup and restore scripts only to call them, never to change them. Its CI test is a `.github/` change.
  - Slice 3's scan joins CI, which is also a `.github/` change.
  - Each PR says so at the top; the owner reviews.
- **Files Track D doesn't edit:** Track D never edits `BUILD_STATE.md`, `CHANGELOG.md`, `OWNER_ACTIONS.md`, `ROADMAP.md`, the master brief or another phase's doc; it asks the coordinator. This phase uses **ADR 0039**, the last free Track D number (0035-0038 are used; 0039 was free on `main` and in every open PR at `4923eee`).
- **Nothing outward:**
  - No step in this phase publishes anything, changes the repository's visibility, buys a domain, or submits anything to Google, Apple or Google Play.
  - Each of those is an owner step, with its cost stated first.

## Goal
Anyone can run their own instance from the public repository, with their own machine, their own AI key and their own Google project, and nobody's data passes through the owner. The repository can be made public without leaking a secret, a personal detail or a weak setting. The project states plainly what it collects (nothing), how security fixes ship, and under what licence.

## Coverage: the brief's Phase 11 line, word by word
Master brief section 10, item 11 (quoted in full): "11. Public release readiness (one-click deploy, BYO key, docs, license, privacy policy)."

| Brief item | Slice | Issue | Notes |
|---|---|---|---|
| "Public release readiness" | 3 | #276 | Secrets and personal data checked in every ref, including closed PRs (D10, D11). The owner's go-public steps are written down: branch protection (`OWNER_ACTIONS.md` #1), private vulnerability reporting, secret scanning and push protection |
| "one-click deploy" | 1 | #274 | One command on the person's own always-on machine (D1), not a hosted service. It installs the laptop-host stack (ADR 0017, 0031), creates the secrets, guides the person through joining their own tailnet and ends with the self-audit. A matching update command applies a release |
| "BYO key" | 1, 2 | #274, #275 | The person's own Anthropic Console key goes to the secrets folder through `init-secrets.sh`'s existing hidden prompt, never to the database or the repo (D2). Spend caps default low. The model is swappable per role (ADR 0007) |
| "docs" | 2 | #275 | A public README; a self-hosting guide; bring-your-own Google OAuth client (D5, D6); push options (D7); backups; how to update. Every variable is given by name only |
| "license" | 2 | #275 | MIT stays (D8). A third-party licence list for the Python and npm dependencies is generated and checked in CI |
| "privacy policy" | 2 | #275 | Phase 9 slice 4's draft (#266) is extended for self-hosting (D9). The operator of each instance holds the data; the project collects nothing; no telemetry, no phone-home |

Other text that names this work:
| Text | Where | How this phase covers it |
|---|---|---|
| Brief section 3, OpenClaw row: "fast-patch policy" | Phase 6 decision D6 moved it here | Slice 2: `SECURITY.md` states response times, supported versions and how a fix reaches other people's instances (D4). Releases are the only channel; there is no auto-update and no phone-home (D3) |
| Phase 9 decision D13: "anyone self-hosting builds the app with their own Firebase project (documented in Phase 11)" | Phase 9 doc (#268) | Slice 2 documents it. D7 decides what the public default is |
| Phase 9 decision D1 (b): "can follow at public release (Phase 11) if wanted" (a public association-file domain) | Phase 9 doc (#268) | D12. For other people's instances it can't work, because a store app's associated domains are fixed at build time. It stays an owner-only option |
| `OWNER_ACTIONS.md` #1: branch protection "deferred until the repo is public" | Owner actions | Slice 3 writes the exact steps; the owner applies them on going public |
| `OWNER_ACTIONS.md` #12: "While the Google app is in Testing, refresh tokens last 7 days" | Owner actions | D5 and D6: what self-hosters do, and whether the owner's own app moves out of Testing |
| Brief section 2 rule 6: "Your data is never used for training" (README: "Bring your own AI key") | README | The privacy policy and the README say whose key and whose account each call uses (the person's own) |

## Scope

### Slice 1: install and update (`phase-11/slice-1-install`; #274)
1. **`infra/laptop/install.sh`**, for Linux and WSL2 with Docker. It:
   - checks prerequisites (Docker, Compose v2, `age`, Tailscale), naming any that are missing;
   - asks for the instance name and the person's own tailnet host name, and writes the env file;
   - runs `init-secrets.sh`, which already asks for the Anthropic key (hidden, written with mode 0400, never echoed or logged), so the key is asked once;
   - guides the person through joining their own tailnet (their own Tailscale login and auth key; never automated, never in CI);
   - builds the image locally from the checked-out release (no registry; base images pinned by digest, as today), starts the stack and runs the self-audit;
   - prints the next steps: link a phone, connect Google (own client, D5) and schedule backups.

   It is idempotent and refuses to overwrite existing secrets.
2. **`infra/laptop/update.sh`:** fetches the named release tag and checks that it is on `main` and signed by a key whose fingerprint is pinned in the repository (D3), then builds locally. It takes a backup first (the backup scripts are called, never changed), migrates, restarts and runs the self-audit. It refuses to go to an older migration.
3. **CI:** install, update and self-audit on a fresh runner, with throwaway secrets and the Tailscale sidecar in check-only mode (like `test-laptop-stack.sh`). This is a `.github/` change, flagged.
4. **Deliberately not included:**
   - a hosted or "Deploy to Railway" button (D1);
   - an auto-updater (D3).

### Slice 2: public docs (`phase-11/slice-2-docs`; #275)
5. **`README.md` for the public:**
   - what it is;
   - what it never does (rules 1-3);
   - what you need (an always-on machine, Tailscale, an Anthropic key, a Google Cloud project for Gmail);
   - the install command;
   - cost guidance (Anthropic usage under the person's own spend caps; everything else free tiers).

   The assistant name stays a setting; no hard-coded name in user-facing text.
6. **`docs/self-hosting/` covers:**
   - install, link a phone and update;
   - the Anthropic key and spend caps (D2);
   - own Google OAuth client, step by step (D5), with the Testing-mode 7-day refresh limit stated;
   - push: Web Push by default, building your own native app with your own Firebase project and Apple team (D7, Phase 9 D13);
   - backups and the off-site folder (ADR 0037);
   - emergency calls with your own Twilio account (ADR 0038);
   - the kill switch, stop-all and the self-audit.
7. **`docs/privacy-policy.md`:** Phase 9 slice 4's draft, extended for self-hosting (D9). It is published as a static page (D9) because Google's consent screen and the app stores need a URL. It covers the software and the owner's own instance. An operator whose own Google app needs a policy URL (D6 (b)) is the controller of their instance's data and publishes their own; the docs give a template.
8. **`SECURITY.md`:** private vulnerability reporting, supported versions, response times and the fast-patch policy (D4). **`CONTRIBUTING.md`:** the approval-first rules and protected paths, for outside contributors.
9. **Third-party licences:** a generated list (`THIRD_PARTY_LICENSES.md`) and a CI check that no dependency has a licence incompatible with MIT (D8), added to the existing dependency-audit job (`.github/`, flagged).

### Slice 3: pre-publication checks (`phase-11/slice-3-prepublish`; #276)
10. **`infra/scripts/prepublish-scan.sh`** scans:
    - every ref, not only `main`: all branches, tags and `refs/pull/*/head` fetched from GitHub;
    - with gitleaks, as CI does today, plus a personal-data pattern list: phone numbers, email addresses other than the project's, the owner's local paths, tailnet names, Railway service names and staging URLs.

    It reports by file, commit and ref, never printing the matched value. **Its limit:** GitHub can still serve a commit by its SHA after every ref to it is gone (a deleted PR branch, a web edit). No ref scan can see those, so "clean" means "clean in every ref", and D10 says so. Run in CI on `main` (`.github/`, flagged) and by the owner once before going public.
11. **`docs/self-hosting/going-public.md`:** the owner's checklist.
    - The scan result.
    - The fix for anything found (D10).
    - Branch protection (`OWNER_ACTIONS.md` #1).
    - Private vulnerability reporting, secret scanning and push protection.
    - Dependabot alerts.
    - The repository description and topics.
    - The decision between flipping visibility and publishing a fresh repository (D10).
    - The commit-email question (D11).
12. **Public-content review:** every doc that names the owner's setup (`BUILD_STATE.md`, `OWNER_ACTIONS.md`, `LESSONS.md`, phase docs) is read for personal details. Each finding goes to the coordinator, who decides with the owner what changes; Track D doesn't edit those files.

## Rules check (CLAUDE.md, all 13)
| # | Rule | This phase |
|---|---|---|
| 1 | Approval-first | Complies. No new action, and nothing leaves the system. No telemetry and no update check, so an instance never calls the project (D3). Going public is the owner's own step |
| 2 | No banks, payments, purchases | Complies. Costs are the person's own accounts (Anthropic, Twilio, a domain if they choose one); no payment code |
| 3 | Gmail and Calendar scopes | **Applies.** Public users bring their own Google OAuth client with the same read and compose scopes (D5). Google's verification of restricted scopes is avoided, not worked around: nobody's Gmail passes through an app the owner publishes (D6) |
| 4 | Scope guard | Not applicable (no agent change) |
| 5 | Activity log written by code | Complies. No change to the activity log; install and update never write to it |
| 6 | Provenance | Not applicable |
| 7 | Untrusted content quarantine | Not applicable |
| 8 | Secrets | **Applies.** The install takes the key with hidden input and writes it only to the secrets folder (0400). The pre-publication scan covers every ref, including closed PRs (D10). No secret appears in docs, by value or by example (names only) |
| 9 | Data-loss filter | Complies. Unchanged; the scan's output names files and commits, never matched values |
| 10 | Multi-user ready | Complies. Each instance is one operator's; multi-user within an instance is unchanged. The docs explain that the operator holds every user's data |
| 11 | Protected paths | Slices 1 and 3 add CI jobs (`.github/`), and slice 1 calls the protected backup scripts. Each PR says so; the owner reviews |
| 12 | No third-party marketplaces | Complies. No plugin store, no one-click app catalogue; the install pulls only this repository and pinned images |
| 13 | No public ports; auth everywhere | Complies. The supported install is tailnet-only (D1). A public static site, if the owner wants one (D9, D12), serves fixed files only and is not an instance |

## Owner decisions needed
Recommendations first. The build follows them unless the owner says otherwise before the slice that needs them (D1-D3 before slice 1; D4-D9 and D12 before slice 2; D10-D11 before slice 3).

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | "One-click deploy": what it means | (a) **One command on the person's own always-on machine** (the laptop-host stack, ADR 0017), tailnet only. (b) A "Deploy to Railway" template button: truly one click, but the data lives on a cloud host, the instance has a public URL, and it has a monthly hosting bill (the current price checked before anyone is told a figure). (c) Both | **(a).** It matches how the owner runs it, keeps rule 13, and nobody's data leaves their machine. (b) can follow later as a separately reviewed option, with its trade-offs stated |
| D2 | Bring your own key: where it lives | (a) **Asked once by the install, stored in the secrets folder** (like every other secret). (b) Entered in the app's Settings and stored sealed in the database (needs a step-up route and a migration) | **(a).** No new code path that handles a key, no key in the database, and it is replaced the same way as other secrets (`set-secret.sh`) |
| D3 | How updates reach other people's instances | (a) **Release tags only, signed**: people watch the repository's releases; the owner signs release tags (an SSH or GPG key; set up once, an owner step) and `update.sh` applies a tag only if it is on `main` and its signature matches the fingerprint pinned in the repo. No image registry: each instance builds locally. No phone-home. (b) An opt-in in-app "update available" check against GitHub's releases API through a new egress purpose. (c) Auto-update | **(a).** An instance never contacts the project. (b) can be added later as opt-in. (c) runs code nobody reviewed on someone else's server |
| D4 | Fast-patch policy (from Phase 6 D6) | Response times for a reported vulnerability: acknowledge within **3 days**; critical fix within **7 days**; high within **30 days**; others in the next release. Supported versions: **the latest release only**. Channel: a GitHub security advisory plus a release whose notes name the fix and the minimum safe version. | **These figures** for a single maintainer, stated as targets, not guarantees. Publish them in `SECURITY.md` |
| D5 | Google for public users | (a) **Each self-hoster creates their own Google Cloud project and OAuth client** (step-by-step guide), with themselves as test user. (b) The owner publishes one verified app that every instance uses | **(a).** Each instance has its own redirect URI on its own tailnet name, so one shared client can't serve them. The client secret would have to ship to everyone. Gmail read and compose are restricted scopes, whose verification includes a paid third-party security assessment, renewed yearly (Google's current terms re-checked at slice 2). (a) keeps each person's mail between them and Google |
| D6 | The 7-day refresh tokens in Testing | (a) **Stay in Testing and reconnect weekly** (as the owner does now). (b) Publish the person's own app "In production" without verification for personal use (unverified-app screen, user cap; Google's current rules re-checked at slice 2, not assumed here). (c) Verify | **(a) as the documented default**, with (b) described as an option once its current rules are confirmed. Same answer for the owner's own app |
| D7 | Push for public users (Phase 9 D13) | (a) **Web Push from each instance** (its own VAPID keys, already built) to the installed web app, on iPhone as a Home Screen web app; native builds only for people who build their own app with their own Firebase project and Apple team. (b) A push relay the owner runs for other instances (a hosted service). (c) Store builds with the owner's Firebase project for everyone | **(a).** No hosted service, and no other instance depends on the owner. (b) is against the self-hosted model. (c) would route every instance's push through the owner's project |
| D8 | Licence | (a) **Keep MIT** (current). (b) Apache-2.0 (adds a patent grant). (c) AGPL-3.0 (forces hosted forks to share changes) | **(a).** Simple and already chosen. Add a third-party licence list and a CI check against incompatible licences (slice 2) |
| D9 | Where the privacy policy is published | (a) **A static GitHub Pages page from this repository** (fixed files, no instance behind it). (b) A page on a domain the owner buys. (c) Only in the repository | **(a).** Google's consent screen and the stores need a public URL. It's free and is part of the public repository, no new service. (b) if the owner buys a domain later (D12). **D9 deferred 2026-12-08: no Pages site; policy stays in the repo** (ADR 0044). |
| D10 | How the repository becomes public | (a) **Flip visibility** after a clean scan of every ref, including closed PRs (closed PRs' commits stay reachable on GitHub). (b) Publish a fresh repository with a clean snapshot (new history) if the scan finds anything that can't be removed. Rewriting history in place is not an option (no force-push, CLAUDE.md) | **(a) if the scan is clean; (b) otherwise.** A clean scan covers every ref; commits GitHub still serves by SHA with no ref (deleted PR branches) can't be scanned, which favours (b) if anything sensitive was ever pushed and later removed. The scan runs first (slice 3). #130's closed PR is checked in particular: it once committed the owner's local `_import/` files |
| D11 | Commit email addresses | Every commit's author email becomes public with the history. (a) Switch future commits to GitHub's no-reply address now, and accept that history keeps the current one. (b) Use (b) of D10 to start clean | **(a)** unless D10 goes to (b) for another reason. The owner sets it in GitHub's email settings and the local git config |
| D12 | Public association-file domain (Phase 9 D1 (b)) | (a) **Not at public release**: native passkey ceremonies stay in the browser sheet (Phase 9 D1 (a)). (b) The owner buys a domain for their own native app. It can't help other people's instances: a store app's associated domains are fixed at build time | **(a).** It would change nothing for public users. If the owner wants in-app prompts for their own app later, (b) is a separate decision with a domain cost |

## Out of scope for Phase 11
- Making the repository public, buying a domain, submitting to stores or to Google verification: owner steps, after the gate.
- A hosted service of any kind: hosted instances, a push relay, telemetry, an update server (D1, D3, D7).
- A Railway deploy button (D1 (b)); a Windows-native installer (the install runs in WSL2).
- Phase 10 federation; Phase 9 store submission.

## Definition of done
Every issue: the ten items of `BUILD_PROMPT.md` section 2a, reported pass / fail / n/a in its slice PR. In addition:

| # | Item | Slice |
|---|---|---|
| 1 | `install.sh` on a fresh Linux runner brings up a working instance, with the self-audit passing and no secret in logs, env files or the database. A second run changes nothing. `update.sh` backs up first and refuses a downgrade (tested in CI) | 1 |
| 2 | Someone who isn't the owner could install it from the README and `docs/self-hosting/` alone, without asking: checked by a fresh-context reviewer following the docs | 2 |
| 3 | The privacy policy, `SECURITY.md` (with D4's figures) and the third-party licence list exist. The licence check runs in CI | 2 |
| 4 | Every variable in the docs is named, never given a value. No hard-coded assistant name in user-facing text | 2 |
| 5 | The pre-publication scan covers every ref, including `refs/pull/*`, and prints no matched value. It is clean, or each finding has the owner's decision (D10) | 3 |
| 6 | The owner's go-public checklist is complete and in the repo. The owner applies it at the gate, not before | 3 |
| 7 | CI green, full tests and security evals pass with counts, smoke passes, a fresh-context review per slice, no attribution lines | 1, 2, 3 |

## Owner actions
1. Decisions D1-D12 above. Before slice 1: create a release-signing key (SSH or GPG) and give Claude its public fingerprint only (D3).
2. At the gate: **ready to publish later, nothing public now.** Review the scan result, choose D10 (a) or (b) and set the commit email (D11) (`going-public.md` steps 1-8). **Done 2026-12-08:** option (a).
3. Only when you decide to go public, later: make the repository public, apply branch protection (`OWNER_ACTIONS.md` #1), turn on the security features and GitHub Pages for the privacy policy (D9) (`going-public.md` steps 9-16). Done 2026-12-08 (option (a)); the Pages step was skipped. **D9 deferred 2026-12-08: no Pages site; policy stays in the repo** (ADR 0044).
4. Review and merge each slice PR (protected paths: `.github/` in slices 1-3).

## Owner decisions (2026-12-06)
**D1-D12: all recommendations accepted** (the owner, relayed by the coordinator, 2026-12-06). ADR 0039 is accepted.
- **D1:** deploy is one command on the person's own machine, tailnet only; no deploy button.
- **D2:** the Anthropic key is asked once by `init-secrets.sh` and kept in the secrets folder.
- **D3:** updates come only as owner-signed release tags, checked by `update.sh` (on `main`, signature matches the pinned fingerprint) and built locally. No phone-home, no registry, no auto-update.
- **D4:** security reports are acknowledged within 3 days; critical fixes ship within 7 days and high within 30; only the latest release is supported. Fixes are announced by a GitHub security advisory plus a release.
- **D5:** each self-hoster uses their own Google Cloud project and OAuth client.
- **D6:** reconnecting weekly in Testing is the documented default; unverified "In production" is offered as an option once Google's current rules are confirmed.
- **D7:** Web Push from each instance; native builds only for people who build their own app; no push relay.
- **D8:** MIT stays, with a third-party licence list and a CI check.
- **D9:** the privacy policy is a static GitHub Pages page; operators publish their own for their own Google app. **D9 deferred 2026-12-08: no Pages site; policy stays in the repo** (ADR 0044).
- **D10:** the repository goes public by flipping visibility after a clean scan of every ref, or as a fresh repository if anything can't be removed.
- **D11:** future commits use GitHub's no-reply address.
- **D12:** no association-file domain at public release.
- Owner step before slice 1: a release-signing key; only its public fingerprint is shared.

## Results

### Slice 1: install and update (gate evidence and the review are in its PR)
- **`infra/laptop/install.sh`**, in one command:
  - checks the prerequisites;
  - writes `~/.jarvis/laptop.env` from the tailnet name (asked once, validated, never overwritten);
  - builds the image locally;
  - makes the secrets through `init-secrets.sh` (the Anthropic key is asked once, hidden, D2);
  - starts the stack until the core is healthy;
  - runs the self-audit and prints the next steps.

  Rerunning changes nothing. The Tailscale login stays the person's own step (printed, never automated).
- **Self-audit on a fresh install** (checked in WSL): 18 pass, 1 warn, 1 fail, 5 skip. The fail is `config.backups` (no backup exists yet), which `install.sh` explains. The warn is `config.database_roles`, by design (only the `migrate` service holds the owner's database URL). DoD item 1's "self-audit passing" therefore means "no failure except the first backup".
- **`infra/laptop/update.sh vX.Y.Z`** (D3):
  - It checks the tag's SSH signature against `infra/release/allowed_signers`, copied from the installed version before anything changes, so a tag can't bring its own key. PGP and X.509 verification are switched off, so no key in a local gpg keyring can stand in.
  - The signed tag's own name must be the one asked for: a remote can't serve another signed tag under this name.
  - It requires the tag's commit to be on `main`, refuses downgrades and refuses local changes.
  - It backs up first, then builds from a `git archive` of the verified commit (stray or planted files in the checkout never reach the image). It adds new secret files, restarts, runs the self-audit, and moves the checkout to the verified commit by id.

  `--check-only` verifies without changing anything. The key list ships empty: no release can be applied until the owner's release key is pinned (owner step).
- **Tests: `infra/laptop/test-install-update.sh`**, run in CI by the laptop-stack workflow:
  - Install: a fresh install is healthy with secrets at 0400; no secret file's contents appear in the output (checked value by value, with a typed dummy key); a second run changes nothing; a malformed tailnet name is refused.
  - Update: a signed, newer release on main is accepted. Refused are an unsigned tag, an unknown key, a tag whose commit pins its own key, a PGP-signed tag, a signed tag served under another name, a tag off main, a downgrade, a malformed name, local changes and an empty key list.
  - Also refused: a tag of a tag, a tag of a tree. A matching local tag is kept. A different local tag, or a bad tag the remote served once, is deleted on refusal, so the genuine tag gets through on the next run (coordinator review).
  - The full update run, with stub `docker`, backup and secrets:
    - the backup comes before the restart (migrations);
    - a failed restart or self-audit exits non-zero with "update incomplete: restore from the pre-update backup", and the checkout doesn't move;
    - on success, the checkout moves to the release.
  - Switching off the signature, trusted-key, tag-name, main, downgrade, refused-tag deletion and failed-restart checks each fails a test.
  - Not covered in CI: a real update of a running stack (backup, build, restart against Docker). It is the owner's step at the gate with the first signed release.

### Slice 2: public docs (gate evidence and the review are in its PR)
- **Repository front:**
  - `README.md` for the public: what it is, what it never does, what you need and what it costs, install, links;
  - `SECURITY.md` with the fast-patch policy (D4): acknowledge within 3 days, critical within 7, high within 30, latest release only, advisory plus a signed release;
  - `CONTRIBUTING.md`: the rules a change must keep, protected paths, the checks.
- **`docs/self-hosting/`:**
  - install, phone and updates;
  - the AI key and spend caps (D2);
  - your own Google client step by step, with the 7-day Testing limit (D5, D6);
  - Web Push by default and your own native app (D7, Phase 9 D13);
  - backups and how long deleted data survives;
  - safety switches and the self-audit.
- **`docs/privacy-policy.md`:** the one policy (D9), written here because Phase 9 slice 4 (#266) hadn't written its draft yet. Phase 9 slice 4 reuses it.
  - It covers what the software stores on the operator's computer and what leaves it, per recipient and only when turned on.
  - It includes Google's Limited Use statement, and keeping and deleting data.
  - Publishing it on GitHub Pages is the owner's step at going public (slice 3 checklist). **D9 deferred 2026-12-08: no Pages site; policy stays in the repo** (ADR 0044).
- **Not in this PR (flagged):**
  - the third-party licence list and its check (scope item 9): its own PR, #294 (a repo test, no `.github/` change);
  - the laptop stack didn't pass the spend-cap variables to the core: fixed in #293 (#291), and the AI-key page says how to set them.

### Slice 3: pre-publication checks (gate evidence and the review are in its PR)
- **`infra/scripts/prepublish-scan.sh`** mirrors every ref, including `refs/pull/*` (or takes `--mirror PATH`), then runs:
  - gitleaks at the pinned image digest over all of them;
  - **`infra/scripts/prepublish_scan.py`** (standard library only), which checks:
    - paths that should never be committed (`_import/`, `.env`, keys, credentials files), at **every** path a blob was committed at (an empty `.env` shares its blob with every empty file);
    - personal data in files (UTF-16 included) and in commit and tag messages and ref names: emails outside reserved and no-reply domains, phone numbers in international and North American forms outside the 555 range, home paths (Windows in any case, macOS, Linux, WSL), tailnet names, Railway hosts;
    - binary and large files listed by path (gitleaks still scans them);
    - the owner's own values from a local, never-committed list.

  It counts author emails by kind. It prints no matched value, only digests, paths and blob ids. The allowlist is local too (`~/.jarvis/prepublish-allow.txt`): a digest of a real email or number in a public file would let anyone confirm a guess.
- **Tests:** `tests/repo/test_prepublish_scan.py` (20) plants each kind on a side branch: an empty `.env` sharing a blob, a UTF-16 file, a binary, a phone number only in a commit message, and the phone and home-path forms.
  - Every kind is found, and the documented placeholders on `main` are not (control).
  - No value is printed.
  - The allowlist makes it pass, and `--paths-only` checks paths only.
- **Scan of the real repository (2026-12-06), every ref:**
  - no secrets;
  - the `_import/` notes (commit `50b9762`) still reachable from a branch and PR #130's ref;
  - only test fixtures as personal data (and GitHub's support address in Dependabot messages);
  - the staging Railway hosts in four docs;
  - one non-no-reply commit email (80 fields).

  Each one, with the owner's step for it, is in `docs/self-hosting/going-public.md`.
- **`docs/self-hosting/going-public.md`:** the owner's 16 steps.
  - The scan with your own values, deleting the branch, and the D10 choice: flip, or a fresh repository.
  - The no-reply email (D11), the visibility change, and the `main` ruleset with today's CI check names (`OWNER_ACTIONS.md` #1).
  - Private vulnerability reporting, secret scanning, push protection, Dependabot, and GitHub Pages for the privacy policy (D9). **D9 deferred 2026-12-08: no Pages site; policy stays in the repo** (ADR 0044).
- **No CI job:** the meaningful scan needs the owner's local lists. CI covers the scanner through its tests. A paths-only CI run would fail on PR #130's ref until the owner decides D10, so it isn't added.

## Gate (prepared 2026-12-06)

### Definition of done
| # | Item | Status | Evidence |
|---|---|---|---|
| 1 | `install.sh` works on a fresh runner with no secret leaked; a rerun changes nothing; `update.sh` backs up first and refuses a downgrade | **Pass** (the self-audit's first-backup failure is expected on a new install, see Results, slice 1), **with one owner step** | `test-install-update.sh` in CI covers the install, the update's checks and the update flow with stub Docker (#288). The self-audit has no failure except the first backup. A real update of a running stack waits for the first signed release (gate step 4) |
| 2 | A non-owner could install from the README and `docs/self-hosting/` alone | **Partial** | A fresh-context reviewer fact-checked every page against the code and its 6 findings were fixed (#292). Nobody has yet installed on a clean machine by following only the docs (gate step 5) |
| 3 | Privacy policy, `SECURITY.md` with D4's figures, licence list with a check in CI | **Pass** | #292; #294 (a repo test in CI) |
| 4 | Variables named, never given; no hard-coded assistant name in user-facing text | **Pass** | Docs review (#292) |
| 5 | The scan covers every ref, prints no value; clean or each finding decided | **Scan: pass. Decisions: owner step** | #304, 20 tests. The results and the D10 choice are in `going-public.md` |
| 6 | The go-public checklist is complete and in the repo | **Pass** | `docs/self-hosting/going-public.md`, 16 steps (#304) |
| 7 | CI green, tests and evals with counts, smoke, a fresh review per slice, no attribution | **Pass** | Each PR |

### Known gaps
- **No release can be applied yet:** `infra/release/allowed_signers` ships empty until the owner's release key is pinned (the coordinator holds the owner steps for the first release).
- **PR #130's ref still holds the `_import/` notes.** Delete the branch, then choose D10 (flip visibility, or a fresh repository). D10 decided 2026-12-08: option (a), the existing repository made public with its history.
- **The staging Railway host names** appear in four docs and become public with them. Every endpoint needs auth.
- **One commit email** that isn't a no-reply address is in history (70 commits on `main`). D11 stops new ones.
- **A commit that no ref points to** can still be fetched from GitHub by its id. No ref scan sees it.
- **There is no CI job for the pre-publication scan:** the meaningful scan needs the owner's local lists.

### Gate steps for the owner
1. Work through `docs/self-hosting/going-public.md` steps 1-8 (email, scan, branch, D10), and send back the step 5 summary and the step 7 choice. **Done 2026-12-08** (option (a)).
2. Do the remaining steps (9-16) only when you decide to go public. Nothing needs to be public for the gate. **Done 2026-12-08:** steps 9-15 done, step 16 skipped.
3. When the coordinator sends the release-key steps:
   - create the key;
   - send back the public key line and the fingerprint;
   - merge the pinning PR.
4. After the first signed release, run on the laptop:
   - `bash infra/laptop/update.sh --check-only <tag>`;
   - then the update itself;
   - send back the last lines.
5. Optional, recommended before going public: someone else, or you on a spare machine, installs from the README alone, and notes anything unclear.

