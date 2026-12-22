# Phase 12: UI redesign

Status (2026-12-22): **Built and closed.** Direction B (Depth) was chosen on 2026-12-09, and all six slices merged on 2026-12-15 and 16 (#611, #633, #638, #626, #645, #648). The project is frozen at v1.0 (#668); see Results.
Milestone: `Phase 12 - UI Redesign`. Step A issue: #537.
Base: `main` at `4698d27`.
Release tag at completion: `v0.12.0` (proposed at the gate; the owner tags).
Track E of the parallel build (`docs/ROADMAP.md`, ADR 0019). The roadmap places Phase 12 after every other phase; the owner asked for this Step A early so the options are ready when the build can start.

## How this phase is built
- **Step A (this PR):** this file and three static mockups under `docs/phases/phase-12-mockups/`. Docs only.
- **Slices:** Direction B's six slices, one PR each, from the latest `main`, targeting `main`, never stacked (Slice plan below). Reports go in the PR description.
- **Frozen scope:** scope is frozen as of the owner's decisions of 2026-12-09 (D1-D12). A new idea, or a review finding that isn't a real bug or a security hole, becomes an issue for a later phase.
- **File ownership:**
  - Phase 12 owns `apps/mobile/src/theme*`, `apps/mobile/src/components/`, `apps/mobile/src/navigation.ts`, the tab layout and each screen's styles.
  - It does not change what a screen does, which endpoint it calls, or what an approval authorises, except where a decision below says so.
- **Protected paths:**
  - The approval card (`apps/mobile/src/approvals/ApprovalCard.tsx`, `app/(tabs)/approvals.tsx`) is approval code (rule 11). Slice 3 changes it, and adds the verifier result to `ApprovalOut` in the core (D4). That PR says so at the top; the owner reviews.
  - No other protected path is touched.
- **Files Track E doesn't edit:** `BUILD_STATE.md`, `CHANGELOG.md`, `OWNER_ACTIONS.md`, `ROADMAP.md`, the master brief and other phases' docs. Track E asks the coordinator. An ADR number for the design system (slice 1) is asked from the coordinator right before that PR.

## Goal
The whole app gets a modern, consistent look, and the things the owner does every day take fewer taps: seeing what needs them, approving or rejecting safely, capturing a task, and finding a setting. Approval-first stays exactly as strict as it is: every approval shows the risk, the verifier result and a diff of what will happen, and no outbound action is approved with one tap.

## Coverage: the brief's Phase 12 line, word by word
Master brief section 10, item 12 (quoted in full): "12. UI redesign (owner decision 2026-12-06), after every other phase: a modern look (for example 3D or animated styles, or the latest design practice at that time) across the whole app, and making it easier to use. Planned at its own Step A with options for the owner."

`docs/ROADMAP.md`, owner decisions 2026-12-06 (quoted in full): "**New Phase 12: UI redesign**, after every other phase: change the whole look to a modern style (for example 3D or animated, or the latest design practice) and make the app easier to use. Its Step A offers the owner options before any build."

| Brief item | Where it is covered |
|---|---|
| "after every other phase" | The build starts after the smoke test of Phases 0-11. This Step A is design only (owner's request to prepare it early) |
| "a modern look" / "change the whole look to a modern style" | Directions A, B and C, each a complete visual language. Slices 1, 2, 4 and 5 apply the chosen one to every screen in the audit |
| "for example 3D or animated styles" | Direction B is built around depth and motion. A and C use motion lightly. Real 3D (WebGL) is D11 |
| "or the latest design practice at that time" | All three use current practice: design tokens, system type, 44 pt targets, reduced-motion and contrast handling, sheets for detail |
| "across the whole app" | The audit lists every screen; slice 5 covers the long tail (People, Inbox, Decision Log, Drafts, Engineering, Other assistants, Activity, Calendar, sign-in, system states) |
| "making it easier to use" | Friction points F1-F14 below. Each slice names the ones it fixes |
| "Planned at its own Step A with options for the owner" | This file: three directions, the recommendation, D1-D12 and mockups |

Brief section 3 (Research row) also applies: "Users approve 93% of permission prompts (rubber-stamping) | | Diff-style cards, risk level, verifier result, batching low-risk, extra confirm for high-risk". Diff-style cards, risk and an extra confirm for high risk are in every direction. The verifier result needs a core change (D4). Batching is D5.

## Audit of the current UI (main at `4698d27`)

### What exists
- **Shell.** `apps/mobile/app/_layout.tsx` (sign-in gate, offline and clock states, banners) and `apps/mobile/app/(tabs)/_layout.tsx` (tab bar). On phones the bottom bar has Chat, Tasks, Approvals, Commitments and More. On 768 px and wider every tab is in a side rail (`src/navigation.ts`, `src/theme.ts` `WIDE_BREAKPOINT`).
- **Theme.** `apps/mobile/src/theme.ts`: nine colour tokens in light and dark, chosen from the OS setting. There are no type, spacing, radius, elevation or motion tokens. The app sets 43 font sizes inline, using eleven sizes from 10 to 32 px.
- **Components.** `src/components/`: `Button` (filled; primary or danger), `Card` (bordered; `CardTitle`, `CardMeta`, `Badge`), `EmptyState`, `PagedList`, `Screen` (max width 960), `SegmentTabs`, `ThemedText`, `BackFallback`. Icons are inline SVG outlines (`src/TabIcon.web.tsx`, #422) so the web app doesn't load the 390 KB icon font.
- **Motion.** None. No animation library is installed (`apps/mobile/package.json`).
- **iPhone web app.** `apps/mobile/public/index.html` sets the Home Screen meta tags, safe-area padding and `theme-color` for light and dark. A service worker caches the shell (`src/offline/registerShell.ts`).

### Every screen
| Screen | Files | What it shows |
|---|---|---|
| Sign-in | `src/auth/SignInScreen.tsx`, `src/auth/RecoveryCodes.tsx`, `src/auth/LinkThisDevice.tsx` | Passkey sign-in, first-owner setup, recovery code, link this device |
| System states | `app/_layout.tsx`, `src/offline/OfflineBanner.tsx`, `src/google/emailCheck.tsx` | Loading spinner, wrong-clock and unreachable messages with Retry, offline strip, email-check strip |
| Chat (opening screen) | `app/(tabs)/index.tsx`, `src/chat/Thread.tsx`, `src/chat/VerificationBadge.tsx`, `src/text/SafeMarkdown.tsx` | Main thread, bubbles, verification badge and sources, composer |
| Tasks | `app/(tabs)/tasks.tsx`, `src/capture/CaptureBox.tsx` | Quick capture box, plain-task input, Open / Done / All, task cards |
| Task detail | `app/task/[id].tsx`, `src/tasks/PlanConfirm.tsx`, `src/tasks/Suggestions.tsx`, `src/tasks/HeldItems.tsx`, `src/tasks/WebPages.tsx` | Status bar, plan to confirm (spend), suggestions to accept, held items, fetched pages, the task's thread |
| Approvals | `app/(tabs)/approvals.tsx`, `src/approvals/ApprovalCard.tsx` | Every approval as a card with Approve (passkey) and Reject inline |
| Commitments | `app/(tabs)/commitments.tsx` | Promises both ways, due dates, filters |
| More | `app/(tabs)/more.tsx` | A flat list of the nine tabs not in the phone bar |
| People, person | `app/(tabs)/people.tsx`, `app/person/[id].tsx` | People cards; facts to accept or dismiss; open promises |
| Inbox, email | `app/(tabs)/inbox.tsx`, `app/email/[id].tsx` | Synced emails (untrusted, plain text); one email with Draft a reply |
| Decision Log | `app/(tabs)/decisions.tsx` | Decisions with reasoning and source |
| Drafts | `app/(tabs)/drafts.tsx` | Marketing drafts: edit, copy, discard (no send) |
| Engineering | `app/(tabs)/engineering.tsx` | Issue drafts and Claude Code prompts: copy, discard, file (approval) |
| Other assistants | `app/(tabs)/assistants.tsx`, `src/federation/FreeBusy.tsx` | Invites, pairings, messages, free/busy |
| Activity | `app/(tabs)/activity.tsx` | The hash-chained audit log, read-only |
| Calendar | `app/(tabs)/calendar.tsx` | Two-week agenda |
| Settings | `app/(tabs)/settings.tsx` and `src/security/SecurityReport.tsx`, `src/google/OutboundSwitch.tsx`, `src/spend/SpendAndZone.tsx`, `src/spend/AskFirst.tsx`, `src/verifier/VerifierEval.tsx`, `src/auth/LinkDevice.tsx`, `src/google/GoogleSettings.tsx`, `src/google/EmailReading.tsx`, `src/emergency/EmergencyCalls.tsx`, `src/push/PushSettings.tsx` | 15 sections in one scroll |
| Hand-off, Google callback | `app/handoff.tsx`, `src/auth/HandoffPage.tsx`, `app/google-callback.tsx` | One-time pages; restyled, not redesigned |

### Friction points
| # | Friction | Evidence |
|---|---|---|
| F1 | **No home.** The app opens on Chat. Approvals waiting, commitments due today, today's events and Guardian findings sit on four different tabs | `app/(tabs)/index.tsx`; `src/navigation.ts` |
| F2 | **Nine of thirteen destinations sit behind More,** in a flat list with no grouping and no counts. Inbox, Calendar and Activity are two taps away | `app/(tabs)/more.tsx`; `MORE_TABS` in `src/navigation.ts` |
| F3 | **Tab labels are 10 px.** "Commitments" is the longest label in the bar | `app/(tabs)/_layout.tsx:50` |
| F4 | **The approval card has weak hierarchy.** Risk and status are identical outline pills. The raw action id (`email.draft.create`) and target come before the content. The payload is plain lines, not a diff. Approve and Reject look the same. The source isn't shown | `src/approvals/ApprovalCard.tsx:166-171, 236` |
| F5 | **The approval card has no verifier result.** The API doesn't carry one: `ApprovalOut` has risk, payload and source but no verification | `services/core/src/jarvis_core/api/approvals.py:62`; `Approval` in `src/api/client.ts` |
| F6 | **Approve sits inline on every list row.** It still asks for a passkey, but the owner can approve without scrolling the full payload into view | `app/(tabs)/approvals.tsx` (`LiveApproval` in the list) |
| F7 | **Tasks opens with two inputs.** Quick capture and plain task each need help text to explain the difference (#74), and they push the task list below the fold on an iPhone | `app/(tabs)/tasks.tsx:57-60` |
| F8 | **Settings is one long scroll of 15 sections.** The kill switch is the third section, under the security report. There is no grouping and no search | `app/(tabs)/settings.tsx` (`Section` x15) |
| F9 | **Security is spread out.** The Guardian report, kill switch, stop-outbound, devices and recovery codes are in Settings. Activity is under More. Guardian status isn't visible anywhere else | `app/(tabs)/settings.tsx:120-177`; `app/(tabs)/activity.tsx` |
| F10 | **The visual system is thin.** No type, spacing, radius or elevation tokens, so screens drift. Every card is the same flat bordered box, so nothing stands out | `src/theme.ts`; 43 inline `fontSize` values |
| F11 | **Touch targets under 44 pt.** Filter chips are about 26 px tall, approve and reject about 36 px, and the sources toggle and back fallback are text links | `src/components/SegmentTabs.tsx:67`; `src/approvals/ApprovalCard.tsx:236`; `src/chat/VerificationBadge.tsx`; `src/components/BackFallback.tsx:27` |
| F12 | **No feedback while the assistant works.** The thread polls every 10 s and shows nothing in between. Send shows "…" | `src/chat/Thread.tsx:32, 219` |
| F13 | **Empty states and first run are plain text,** with no next step | `src/components/EmptyState.tsx` |
| F14 | **Dark mode follows the OS only.** There's no in-app choice. The offline and email-check banners stack above the header and push content down | `src/theme.ts:41`; `app/_layout.tsx` (banners) |

What works and is kept in every direction: the plain wording, the untrusted-content handling (plain text, no links in email, quoted names from other assistants), the inline SVG icons, the offline shell, the safe-area handling, the accessible tab and segment roles (#376), and the side rail on wide screens.

## Shared across all three directions
These usability fixes don't depend on the look. Each direction draws them in its own style.

1. **A Today screen opens the app** (F1, D2). It shows what needs the owner now: approvals waiting, commitments due, today's events, the Guardian's status, and suggestions waiting on tasks. It uses existing read endpoints only (badges, approvals, commitments, calendar, security report). No new server data.
2. **Phone bar: Today, Chat, Approvals, Tasks, More** (F2, F3, D3). Commitments moves to Today and to a Tasks segment. More is grouped (Work: Inbox, Calendar, People, Drafts, Engineering; Records: Decision Log, Activity; Connections: Other assistants; Settings) and shows counts. Labels are 11 pt or larger.
3. **Approval flow: review, then approve** (F4-F6, D4, D5). The rules are in the next section.
4. **One capture field** on Tasks and Today (F7, D12): "File it for me" by default, with a "Just a task" switch. The box collapses to one line until it is tapped, so the list is above the fold.
5. **Settings in groups** (F8, F9, D9): Security & control (Guardian report, kill switch, stop outbound, devices, recovery codes, emergency alerts, a link to Activity), Assistant (name, time zone, ask before spending, model spend), Connections (Gmail, email reading, notifications), Developer (verifier eval, staging only), Session. The kill switch and stop-outbound are also reachable from Today's Guardian tile.
6. **Design tokens** (F10): colour, type scale, spacing, radius, elevation and motion, in light and dark, with an in-app Light / Dark / System choice (F14, D6).
7. **44 pt targets** everywhere (F11), a visible "working" state in chat (F12: the task's status, which the app already has), and empty states that name the next step (F13).

### Approval card rules (every direction)
The redesign may change how an approval looks, never what it authorises or how it is signed.
- **Always shown, above the buttons, without expanding anything:**
  - the risk, as a coloured label with a word ("Medium risk"), never colour alone;
  - the verifier result (D4): verified or not, the levels run and the confidence, with its sources one tap away;
  - the diff: every field the executor will send, labelled ("To", "Subject", "Body"), with what is added marked and any change shown before and after;
  - what will not happen (for example "Draft only. Not sent.");
  - when it expires.
- **No one-tap approvals for outbound actions:**
  - The Approvals list shows summaries only and has no Approve button. Approve exists only on the full card, after the whole diff.
  - "Approve" always asks for the passkey over that exact payload (ADR 0022). That is unchanged.
  - High risk adds a confirm before the button is enabled: "I've read what will be sent" (D5).
  - No swipe-to-approve, no long-press approve, no approve from a notification, and no batch approve of outbound actions (D5).
- **Reject stays one step** (it sends nothing). It is styled as a secondary action, never hidden.
- **The raw action id and target** move to a "Details" row under the diff. Screen readers still hear them.
- Record-only, refused, running and done states keep their exact wording from `ApprovalCard.tsx`.

**Chosen: Direction B (Depth)** (owner, 2026-12-09). Directions A and C stay below as the alternatives considered.

## Direction A: Calm (alternative considered)
A quiet, native-feeling app that looks like a well-made iOS app. Plenty of space, one accent colour, content first.

- **Visual language**
  - Type: the system stack (SF Pro on iPhone; no font files). Large titles 30/34 bold; body 17; secondary 15; captions 13.
  - Colour: warm off-white `#f6f5f2` and near-black text in light mode; deep grey `#141416` in dark. One accent (indigo `#4f46e5` light, `#a5b4fc` dark). Risk is amber or red with a word.
  - Spacing: 8 pt grid, 16 pt screen gutter, 12 pt between cards. Radius 14 on cards and 12 on controls.
  - Depth: no borders on cards, one soft shadow in light mode and a lighter surface in dark.
  - Motion: 150-200 ms fades and slides for sheets and list changes. Off under reduced motion.
- **Navigation:** the shared bottom bar with large-title headers. Detail opens as a pushed screen. More is an inset grouped list, like iOS Settings.
- **Approval card:** a white sheet with three stacked blocks: the risk and verifier lines, the diff in a tinted box with "+" markers, and Details. A full-width "Approve with passkey" button and a plain "Reject" text button sit below.
- **Chat:** borderless bubbles (accent for the owner, a soft grey surface for the assistant). Verification is a small line under the reply ("Verified · high confidence · 2 sources"). A three-dot "working on it" row shows while the task runs.
- **Tasks / Today:** sections with large headings ("Needs you", "Today", "Open tasks"). Rows have a leading circle checkbox and a chevron.
- **Settings and security:** inset grouped lists. Security & control comes first, with the kill switch as a red switch row and the Guardian's status as a coloured header row.
- **Accessibility:** contrast checked at 4.5:1 for text and 3:1 for controls in both modes. Dynamic type up to 200% doesn't clip. Reduced motion removes slides and keeps fades at 0 ms. Dark mode is a full token set, not an inversion.
- **Performance on the iPhone web app:** lowest. No new dependencies, no blur, shadows only on cards that aren't in long lists. Expected bundle change under +10 KB (tokens and components).
- **Effort:** 5 slices (B's slice plan with the motion pass folded into the others).
- **Risks:** it may feel like a tidy-up rather than the "modern, 3D or animated" change the owner asked for. It's also close to stock iOS, so it has less character.

## Direction B: Depth (chosen, 2026-12-09)
Bold and modern: layered glass surfaces, soft light, and motion that explains what happens. It answers the brief's "3D or animated" without WebGL.

- **Visual language**
  - Type: the system stack. Display 34 heavy with tight tracking; body 17; tabular numbers for counts and times.
  - Colour: dark-first. Ink `#0b0d14` with a slow aurora gradient (indigo to teal, 2-3 % opacity steps) behind the content. Light mode is a pale aurora on `#f4f6fb`. The accent is electric indigo `#6d7cff`. Risk is amber or coral with a word.
  - Spacing: 8 pt grid, 20 pt gutter. Radius 22 on cards and 16 on controls.
  - Depth: three elevation levels. Glass surfaces (`backdrop-filter: blur(20px)`, a 1 px light rim, a soft shadow) for the tab bar, sheets and the top card only; list rows are solid.
  - Motion: spring-like 250-350 ms transitions (built-in `Animated` and CSS transitions). Cards rise in on load (staggered 30 ms). The approval sheet slides up. The assistant's presence orb breathes slowly while a task runs. Under reduced motion everything becomes an instant cross-fade and the orb is still.
- **Navigation:** a floating glass tab bar (Today, Chat, Approvals, Tasks, More) with a pill highlight that slides between tabs. A raised "+" in Today and Tasks opens capture as a sheet. Detail views are sheets over a dimmed, scaled-back screen (the iOS card stack).
- **Approval card:** a full-height sheet. The header shows the risk as a glowing chip and the verifier result as a ring (green when verified, with levels and confidence). The diff is a dark code-style panel with green "+" lines and labelled fields. "Approve with passkey" is a large gradient button pinned to the bottom, enabled only once the diff has been shown (and, at high risk, the confirm is ticked). Reject is a glass secondary button.
- **Chat:** the assistant's replies sit on glass cards with a small orb avatar. The owner's messages are gradient bubbles. Verification is a chip with a check ring; sources open in a sheet. The orb pulses while the task works.
- **Tasks / Today:** a hero card at the top ("3 things need you") with a count that animates once. Approvals waiting is a stacked-card pile. Today's events are a horizontal time strip. Tasks are solid rows below.
- **Settings and security:** a Security & control hero card with a shield that shows the Guardian's state (calm, notice, alert) and the kill switch as a large toggle. The rest are grouped glass lists.
- **Accessibility:** text is always on a near-solid surface (glass carries at least 85 % opacity behind text) to keep 4.5:1. The aurora is decoration only and is hidden from screen readers. Reduced motion is honoured through `prefers-reduced-motion` and the OS setting on native. Every glowing state also has a word. Dark mode is primary and light mode gets a full token set.
- **Performance on the iPhone web app:** highest of the three. `backdrop-filter` is GPU work on Safari, so it is limited to at most two layers on screen (tab bar and the open sheet), with none on scrolling lists. Animations use `transform` and `opacity` only. The aurora is one static gradient that drifts at most every 20 s (or never, under reduced motion). No new dependencies. Expected bundle change about +15-25 KB. Battery cost is checked on the owner's iPhone at the gate.
- **Effort:** 6 slices; the motion pass (slice 6) is the largest extra.
- **Risks:** glass and gradients can hurt contrast if a token is wrong, so a contrast check runs in CI (slice 1). It ages faster than A. Motion can feel slow if the timings are long, so they are capped at 350 ms. Two blurred layers may still drop frames on older iPhones; the fallback is a solid surface (`@supports` and a setting).

## Direction C: Console (alternative considered)
A dense, professional control room: more on one screen, numbers first, everything one tap from a list.

- **Visual language**
  - Type: system stack at 15 body and 13 meta; the system monospace for ids, payloads, times and amounts. Section labels are small caps at 11 with tracking.
  - Colour: graphite `#101215` dark-first, with status lights (green, amber, red, blue) as the main colour. Light mode is cool grey `#f3f4f6`. The accent is cyan `#0ea5b7`.
  - Spacing: 4 pt grid, 12 pt gutter. Rows 44 pt minimum (the density comes from fewer wrappers, not smaller targets). Radius 8.
  - Depth: hairline borders, no shadows.
  - Motion: none beyond 120 ms state fades and a progress bar.
- **Navigation:** the bottom bar becomes Home, Chat, Queue, Records, Settings.
  - Home is a dashboard of tiles: Approvals waiting, Due today, Open tasks, Guardian, Model spend today, Laptop online.
  - Queue holds everything waiting on the owner: approvals, suggestions, drafts and engineering items, with filters.
  - Records holds Activity, Decision Log, Inbox and Calendar.
  - On wide screens it's a two-pane list and detail view.
- **Approval card:** a queue row (risk light, summary, action, age) that opens a detail view with a key-value table (Action, Target, Expires, Source) and a monospace diff with `+` lines. The verifier is a row of level chips (L0, L1, L2 with a pass mark) and the confidence. "Approve with passkey" and "Reject" are a pair of buttons pinned at the bottom, Approve filled.
- **Chat:** compact. Messages are left-aligned with a "You" or "Jarvis" label (the assistant name setting) rather than bubbles. Verification and sources are inline footnote markers ([1] [2]) that open the source. A status line shows the task's state.
- **Tasks / Today:** the Home tiles, then a table-like list of tasks with status lights and due times. Filters are a segmented control.
- **Settings and security:** a Security panel with a status table (Guardian, kill switch, outbound, devices, last backup, last audit check) and the controls next to each row.
- **Accessibility:** status lights always come with a word or icon. 44 pt rows are kept despite the density. Monospace text is 13 or larger. Dynamic type is the hardest of the three: at large sizes tiles become a single column. Reduced motion has little to remove.
- **Performance on the iPhone web app:** low. Flat surfaces and no blur. The dashboard makes 4-6 read calls on open (existing endpoints, in parallel), which is the main cost over the laptop and Tailscale.
- **Effort:** 5 slices; the dashboard and Queue are the extra work, the visual layer is simple.
- **Risks:** dense screens are harder to read on a phone and less friendly for anyone else who self-hosts. The Queue regroups screens, which is the biggest change to how the app is organised. It's the least "3D or animated" of the three.

## Comparison
| | A: Calm | B: Depth | C: Console |
|---|---|---|---|
| Matches "modern, 3D or animated" | Partly (clean, current) | **Most** | Least |
| Ease of use on the iPhone | **High** | High | Medium (dense) |
| Approval safety | Same rules in all three | Same rules; the diff-before-approve gate is most visible | Same rules; the most detail per screen |
| iPhone web performance cost | **Lowest** | Highest (blur, motion; capped) | Low |
| Effort (slices) | 5 | 6 | 5 |
| Ages well | **Best** | Fastest to date | Good |
| Main risk | Feels like a tidy-up | Contrast and frame rate | Readability on a phone |

## Recommendation
**Direction B (Depth), with its guardrails:** at most two glass layers on screen, motion capped at 350 ms and off under reduced motion, contrast checked in CI, and a solid-surface fallback.

Why:
- It's the only option that clearly delivers what the owner asked for ("3D or animated").
- The shared usability fixes (Today, the grouped More, a single capture field, grouped Settings, the approval flow) carry most of the "easier to use" gain whichever look is chosen.
- Its main cost, GPU work on the iPhone, is bounded by rules that are easy to test.

Trade-offs:
- One more slice than A or C.
- A higher chance of contrast or frame-rate issues, caught in CI and at the iPhone gate.
- It will look dated sooner than A.

**If the owner prefers the safest result, choose A.** It has the same usability gains, the lowest risk and five slices. C suits an owner who mainly reviews queues on a laptop. On an iPhone, it is the hardest to read.

## Owner decisions (2026-12-09)
**D1 = B (Depth); D2-D12 as recommended.** Relayed by the coordinator. B keeps its guardrails: at most two glass layers on screen, motion at most 350 ms and off under reduced motion, no WebGL (D11). So D3 is (a) (Today, Chat, Approvals, Tasks, More), and every other decision is its recommended option in the table below. The build starts after the coordinator's end-to-end smoke test, on the coordinator's word.

## Owner decisions needed (as asked at Step A)
Recommendations first. The build follows them unless the owner says otherwise before slice 1. D1 is the one design question the coordinator relays; D2-D12 can be accepted as recommended in the same answer.

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Design direction | (a) A: Calm. (b) B: Depth. (c) C: Console. (d) A mix the owner names, for example "B's look with A's lists" | **(b) B**, with the guardrails above |
| D2 | What the app opens on | (a) **A new Today screen** (existing data only). (b) Chat, as now | **(a).** It answers "what needs me" in one place (F1) |
| D3 | The phone tab bar | (a) **Today, Chat, Approvals, Tasks, More**; Commitments moves to Today and a Tasks segment. (b) As now (Chat, Tasks, Approvals, Commitments, More). (c) C's Home, Chat, Queue, Records, Settings | **(a)** for A and B; **(c)** if D1 is C. This replaces the 2026-12-07 phone-bar decision (#390), so it needs the owner's word |
| D4 | Verifier result on the approval card | (a) **Add it.** The core includes the verification of the proposal that created the approval in `ApprovalOut` (read-only; levels, pass, confidence, source refs). That is approval code: protected, so the owner reviews. (b) Show the task's latest verification instead (no core change, but it may not be the one for this proposal). (c) Leave it out | **(a).** The brief's research row asks for it, and (b) could show the wrong result. A proposal with no verification says "Not verified" plainly |
| D5 | Batching and extra confirms | (a) **No batch approve for any outbound action in Phase 12; a confirm tick for high risk; Approve only on the full card.** (b) Allow batch approve for low-risk, read-only actions (`web.fetch`) only, each still signed | **(a).** The brief's "batching low-risk" can come later as its own issue with its own security review. Phase 12 changes only the look and adds no new approval path |
| D6 | Light and dark | (a) **An in-app Light / Dark / System choice, default System.** (b) The OS only, as now | **(a).** It's a device setting kept in local storage, with no server change |
| D7 | Animation technique | (a) **Built-in React Native `Animated` and CSS transitions; no new dependency.** (b) `react-native-reanimated` (smoother on native, adds a dependency and bundle size) | **(a)** for the web-first app. Revisit (b) only if native builds are published later |
| D8 | Fonts | (a) **The system stack** (SF Pro on iPhone; no font files). (b) A self-hosted open font such as Inter (OFL, about 100 KB+ per weight, served from the app, never a CDN) | **(a).** Zero bytes, native feel, nothing to license |
| D9 | Settings structure | (a) **Grouped sub-pages** with Security & control first (the shared list above). (b) One page with collapsible sections | **(a)**; it fixes F8 and F9 |
| D10 | Approvals list behaviour | (a) **The list shows summaries; Approve only on the opened card** (F6). (b) Keep Approve inline on each list card | **(a).** It forces the diff to be read before the passkey prompt |
| D11 | Real 3D (WebGL) | (a) **No WebGL; depth through layers, light and motion** (CSS and `Animated`). (b) A WebGL scene (for example three.js), about 150 KB+ gzipped, battery cost, a new dependency | **(a).** (b) costs size and battery for decoration, and would need a pinned, reviewed dependency |
| D12 | Capture | (a) **One field, "File it for me" by default, with a "Just a task" switch.** (b) Keep the two inputs | **(a)**; it fixes F7 without changing either endpoint |

## Slice plan (Direction B, six slices)
Direction B was chosen on 2026-12-09, so this is the plan. Each slice keeps every screen working; nothing is half-styled between slices for longer than one PR.

| Slice | Branch | Contents | Fixes | Protected |
|---|---|---|---|---|
| 1 | `phase-12/slice-1-tokens` | Design tokens (colour, type, spacing, radius, elevation, motion) and a `useReducedMotion` hook. Light / Dark / System setting (D6). Restyled base components with 44 pt targets: `Button` variants, `Card` levels, `Badge` with words, `ListRow`, `Sheet`, `SegmentTabs`. A contrast test over every token pair in CI. ADR for the design system (number from the coordinator) | F10, F11, F14 | No |
| 2 | `phase-12/slice-2-navigation` | New tab bar (D3), the Today screen (D2), the grouped More with counts, banners folded into the header area | F1, F2, F3, F14 | No |
| 3 | `phase-12/slice-3-approval-card` | Core: the verifier result in `ApprovalOut` (D4), read-only, with tests that another owner's verification never appears. App: the new approval card and sheet, list summaries without Approve (D10), the high-risk confirm (D5), Details row. Security evals: approval tests extended so every rule in "Approval card rules" has a test | F4, F5, F6 | **Yes:** approval code; the owner reviews |
| 4 | `phase-12/slice-4-chat-tasks` | Chat (bubbles, verification chip, sources sheet, working state), Tasks and task detail, one capture field (D12), Commitments as a Tasks segment | F7, F12, F13 | No |
| 5 | `phase-12/slice-5-settings-rest` | Settings in groups (D9) with Security & control first. People, Inbox, email, Decision Log, Drafts, Engineering, Other assistants, Activity, Calendar, sign-in, system states, hand-off pages | F8, F9, F13 | No |
| 6 | `phase-12/slice-6-motion` | Motion pass (sheet, rise-in, tab pill, orb), the reduced-motion audit, a frame-rate and battery check on the owner's iPhone, final screenshots for the phase doc | Brief: "animated" | No |

Each slice also: an accessibility check of the web build under `/app` (axe-core, already free in the browser; keyboard, VoiceOver labels), the Definition of done in `BUILD_PROMPT.md` section 2a, CI green, a fresh-context review and an iPhone check by the owner at its gate.

## Rules check (CLAUDE.md, all 13)
| # | Rule | Phase 12 |
|---|---|---|
| 1 | Approval-first | **Applies.** Nothing new leaves the system. The approval card keeps its passkey signature over the exact payload (ADR 0022), always shows the risk, the verifier result and a diff, and has no one-tap path for outbound actions: no inline list approve, no swipe, no notification approve and no batch (D5, D10). Slice 3 adds a test for each rule |
| 2 | No banks, payments, purchases | Complies. No such screen or code path. Model spend is a display of the existing cap |
| 3 | Gmail and Calendar scopes | Complies. No scope change; the Gmail settings are restyled only |
| 4 | Scope guard | Complies. Agents are unchanged; one capture field (D12) calls the same two endpoints as today, chosen by the owner's switch |
| 5 | Activity log written by code | Complies. The Activity screen stays read-only; the UI never writes log entries |
| 6 | Provenance | **Applies.** Sources stay one tap from every verified claim (chat chip, approval verifier row). D4 adds the proposal's source refs to the approval card |
| 7 | Untrusted content quarantine | **Applies.** Email, web pages and other assistants' text keep their plain-text rendering (no links, no HTML, quoted names); the new styles don't render untrusted content as rich text |
| 8 | Secrets | Complies. No secret handled; the theme choice is a local device setting. Mockups contain no real data |
| 9 | Data-loss filter | Complies. Unchanged; nothing new is sent to a model or a log |
| 10 | Multi-user ready | **Applies to D4:** the verifier result is read through the approval's `owner_id`, with a test that another owner's data returns 404. The theme setting is per device |
| 11 | Protected paths | **Applies to slice 3** (approval card and `ApprovalOut`): the PR says so at the top; the owner reviews. No other protected path is touched |
| 12 | No third-party marketplaces | Complies. No UI kit, theme store or plugin. No new runtime dependency (D7, D8, D11) |
| 13 | No public ports; auth everywhere | Complies. No new endpoint other than the extra field in an existing authenticated one. Mockups load nothing from the network |

## Out of scope for Phase 12
- New features or new data: Today only shows what existing endpoints return.
- Any new approval path: batch approve, approve from a notification, standing approvals for new actions (D5).
- Native store builds (ADR 0044: the app isn't published).
- WebGL, custom fonts and animation libraries (D7, D8, D11, decided 2026-12-09).
- Changes to agent prompts, the executor or the Guardian.

## Definition of done
Every issue: the ten items of `BUILD_PROMPT.md` section 2a, reported pass / fail / n/a in its slice PR. In addition:

| # | Item | Slice |
|---|---|---|
| 1 | Every screen in the audit uses the tokens; no inline font size, colour or spacing value is left outside the theme (a lint check) | 1-5 |
| 2 | Every text and control pair meets WCAG 2.2 AA contrast (4.5:1 text, 3:1 controls) in light and dark, checked in CI | 1 |
| 3 | Every tappable element is at least 44 x 44 pt | 1-5 |
| 4 | With reduced motion on, no element moves; only fades or instant changes | 1, 6 |
| 5 | The approval card shows the risk, the verifier result and the diff above the buttons; the list has no Approve; high risk needs the confirm; Approve always asks for the passkey; tests cover each | 3 |
| 6 | Friction points F1-F14 are each fixed or have an issue with a reason | 2-5 |
| 7 | On the owner's iPhone (Home Screen web app): scrolling Today, Chat and Approvals is smooth, and no screen is slower to open than on `main` | 6 |
| 8 | CI green, full tests and security evals pass with counts, a fresh-context review per slice, no attribution lines | 1-6 |

## Owner actions
1. Look at the three mockups:
   - Files: `docs/phases/phase-12-mockups/a-calm.html`, `b-depth.html` and `c-console.html`.
   - On the laptop, open each file in a browser. Each shows Today, Chat and the approval card side by side at iPhone width.
   - Each page has a Light / Dark button. B also honours the OS "reduce motion" setting.
2. Answer D1 (the direction), and D2-D12 if any recommendation is not wanted. **Done 2026-12-09:** D1 = B; D2-D12 as recommended.
3. After each slice: review and merge its PR (slice 3 is a protected path), then check it on the iPhone.

## Results
The owner chose B on 2026-12-09. The build started after the coordinator's smoke test of Phases 0-11. All six slices are merged.

| Slice | PR | What was built | Recorded results |
|---|---|---|---|
| 1 | #611 (closes #610, ADR 0045) | design tokens; Light, Dark and System themes; base components | 87 WCAG AA contrast checks (`themeContrast.test.ts`); jest 953; UI smoke 47/47 in light and dark; F10, F11 and F14 fixed |
| 2 | #633 (#623, #624, #631) | Today; the tab bar (Today, Chat, Approvals, Tasks, More); More grouped with counts; Back | jest 1001; UI smoke 51/51; F1, F2, F3 fixed (the offline strip is kept on purpose) |
| 3 | #638 (#637, protected path) | the approval card and sheet: risk, the verifier result (now in `ApprovalOut`) and the diff above the buttons; no Approve in the list; a confirm for high risk | `approval_card.json` covers all 16 card rules; security evals 1,182; core tests 1,795; jest 1,029; UI smoke 53/53 |
| 4 | #626 (#625) | chat as the place to talk to the assistant, with a verification chip and a sources sheet; Tasks with Commitments as a segment; one capture field | jest 972; UI smoke 47/47 |
| 5 | #645 (#627, #628, #642) | Settings in groups, Security & control first; the remaining screens restyled (sign-in, link, hand-off) | jest 1,055; UI smoke 56/56 |
| 6 | #648 (#647) | the motion pass, the reduced-motion audit, the final screens | jest 1,085 (`motion.test.tsx`, 16 tests); UI smoke 58/58 |

**Definition of done:**
- 2 (contrast checked in CI), 4 (reduced motion), 5 (approval card rules, tested) and 8 (CI, evals, reviews): met, per the slice PRs above.
- 3 (44 pt targets): covered by the base components in slice 1. No separate audit was recorded.
- 1 (a lint check for inline style values): no such lint check was found in the repo. The tokens are used by convention and review, not enforced.
- 6 (F1-F14 each fixed or filed): the slice PRs record F1-F3, F10, F11 and F14 as fixed. The others (F4-F9, F12, F13) were assigned to slices 3-5 by the plan and their screens were rebuilt, but no per-item tally was recorded.
- 7 (frame rate and battery on the owner's iPhone): not done before the freeze.

**Known gaps (recorded here at the v1.0 freeze; #668 lists the deferred feature work):** the DoD 7 iPhone check; no lint enforcing tokens (DoD 1); no F1-F14 tally (DoD 6). The proposed `v0.12.0` tag was not made; the project is tagged as a whole at v1.0.

### Final screens (slice 6)
These come from the UI smoke's own run (`e2e/ui-smoke`) against a fresh core with the fake model. The names in them are test data.
- **Phone:**
  - [Today](phase-12-screens/phone-today.png)
  - [Chat while a task works](phase-12-screens/phone-chat.png)
  - [Approval card](phase-12-screens/phone-approval-card.png)
  - [Tasks](phase-12-screens/phone-tasks.png)
  - [More](phase-12-screens/phone-more.png)
  - [Settings](phase-12-screens/phone-settings.png)
  - [Security & control](phase-12-screens/phone-settings-security.png)
- **Desktop:**
  - [Chat](phase-12-screens/desktop-chat.png)
  - [Approval card](phase-12-screens/desktop-approval-card.png)
  - [Settings › Security & control](phase-12-screens/desktop-settings.png)

**Motion and reduced motion (slice 6).** There are four animations, each using only `transform` and `opacity`, with durations taken from the `motion` tokens (350 ms at most):
- the sheet: the scrim fades and the panel slides up;
- cards rise in, 30 ms apart, with at most 8 steps;
- the phone tab bar's pill slides to the open tab;
- the orb breathes while a task works.

Under the OS reduced-motion setting, or `prefers-reduced-motion` on the web, each one is simply in place. `__tests__/motion.test.tsx` checks every animation, and its audit fails if a new animation skips `useReducedMotion`. The UI smoke checks the web build with reduced motion emulated.

**Still to do at the gate:** the owner checks frame rate and battery on the iPhone.
