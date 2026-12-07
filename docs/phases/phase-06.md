# Phase 6: Guardian monitor

Status: **built; at the gate (owner checks pending).** Step A #157, slice 1 #173, slice 2 #195, follow-ups #225, slice 3 #241, restore test in CI #272 (all merged). Track D (security and operations) of the parallel build (`docs/ROADMAP.md`, ADR 0019). The owner's approval of the roadmap on 2026-12-04 is the word to start this phase.
Milestone: `Phase 6 - Guardian Monitor` (#7). Step A issue: #137.
Base: `main` at `f9cb5d3`.
Release tag at completion: `v0.6.0` (proposed at the gate; the owner tags)

## How this phase is built
- Three slices, one PR each, every PR from the latest `main` and targeting `main` (never stacked). Reports go in the PR description.
- Scope is frozen at Step A (this file). A new idea, or a review finding that isn't a real bug or a security hole, becomes an issue for a later phase.
- **File ownership inside the phase:** this Step A PR creates this file. Slice 1 adds **no migrations** and does not edit this file (it may merge before or after the Step A PR; its results are in its PR). **Slice 2 owns** this file's Results section, the Phase 6 migrations and the Phase 6 rows in `docs/security/threat-model.md` and `docs/security/owasp-mapping.md`. Slice 3 adds nothing to those unless the owner's backup decisions need it, and says so in its PR.
- Track D never edits `BUILD_STATE.md`, `CHANGELOG.md`, `OWNER_ACTIONS.md`, `ROADMAP.md`, the master brief or another phase's doc; it asks the coordinator.
- Track D ADRs are numbered 0035-0039.
- `packages/guardian/` is a protected path: a PR that touches it says so in its first line, and the owner reviews it. Track D does not touch `services/executor` (built in Track A slice 4) or `.github/`.
- Slice 2 starts once the slice 1 PR is merged. Slice 3 starts once Phase 4's host design is decided (Track C, Phase 4 Step A) and the owner has made the backup decisions below.

## Goal
Make the running system watch itself and tell the owner, in plain words, when its own security is off: a command that audits the instance's security configuration, a monitor that watches the activity log for signs of attack or misuse, a regular security report in the app, and encrypted backups of the laptop host's data that can be restored. The Guardian only observes and tells; it never acts.

## Coverage: the brief's Phase 6 line, word by word
Master brief section 10, item 6 (quoted in full): "6. Guardian monitor, security report, backups, security self-audit command."

| Brief item | Slice | Issue | Notes |
|---|---|---|---|
| "Guardian monitor" | 2 | #143 | Code rules over the activity log; findings and a fixed-text push; no action tools |
| "security report" | 2 | #146 | In-app report (Settings → Security) and a weekly fixed-text push; built by code |
| "backups" | 3 | #150 | Waits on Phase 4's host design (ADR 0017: "Backups (Phase 6) target the laptop's database") |
| "security self-audit command" | 1 | #140 | `python -m jarvis_core.selfaudit`; read-only checks of the running instance |

Other brief text that names this work:
| Brief text | Where | How this phase covers it |
|---|---|---|
| Section 3, OpenClaw row: "security self-audit command; fast-patch policy" | Slice 1 (self-audit). Fast-patch policy: **not in the Phase 6 line** | The self-audit is slice 1. A fast-patch policy (how fast a security fix ships) is not in the Phase 6 line; shown to the owner as decision D6, not built here |
| Section 3, Meta Muse row: "Signed/locked config + integrity checks" | Slice 1, partly | The self-audit checks the config it can see (keys present and well-formed, deployed-environment rules, the policy gate's behaviour on canary actions, append-only triggers, the app's database role). **Signed config** is not in the Phase 6 line and is not built here (threat model: "Signed config comes later") |
| Section 7: "Guardian" in the agent organization; "L4 Guardian policy" | Existing (policy gate, Phase 0) | The policy gate is L4 already. The Phase 6 monitor is a code component under the Guardian, not a model-driven agent (decision D1) |
| Section 2 rule 6: "My data … is deleted when I disconnect a service" | Slice 3 | Backups must not keep deleted data forever: retention and the deletion receipt are decision D4 |
| Section 2 rule 7: "Security is enforced in code, not prompts" | All | Monitor rules, the report and the self-audit are code; no model call anywhere in Phase 6 (decision D1) |

## Scope

### Slice 1: security self-audit command (`phase-06/slice-1-self-audit`)
1. **#140 Security self-audit command** (`python -m jarvis_core.selfaudit [--json] [--url URL]`). Read-only checks of the running instance; each check reports `pass`, `warn`, `fail` or `skip` (could not check, with the reason) and a fixed-text reason and fix written in code. Exit code 1 if any check fails, else 0. It never prints a secret, a token, a key, message text or an owner id (counts only). Checks:
   - **Config:** the deployed-environment rules (`JARVIS_ENVIRONMENT` on Railway, https origins, a real RP id); encryption and name-hash keyrings present and well-formed; audit keys present when deployed; checkpoint path set, its directory not readable or writable by other users; migration URL split from the app URL; no `ANTHROPIC_*` variables and no admin API key; session lifetimes not above the defaults; jobs on (else the audit verification job never runs); push configured (else alerts can't reach the owner); bootstrap token removed once an owner exists.
   - **Database:** schema at the Alembic head; the app's role can't rewrite the audit log (reuses the startup check); append-only triggers present and enabled on both audit tables; every owner's audit chain verifies against the checkpoints (the existing check, read-only, writes nothing); owners with only one passkey or no unused recovery codes (lockout risk), as counts.
   - **Policy gate:** canary decisions on the shipped default policy: an unknown action is denied, payment, purchase and banking actions are denied whatever the policy says, an outbound action needs approval, an agent can't get `execute.*`.
   - **Exposure (HTTP probe of the running server, default `http://127.0.0.1:$PORT`):** every non-public route returns 401 with no session; framework docs and OpenAPI routes return 404; a foreign Origin gets no CORS grant; the security headers (CSP, `frame-ancestors 'none'`) are on `/app/`. Server not reachable: `skip`, never `pass`.
   - Security evals `evals/security/cases/self_audit.json`: every misconfiguration above is reported as `fail` (or `warn` where marked), each with a positive control (the fixed setup passes), and a leak case (output checked for every secret value, token and owner id).
   - ADR 0035 "Security self-audit command". `docs/security/` rows for this slice are written in slice 2 (file ownership above); slice 1's PR lists them.

### Slice 2: Guardian monitor and security report (`phase-06/slice-2-monitor-report`)
2. **#143 Guardian monitor.** A job (one process at a time, advisory lock, a cursor per owner over the activity log) that applies fixed rules in code to new audit entries and records **findings** (`security_findings`: `owner_id`, kind, severity, first and last audit seq, count, status; ids and counts only, no text). Rules (thresholds are settings with defaults, decision D3): sign-in failures in a burst; step-up failures; a recovery code redeemed or failed; a passkey added or a device revoked; the kill switch turned off; scope-guard blocks in a burst; model budget stopped; `audit.verify.failed`; a self-audit `fail` (decision D5). A finding raises a fixed-text push (`security_alert`: no details), at most once a day per kind per owner. Findings are written by code as audit entries too (rule 5). **The monitor has no action tools:** it never revokes, signs out, toggles the kill switch or changes settings; the app may offer the owner the existing controls next to a finding.
3. **#146 Security report.** An owner-only, read-only API and a Settings → Security screen: open findings, the owner's devices and sessions (counts and last use), recovery codes left, the audit chain status, the kill switch, model spend against the caps, and the instance's self-audit results (decision D2). A weekly fixed-text push (decision D5). Built by code from the database; no model call. Tested in the real web build under `/app` and on the iPhone at the gate.
   **Implementation note (2026-12-05, ADR 0036; scope unchanged):** findings and acknowledgements are stored as keyed entries in the activity log (`guardian.finding`, `guardian.finding.ack`) instead of a `security_findings` table, with the same fields (owner, kind, severity, first and last seq, count, status). The app's database role can insert rows into any ordinary table but can't produce a keyed activity-log entry, so a forged row can neither hide nor fake a finding. The monitor rescans a fixed window instead of keeping a cursor (a cursor row could be forged to skip entries). So slice 2 adds **no migration**. Model spend is in the report as one line; it also keeps its own section in Settings.
4. ~~Migration for `security_findings` and the monitor cursor~~ (none needed, see the note above); security evals `evals/security/cases/guardian_monitor.json` (each rule fires on its attack and stays quiet on its control; a forged finding or cursor row can't silence an alert; cross-owner isolation); ADR 0036 "Guardian monitor"; Phase 6 rows in `threat-model.md` and `owasp-mapping.md`; this file's Results.

### Slice 3: backups (`phase-06/slice-3-backups`; waits on Phase 4's host design and decision D4)
5. **#150 Backups and restore drill.** Encrypted backups of the laptop host's database and the audit checkpoint file (ADR 0017), a restore command into a fresh database that ends with the self-audit's audit-chain check passing, a restore drill in CI or the smoke test, retention per decision D4, backup runs and failures as audit entries and a fixed-text push on failure. ADR 0037 "Backups". Railway staging's own backups are out of scope (test data only).
   **Implementation note (2026-12-06, ADR 0037; scope unchanged):** per D4 (settled with Phase 4 D8), the encrypted dump, the checkpoint copy and the tested restore came from Track C (#148, merged in #196). Slice 3 adds:
   - the scheduled cycle (Windows Task Scheduler);
   - 7-day retention;
   - the off-site copy as a configured folder (**destination: owner decision D10 below; nothing leaves until it is set**);
   - monitoring through a read-only status file, with findings and the fixed push;
   - a self-audit check;
   - a no-plaintext restore drill (`verify-backup.sh`, owner-run monthly).

   "A restore drill in CI or the smoke test": the full backup-wipe-restore cycle is `infra/laptop/test-laptop-stack.sh` (#148). It isn't in CI yet; adding it is a `.github/` change, so it is shown to the owner (D11), not done here.

## Rules check (CLAUDE.md, all 13, against this phase's scope)
| # | Rule | This phase |
|---|---|---|
| 1 | Approval-first | Complies. Nothing here sends, posts or deletes. Alerts are fixed-text pushes to the owner's own devices (an existing kind of notification, like `audit_alert`). The monitor and the report have no action tools and propose nothing outward. **Backups to an off-laptop destination would copy data out of the system: decision D4, before slice 3** |
| 2 | No banks, payments, purchases | Complies. The self-audit checks that these stay denied; no code path is added |
| 3 | Gmail read + drafts only; Calendar app-created only | Not applicable: no Google scopes. (A later self-audit check of granted scopes is possible once Track A's OAuth lands; not in this phase's scope) |
| 4 | Scope guard | Complies. The monitor reads scope-guard blocks; it doesn't change them |
| 5 | Activity log written by code | Complies. Findings, report views, backups and restores are recorded by code. The monitor reads the log and never edits it; no model writes anything |
| 6 | Provenance | Complies. Every finding cites the audit entries (seq range) it came from; no model claims |
| 7 | Untrusted content quarantine | Not applicable: the monitor reads the activity log (ids and fixed action names written by code), never email or web text, and there is no model call |
| 8 | Secrets | Complies. The self-audit reports whether a secret is set and well-formed, never its value; output is checked for leaks in the evals. It doesn't read `.env` files. Backup encryption keys: decision D4 |
| 9 | Data-loss filter | Complies. No text leaves in alerts (fixed payloads); findings and reports hold ids and counts; nothing goes to a model |
| 10 | Multi-user ready | Complies. Findings and cursors have `owner_id`; another owner's finding returns 404. Instance-wide checks (config, database role) aren't owned by one user: who may see them is decision D2 |
| 11 | Protected paths | Slices may touch `packages/guardian/` (if monitor rules live there): such a PR says so at the top. `services/executor/` and `.github/` are not touched |
| 12 | No third-party plugin marketplaces | Complies. First-party code only; no new dependency planned (backups: `pg_dump` from the pinned Postgres image, decided in slice 3) |
| 13 | No public ports; auth everywhere; WebSocket Origin | Complies. The self-audit checks it from outside (HTTP probe). The report API needs a session (the route walk covers it). No new listener |

## Owner decisions needed
Recommendations first; the build follows the recommendation unless the owner says otherwise before the slice that needs it (D1-D3, D5 before slice 2; D4 before slice 3; D6 any time).
| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Is the Guardian monitor code-only, or does a model review the log? | (a) Code rules only, no model call. (b) Code rules plus a model summary | **(a).** No cost against the $5/day cap, no injection surface, deterministic tests; brief rule 7 "security is enforced in code" |
| D2 | Who sees instance-wide self-audit results in the app (multi-user, rule 10)? | (a) Only the first owner (the one who set up the instance). (b) Every account. (c) CLI only, never in the app | **(a)** until accounts have roles; other accounts see only their own findings |
| D3 | Monitor thresholds and alert rate | Defaults: 5 failed sign-ins or step-ups in 15 min; 3 scope-guard blocks in 1 h; every recovery, new passkey, device revoke, kill switch off, budget stop and audit failure is a finding; at most one push per kind per day per owner | **The defaults**, all settings |
| D4 | Backups (slice 3): destination, key, retention, disconnect = delete | Destination: (a) another disk or folder on the laptop, (b) an external drive, (c) cloud storage the owner holds (data leaves the laptop, encrypted). Key: a separate backup key the owner keeps offline (losing it loses the backups). Retention: (i) 7 days, stated on the disconnect receipt ("backups holding this data expire by date"), (ii) longer, with per-service keys deleted on disconnect | Decide at Phase 4's host design. Leaning **(a)/(b) + a separate offline key + (i) 7 days** |
| D5 | Security report cadence | Weekly push (Monday, the owner's morning) vs on demand only | **Weekly** fixed-text push plus on demand in Settings; the monitor also runs the config part of the self-audit daily and raises a finding on a `fail` |
| D6 | Fast-patch policy (brief section 3, not in the Phase 6 line) | Add to Phase 6, to Phase 11 (public release), or leave out | **Phase 11** (it is about shipping fixes to other people's instances) |

## Out of scope for Phase 6
- Any automatic response: revoking sessions or devices, turning on the kill switch, blocking an IP. The Guardian observes and tells; the owner acts with the existing controls.
- Model calls of any kind (decision D1).
- Signed config (brief section 3); a fast-patch policy (D6); checks of Google scopes (rule 3) before Track A's OAuth merges.
- #108 (re-anchor after a lost checkpoint file) and #109 (incremental checkpoint reads): existing audit-log follow-ups, not in the Phase 6 line. Restoring a backup re-creates the checkpoint file, so slice 3 may need #108; that is shown to the owner at slice 3, not built silently.
- Railway staging backups; production (deferred, Phase 0 owner decision).
- Native apps (Phase 9): the report is checked in the web build and as a Home Screen web app on the iPhone.

## Definition of done
Every issue: the ten items of `BUILD_PROMPT.md` section 2a, reported pass / fail / n/a in its slice PR. In addition, per slice:

| # | Item | Slice |
|---|---|---|
| 1 | Each self-audit check reports `fail` (or its marked `warn`) on its misconfiguration and `pass` once fixed, in the `self_audit` evals with a positive control per case | 1 |
| 2 | The self-audit never prints a secret value, token, key, message text or owner id: an eval sets known values and searches the text and JSON output for each, with a control that the search finds a planted value | 1 |
| 3 | The self-audit writes nothing (no audit entry, no checkpoint, no marker): row counts and the checkpoint file are unchanged after a run | 1 |
| 4 | The HTTP probe reports `skip`, never `pass`, when the server can't be reached; an unprotected route on a test app is reported `fail` | 1 |
| 5 | Run on staging by the owner (`railway ssh`): output pasted back, no `fail` left unexplained | 1 (owner) |
| 6 | Each monitor rule raises a finding and one push on its attack and none on its control; a forged finding or cursor row can't silence an alert; another owner's findings return 404 | 2 |
| 7 | The monitor and the report have no action path: an eval asserts no route or job in them changes sessions, devices, settings or the kill switch | 2 |
| 8 | Settings → Security checked in the real web build under `/app`, and on the iPhone at the gate (owner) | 2 |
| 9 | A backup restores into a fresh database and the restored audit chains verify; a tampered or wrong-key backup is refused; retention deletes on schedule | 3 |
| 10 | CI green, full tests and security evals pass with counts, smoke passes, a fresh-context review per slice, no attribution lines | 1, 2, 3 |

## Owner actions
1. Decisions D1-D6 above (D1-D3 and D5 before slice 2; D4 before slice 3).
2. Review and merge the Step A PR and each slice PR. Slice 2 may touch `packages/guardian/` (protected).
3. After slice 1 merges: run the self-audit on staging and send back the output (steps in the slice 1 PR's "Your checks").
4. After slice 2 merges: check Settings → Security on the iPhone.
5. Slice 3: the backup destination and key custody per D4.

## Owner decisions (2026-12-04)
- The roadmap (ADR 0019) starts this phase; Track D builds it. Backups wait on Phase 4's host design (coordinator brief, 2026-12-04).

## Owner decisions needed for slice 3 (2026-12-06)
| # | Decision | Options | Recommendation |
|---|---|---|---|
| D10 | Off-site destination for backups (D4 left it open) | A. A OneDrive folder (encrypted files only; $0). B. An external drive. C. S3-compatible storage with object lock (B2, R2; about $0-1 a month, an account and a key). D. None | **A**, set as `JARVIS_BACKUP_OFFSITE_DIR`; C later for immutability. Details in ADR 0037 |
| D11 | Run the full backup-and-restore test (`test-laptop-stack.sh`) in CI | A. A CI job on every push touching `infra/laptop/` (a `.github/` change, protected). B. The owner runs it monthly with `verify-backup.sh` | **A**: it is the only end-to-end proof that a backup restores |

## Owner decisions (2026-12-05, backups)
The owner chose the recommendations (relayed by the coordinator, 2026-12-05):
- **D10 = A:** the off-site copy goes to a OneDrive folder set as `JARVIS_BACKUP_OFFSITE_DIR`. Only the encrypted files are copied there. S3-compatible storage with object lock stays a later option.
- **D11 = yes:** `infra/laptop/test-laptop-stack.sh` (the full backup, wipe and restore cycle) runs in CI on changes to `infra/laptop/`. This is a `.github/` change, so it comes as a separate small PR for the owner's review, after this one merges.
- **D12 = yes:** the backup scripts join CLAUDE.md rule 11's protected paths and CODEOWNERS. The coordinator makes that PR.
- **Retention stays 7 daily, 4 weekly, 3 monthly.** Deleted data can therefore survive in backups for up to about 4 months, plus about 30 days in OneDrive's recycle bin.

## Owner decisions (2026-12-05, #199)
Refining D3 (the owner chose options (b) and (c), relayed by the coordinator):
- **Critical kinds** (`audit_check_failed`, `self_audit_failed`) push for every finding, with **no daily limit**.
- **Other kinds** may push again the same day when a later finding is **more severe or at least 3 times larger** than the one alerted, **capped at 3 pushes per kind per day**.
- Built in #225 (`monitor._should_push`), with evals `decoy-then-real-burst`, `same-size-repeat-no-second-push` and `critical-kind-no-daily-limit`, each with a control. Threat model and ADR 0036 updated.

## Owner decisions (2026-12-05)
The owner answered "All recommendations" for D1-D6 (relayed by the coordinator, 2026-12-05):
- **D1:** the Guardian monitor is code rules only, no model call.
- **D2:** instance-wide results (the self-audit) are shown only to the first owner, the account that set up the instance; other accounts see only their own findings.
- **D3:** the default thresholds: 5 failed sign-ins or step-ups in 15 minutes; 3 scope-guard blocks in an hour; every recovery, new passkey, revoked device, kill switch off, budget stop and activity-log failure is a finding; at most one push per kind per day per owner. All are settings.
- **D4:** settled with Phase 4 decision D8: Track C builds database dump and restore in Phase 4; Track D builds the schedule and the off-site copy in slice 3, after that.
- **D5:** a weekly fixed-text report push (Monday morning, the owner's time) plus the report on demand in Settings; the monitor runs the self-audit daily and raises a finding on a `fail`.
- **D6:** the fast-patch policy goes to Phase 11.

## Results

### Slice 1: security self-audit command (merged in #173, 2026-12-05; the full report is in the PR)
- `python -m jarvis_core.selfaudit [--json] [--url URL] [--no-probe]`: 12 config checks, 6 database checks in a read-only transaction, 10 policy-gate canaries, an HTTP probe of the running server (401 on every non-public route, no docs, no foreign CORS, CSP on `/app/`). An unreachable server or database is `skip`, never `pass`; exit 1 on any `fail`. ADR 0035.
- Evals: `self_audit.json`, 44 cases each with a control; switch-off runs per group. The smoke test runs the command against the live core.
- Fresh-context review: 2 blockers fixed (replica-only triggers passed; malformed audit keys crashed the command); the coordinator's re-review: 4 fixes (proxies ignored, unsafe methods without a body, guarded route list, zero routes = skip). Follow-ups #171, #172.
- Owner check (Your checks in #173): run it on staging. **Not yet reported.**

### Slice 2: Guardian monitor and security report (gate evidence, Definition of done tables and the review are in its PR)
- **#143** monitor (ADR 0036): every 5 minutes, one process at a time; fixed rules over the last 48 hours of the activity log, counting only entries whose hash verifies with the audit key; findings and acknowledgements as keyed `guardian.*` entries; a fixed-text `security_alert` push at most once a day per kind; the weekly `security_report` push; a daily self-audit on the first owner's log, a failure being a critical finding. No model call, no action path.
- **#146** report: `GET /security/report` (findings with status, devices, sessions, recovery codes left, the owner's chain verified on request, kill switch, model spend, the first owner's latest self-audit) and `POST /security/findings/{seq}/ack`; Settings, Security in the app with fixed text per kind.
- Evals: `guardian_monitor.json`, 22 cases each with a control (every rule, rescan, daily push limit, a failed push retried, events during an outage, forged finding, forged signal, forged acknowledgement, cross-owner, no action path, weekly push, daily self-audit). Switch-off runs: trust check off fails the 3 forged cases; rules off fails 18; daily limit off fails 1; dedupe off fails 3.
- Owner checks: Settings, Security on the iPhone at the gate.

### Slice 3: backups (gate evidence, Definition of done tables and the review are in its PR)
- **#150** (ADR 0037):
  - `backup-cycle.sh`: `backup.sh`; a shrink guard (a much smaller dump pauses all pruning and raises `backup_suspect`); the copy to the off-site folder only if configured (checksums verified there; the upload itself isn't checked); retention on every run, locally and off-site (7 daily, 4 weekly, 3 monthly, always the newest, stale partial files); `status.json` with times and codes only. One backup, restore or check at a time (a shared lock).
  - **Retention truth (coordinator review):** deleted data can survive in backups for up to about 4 months, plus OneDrive's recycle bin (about 30 days) if used, or longer while pruning is paused for a suspect backup. ADR 0037 states it for deletion receipts; **for the owner to confirm**.
  - `schedule-backup.ps1`: a daily task, runs after a missed start, current user, no admin; the owner runs it once.
  - `verify-backup.sh`: restore drill without plaintext.
  - The core mounts the backup folder read-only. The Guardian raises `backup_failed` once per cycle and `backup_stale` daily while no good backup is newer than 36 h, both on the first owner's log.
  - The self-audit has a `config.backups` check, and Settings, Security shows the last good backup and the off-site state.
- Tests: `test_backup_cycle.py` (10, a fake backup step), `test_backups.py` (14, the strict reader), `guardian_monitor.json` backup cases, `self_audit.json` backup cases.
- Decided 2026-12-05 (see Owner decisions, backups): D10 = OneDrive folder; D11 = the restore test in CI (its own `.github/` PR, next); D12 = the backup scripts become protected paths (coordinator's PR).

## Gate (prepared 2026-12-06)

### Definition of done
| # | Item | Status | Evidence |
|---|---|---|---|
| 1 | Each self-audit check fails (or warns) on its misconfiguration and passes once fixed | **Pass** | `self_audit.json`, 57 cases, each with a control (#173, #241, #285) |
| 2 | The self-audit never prints a secret | **Pass** | Planted-value search eval with a control (#173) |
| 3 | The self-audit writes nothing | **Pass** | Row-count and checkpoint eval (#173) |
| 4 | The probe says `skip` when the server is unreachable; an unprotected route fails | **Pass** | Probe evals (#173); smoke runs the command against the live core |
| 5 | Run on staging by the owner | **Owner step, not yet reported** | Gate step 1 below |
| 6 | Each monitor rule raises one finding and one push, none on its control; forged rows can't silence it; cross-owner 404 | **Pass** | `guardian_monitor.json`, 30 cases (#195, #225, #241, #257) |
| 7 | The monitor and report have no action path | **Pass** | No-action-path eval (#195) |
| 8 | Settings → Security in the web build; on the iPhone at the gate | **Web: pass. iPhone: owner step** | #195; gate step 2 below |
| 9 | Backup restores into a fresh database, the chains verify, tampered or wrong-key refused, retention on schedule | **Pass (CI)** | `test-laptop-stack.sh` in CI (#272); `test_backup_cycle.py` (20); `test_backups.py` |
| 10 | CI green, tests and evals with counts, smoke, a fresh-context review per slice, no attribution | **Pass** | Each slice PR |

### Known gaps
- **The staging self-audit run** (DoD 5) hasn't been reported.
- **Restore drill on the real laptop data:** CI restores test data. The real-data drill (`verify-backup.sh`) is the owner's monthly step, with the key from the password manager.
- **OneDrive upload:** the off-site copy is checked in the folder; whether OneDrive then uploads it is not checked (ADR 0037).
- **Retention:** deleted data can survive in backups for up to about 4 months, plus about 30 days in OneDrive's recycle bin (owner decision 2026-12-05).

### Gate steps for the owner
1. On staging, run the self-audit (`railway ssh`, then `python -m jarvis_core.selfaudit`) and send back the summary line, with any `fail` lines.
2. On the iPhone, open Settings → Security and check:
   - the findings show;
   - "Mark as seen" works;
   - the summary lines are there.
3. On the laptop:
   - run `bash infra/laptop/verify-backup.sh` once, with the backup key;
   - send back whether it ends with the table count.

