# Roadmap: Phases 3 to 11 in parallel tracks

Owner decision, 2026-12-04 (ADR 0019). Target: every phase of `docs/master-brief.md` section 10 built, tested, reviewed and running on staging by **2026-12-11**, with buffer to **2026-12-13** (New York time). App Store and Play Store reviews may finish later; that is outside the build.

This approval is the owner's word to start each phase below in this order. Scope is still the master brief; any change is shown side by side and waits for the owner (`docs/OPERATING_MODEL.md`).

## Sessions
| Session | Builds, in order | Waits on |
|---|---|---|
| **Coordinator** | No feature code. Step A checks for each phase, re-reviews every track PR, keeps the status docs, sends the owner's "Your checks", restarts stopped tracks | n/a |
| **Track A: Google** | Phase 3 slice 3 → slice 4 → slice 5 → fix slice → Phase 3 gate (`v0.3.0`) → Phase 9 native apps | Google OAuth client (live tests only). Phase 9 needs no store account (owner decision 2026-12-05) |
| **Track B: Agents** | Phase 5 Business CEO and the Board → Phase 7 Engineering department | Phase 7 needs slice 4's executor merged |
| **Track C: Laptop** | Phase 4 laptop host, outbound relay, pairing (redesign at Step A, ADR 0017) → Phase 10 federation | Owner decisions on the relay (Phase 4 Step A) |
| **Track D: Security and operations** | Phase 6 Guardian monitor, security report, self-audit, backups → Phase 8 emergency calls → Phase 11 public release readiness | Phase 6 backups need Phase 4's host design; Phase 8 needs the executor and Twilio |

## Target days (New York)
| Day | A | B | C | D |
|---|---|---|---|---|
| Dec 4 night | Slice 3 | Phase 5 | Phase 4 Step A and decision list | Phase 6 |
| Dec 5 | Slice 3 → slice 4 | Phase 5 | Phase 4 build | Phase 6 |
| Dec 6 | Slice 4 → slice 5 | Phase 5 gate | Phase 4 | Phase 6 gate |
| Dec 7 | Fix slice, Phase 3 gate | Phase 7 | Phase 4 gate | Phase 8 |
| Dec 8 | Phase 9 | Phase 7 | Phase 10 | Phase 8 |
| Dec 9 | Phase 9 (store-ready builds, no submission) | Phase 7 gate | Phase 10 | Phase 8 gate → Phase 11 |
| Dec 10 | Phase 9 gate | review fixes | Phase 10 gate | Phase 11 |
| Dec 11 | Final gate on everything | | | Phase 11 gate |
| Dec 12-13 | Buffer | | | |

## Owner decisions (2026-12-05)
- **No App Store or Play Store enrollment or publishing now.** The owner uses the whole app for months first; enrollment and submission come after that, as owner steps.
- Phase 9 (native apps) and Phase 11 (public release readiness) still build everything needed to publish: EAS build profiles for iOS and Android, app icons, splash, bundle ids, permissions text, store listing text and screenshots, privacy policy, data-safety and privacy-label answers, and a written submission checklist. The Phase 9 gate is "ready to submit", not "submitted".
- Until enrollment: the owner uses the web app on the iPhone (Add to Home Screen, Web Push); Android is tested with a directly installed build (APK), which needs no Play account. An iOS native build can't be installed on the owner's iPhone without the Apple account, so iOS native checks wait for enrollment and are listed as such at the gate.

## Owner decisions (2026-12-06)
- **No publishing and no store enrollment now** (no Apple Developer Program, no Google Play, no public release). This replaces the 2026-12-06 Apple enrollment "yes". The priority is a fully working app for the owner's daily use: the iPhone Home Screen web app and the laptop host. Phases 9 and 11 stop at "ready to publish later" (store-ready files and a checklist), with no paid accounts. Native iOS checks wait for enrollment.
- **Phase 8: no telephony for now** (no Twilio, no Google Voice). Emergency alerts are repeated push notifications, plus a Settings note on letting them through iPhone Focus modes. Twilio calling stays built but switched off until the owner asks.
- **New Phase 12: UI redesign**, after every other phase: change the whole look to a modern style (for example 3D or animated, or the latest design practice) and make the app easier to use. Its Step A offers the owner options before any build.

1. **Own session, own worktree, own branches.** Branch `phase-NN/slice-N-<slug>` from the latest `main`; every PR targets `main`; never stacked, never force-pushed, never merged by a session.
2. Read `CLAUDE.md`, `docs/OPERATING_MODEL.md`, `docs/BUILD_PROMPT.md`, `docs/master-brief.md`, this file and the phase doc before each slice. Step A per phase: coverage table and rules check, then the phase doc `docs/phases/phase-NN.md`.
3. **File ownership.** A track owns its phase docs and its code. Only the coordinator edits `BUILD_STATE.md`, `CHANGELOG.md`, `OWNER_ACTIONS.md`, `ROADMAP.md` and the master brief. A track that needs one of them asks the coordinator.
4. **Shared code.** The executor (`services/executor`) is built in Track A slice 4. Tracks B and D don't touch it before that merges. A change to a shared module (`packages/agents` gateway, `packages/guardian`, auth) is named in the PR's first line.
5. **Migrations.** Before opening a PR, merge the latest `main` in. If Alembic has two heads, fix the new revision's `down_revision` in a new commit.
6. **Protected paths** (`packages/guardian/`, `services/executor/`, approval and permission code, `.github/`, `CLAUDE.md`): the PR says so at the top; the owner reviews.
7. **Each slice ends with:** the Definition of done table, CI green, a fresh-context reviewer subagent (block only on real bugs or security holes; the rest become issues), and a PR. The coordinator re-reviews before telling the owner a PR is safe to merge.
8. **Model spend:** real-model evals fit the $5 daily cap; tracks ask the coordinator before running one, so two don't collide.
9. A track that is blocked says why in its PR or to the coordinator, and works on anything else in its queue meanwhile.

## The owner's rhythm
- **Two check-ins a day, about 8 am and 8 pm.** The coordinator sends one "Your checks" list each time: merges in a safe order, phone checks, decisions. Nothing in between unless a track is blocked.
- **Setup in one sitting (first check-in):** Google Cloud project and OAuth client, Twilio account and number, Claude app opening at Windows sign-in, laptop sleep off while plugged in.

## Pause and resume
- All state is on GitHub: branches, PRs, issues, and this file. Nothing lives only in a chat.
- A scheduled task in the Claude desktop app runs hourly and tells the coordinator to resume. It runs only while the app is open and the laptop is awake.
- **Resume procedure (coordinator):** fetch; list the open PRs and the track sessions; for each track, find its last branch and PR; a stopped track is restarted from its branch with "resume from your branch and PR"; then continue.
- When the Max plan's usage limit is reached, sessions stop until it resets; the hourly task picks them up.
