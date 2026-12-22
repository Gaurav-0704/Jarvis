# v1.0 final smoke test

- **Date:** 2026-12-22
- **Commit:** `b24dfa9d` (main, after #663 and #661)
- **Issue:** #669 (wind-down, tracking #668)
- **Cost:** none. Every run used the scripted fake model (`infra/scripts/smoke_core.py`), a throwaway local Postgres and throwaway keys. No model API, staging or paid service was called.

## What was run

| Run | Where | Result |
|---|---|---|
| UI smoke (`e2e/ui-smoke`, headless Edge, virtual passkey authenticator) | Locally, against a fresh fake-model core (`run-core.sh`) | **58/58 screens passed** (40 phone, 18 desktop) |
| UI smoke (headless browser) | Main CI run 50997085514 | passed |
| Smoke test (core + fake model) | Main CI run 50997085514 | passed |
| Smoke suite: phases 3, 4, 9 | Main CI run 50997085514 | passed |
| Smoke suite: phases 5, 7 | Main CI run 50997085514 | passed |
| Smoke suite: phases 6, 8, 11 | Main CI run 50997085514 | passed |
| Smoke suite: phase 10, two cores | Main CI run 50997085514 | passed |
| Smoke suite: review gaps | Main CI run 50997085514 | passed |
| Python (ruff, mypy, pytest), TypeScript (eslint, tsc, jest), security evals, core image, gitleaks | Main CI run 50997085514 | passed |
| Dependency audit (pip-audit, npm audit) | Main CI run 50997085514 | **failed**: two new npm advisories, see Known gaps |
| Portfolio screenshots (`e2e/ui-smoke/portfolio.pw.js`) | Locally, against a second fresh fake-model core | passed; 8 screenshots below |
| `e2e/staging-full` | not run | It targets real staging with the real model and the owner's account, so it spends money. It can't run against a local fake core. |

Every UI smoke screen is a soft check. Each screen gets a screenshot and must have no page errors, no console errors, no failed requests and no 5xx. The phone context does first-owner setup with a passkey. The desktop context links itself through the real "I have a link code" flow.

## Per-screen results (UI smoke, local run)

**Phone, 390x844: 40/40 passed.**

| Area | Screens | Result |
|---|---|---|
| Sign-in and setup | sign-in, first-owner-setup | pass |
| Today | today, today-needs-you | pass |
| Chat | chat-empty, chat-turn (personal task, plan, progress) | pass |
| Tasks | tasks, task-detail-suggestions, task-detail-back, commitments | pass |
| Business CEO | business-task, propose-web-pages | pass |
| Approvals | approvals, approval-card, approval-approve (passkey), approval-reject | pass |
| More menu and tab bar | more, more-back, tab-bar-labels | pass |
| Lists | people, inbox, decisions, drafts, engineering, assistants, activity, calendar | pass |
| Motion | motion, reduced-motion | pass |
| Settings | settings, settings-connections, settings-back, settings-assistant, settings-security, settings-devices, settings-emergency | pass |
| Kill switch | kill-switch-on, kill-switch-off (passkey step-up) | pass |
| Device linking | link-device-start, link-device-confirm | pass |

**Desktop, 1440x900: 18/18 passed.** The screens are sign-in, link-this-device, linked-chat, tasks, approvals, approval-card, side-rail-selected, commitments, people, inbox, decisions, drafts, engineering, assistants, activity, calendar, settings and chat.

## Portfolio screenshots

These are 1280x800 PNGs in `screenshots/`, except `01-chat.png`, which is 1280x880 so the whole answer fits without cropping. They come from a fresh core with the fake model, and every name in them is made up: owner "Alex Morgan" on a device called "Laptop", plus "Sam" and "Niha". To reproduce them, start a fresh core with `e2e/ui-smoke/run-core.sh <port>`, build the web app as the UI smoke README describes, then run:

```
cd e2e/ui-smoke
UI_SMOKE_URL=http://localhost:<port> npx playwright test -c portfolio.config.js
```

| File | Shows |
|---|---|
| `01-chat.png` | One question to the Business CEO and its answer: plan, "Asking Strategy & Research", the model budget line, findings and options, the verification chip ("Verified (L0, L1, L2, L3), high confidence"), Sources and Review suggestions |
| `02-task-card.png` | The personal task "A promise to keep": suggestions to accept or dismiss, then the thread. The plan reply is marked "Not checked" and the suggestions "Verified" |
| `03-approval.png` | An approval card: medium risk, reading one web page, the diff and target, its expiry, and "Approve with passkey" or Reject |
| `04-activity-log.png` | The activity log, written by code: proposed, approved, execute started, execute failed (no network in the sandbox) and the job entries |
| `05-guardian.png` | Security & control: the Guardian report (log verified, devices, a full set of recovery codes, spend, kill switch), then the kill switch and stop all outbound |
| `06-business-ceo.png` | The Business CEO task "Pricing options": web pages to propose, findings and options with input references, and "Ask the board" |
| `07-settings.png` | Settings: the kill switch and stop all outbound, both turned **on**, then Devices |
| `08-memory.png` | Memory about people: Niha's card. It shows three accepted facts (two wants and a birthday) and the accepted reminder as an open commitment, plus "Forget this person". |

About the two chips on a CEO answer: every CEO answer has a short plan reply marked "Not checked" ("This reply isn't verified. Only suggestions are.", #653), and its findings or suggestions carry the verification desk's chip. That is intended: only claims with sources are checked. `02-task-card.png` shows both chips in context.

The facts in `08-memory.png` come from the real flow. A chat note about Niha goes to the Personal CEO, which suggests the facts, and the owner accepts them on the task. The scripted fake model answers that note (`NIHA_NOTES` in `infra/scripts/smoke_core.py`, used only by this script). The recovery codes are created in Settings with a passkey check before `05-guardian.png` is taken.

There is no separate memory screen. What the assistant remembers is shown on People cards, in Commitments and in Decisions, so `08-memory.png` shows a People card.

## Bugs found
None in the app. Every screen passed and nothing broke while the screenshots were taken.

## Known gaps
- **npm audit fails on main** (#674). There are two new high-severity advisories in transitive dev and build dependencies:
  - `parse5`, through jsdom;
  - `plist`, through Expo's config and CLI packages.

  The served app doesn't load either at runtime. Fixing them means a dependency change, so it is left for the owner.
- **`e2e/staging-full` was not run.** It needs real staging, the real model and the owner's linked passkey, and it costs money. It ran against staging earlier (#612). It can't run against a fake-model core.
- **The fake model is scripted.** These runs prove the screens, flows, approvals, passkeys, the audit log and the controls end to end. They don't prove the quality of real model answers.
- **An approved page fetch fails in the UI smoke core.** The executor runs, but its fetch can't reach the internet from the dev container. That is the "Execute failed" entry in `04-activity-log.png`, and it is expected (see `e2e/ui-smoke/README.md`). The success path is covered by the Python smoke suites in CI (`smoke_core.py`, `smoke_p5_p7.py`). They use an in-memory page fetcher below the real Guardian egress gate.
- **Native iOS, Android and desktop wrappers were not exercised.** Only the web build was tested, at phone and desktop widths.
- Carried-over items deferred at the freeze are listed in #668.
