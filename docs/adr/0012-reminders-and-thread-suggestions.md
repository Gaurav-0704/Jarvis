# ADR 0012: Reminders are stored suggestions; the thread offers Accept and Dismiss

Status: proposed in the #74 PR (2026-11-25), for the owner's review. Issue #74.

## Context
The owner's click-through on staging (2026-11-25, 22:57 UTC) sent "Remind me to call niha on Friday about the project". All five steps ran (router, CEO plan, Life Admin, verifier, CEO review, $0.0386) and the thread showed "- Reminder: …". But only commitments, wants and dates were stored. Reminders, checklist entries and notes existed only as text in the thread message, so no tab showed the reminder, nothing could accept it, and it never reached the checklist or briefs. The thread itself had no Accept or Dismiss; acting meant finding the Commitments tab or a person card. The prompt also forbade `who` on a reminder, so "call Niha" couldn't link to Niha's card.

The smoke test and evals passed because they never took this path. The scripted model returned only a `commitment`, and the smoke accepted it through the API by id. No test asked whether a reminder is stored, and no UI test went from a thread to accepting anything.

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **Reminders and checklist entries are commitments with direction `self`** (migration 0022). `who` is the person it's about, or empty | A new `reminders` table | Same lifecycle (suggested, open, done, dismissed), the same due date, source, duplicate check, audit, owner scoping, forget-person scrub, Commitments tab, checklist and briefs. A new table would copy all of it |
| 2 | **Notes stay unstored**, and the thread line says "(not saved)" | Storing notes | A note has nothing to accept into or remind about. Saying so is honest |
| 3 | **`who` is optional on reminders and checklist entries** (prompt `life_admin` v6), still required on commitments, wants and dates, never on notes. The scope guard checks it like any other `who` | Parsing names out of the text in code | The model already names people for other kinds; the guard and L1 then apply to it |
| 4 | **People cards are still created at suggestion time** (status `suggested`), and made known when the owner accepts something about the person | Creating the card only on accept | Forget, delete, the duplicate check and a card's list of suggestions all key on the card. A suggested card is visibly marked |
| 5 | **The task view shows a Suggestions panel** from `GET /tasks/{id}/suggestions` (owner-scoped): every commitment, reminder and fact the task suggested, with Accept and Dismiss through the existing audited routes | Parsing the thread text in the app; buttons per message line | The records are the truth; the text is a rendering. No new write route |
| 6 | **Phones show four tabs plus More** (Chat, Tasks, Commitments, People); More lists Approvals, Decision Log, Activity, Calendar and Settings. Wide screens keep every tab. Hidden tabs stay routable | Nine tabs on a phone | In the click-through the owner tapped through seven tabs looking for the reminder |
| 7 | **Tasks labels its two inputs:** "Quick capture" (filed) and "Plain task" (just a title) | Removing the plain task field | The capture "Mom birthday is may 7" was typed into the plain task field (`POST /tasks`), so nothing was filed |

## Consequences
- Accepted reminders appear in Commitments (Open), in the day's checklist, and so in the briefs and nudges. A reminder about a person shows on their card.
- The smoke test now goes chat → reminder → accept through the thread's suggestions → morning brief, and core and UI tests cover the same path.
- A promise always names someone: changing a reminder to `by_me` or `to_me` without a `who` is refused (422 `who_needed`).
- The table keeps the name `commitments`. The app calls these items reminders where `direction` is `self`.
